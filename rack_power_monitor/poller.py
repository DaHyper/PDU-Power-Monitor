from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from rack_power_monitor.alerts import AlertNotifier
from rack_power_monitor.history import PowerHistory, history_path_for
from rack_power_monitor.maintenance import is_maintenance_active, should_silence_alerts
from rack_power_monitor.config import (
    ApiKeyConfig,
    AppConfig,
    PduConfig,
    RackConfig,
    api_key_to_dict,
    config_to_dict,
    load_config,
    save_config,
)
from rack_power_monitor.models import DashboardState, PduReading, PduStatus, RackReading, RackStatus
from rack_power_monitor.snmp_client import poll_pdu_power_energy

logger = logging.getLogger(__name__)


class AlertTracker:
    """Tracks alert state, optional sustain time, and cooldown between repeats."""

    def __init__(
        self,
        cooldown_minutes: int,
        hold_enabled: bool = False,
        hold_minutes: int = 5,
    ) -> None:
        self.cooldown_seconds = 0
        self.hold_enabled = False
        self.hold_seconds = 0
        self._rack_state: dict[str, RackStatus] = {}
        self._pdu_state: dict[str, PduStatus] = {}
        self._last_sent: dict[str, float] = {}
        # rack -> (pending status, seconds already sustained, last observation time)
        self._hold_candidate: dict[str, tuple[RackStatus, float, float]] = {}
        self.apply_timing(cooldown_minutes, hold_enabled, hold_minutes)

    def apply_timing(self, cooldown_minutes: int, hold_enabled: bool, hold_minutes: int) -> None:
        self.cooldown_seconds = cooldown_minutes * 60
        self.hold_enabled = hold_enabled
        self.hold_seconds = max(1, hold_minutes) * 60

    def _key(self, prefix: str, name: str, status: str) -> str:
        return f"{prefix}:{name}:{status}"

    def _can_send(self, key: str) -> bool:
        last = self._last_sent.get(key, 0)
        return (time.monotonic() - last) >= self.cooldown_seconds

    def _mark_sent(self, key: str) -> None:
        self._last_sent[key] = time.monotonic()

    @staticmethod
    def _rack_telemetry_incomplete(rack: RackReading) -> bool:
        """True when any PDU is offline — cached kW must not drive threshold alerts."""
        return any(p.status in (PduStatus.STALE, PduStatus.UNREACHABLE) for p in rack.pdus)

    @staticmethod
    def _pdu_offline(status: PduStatus) -> bool:
        return status in (PduStatus.STALE, PduStatus.UNREACHABLE)

    def _hold_note(self) -> str:
        if not self.hold_enabled or self.hold_seconds <= 0:
            return ""
        minutes = max(1, int(round(self.hold_seconds / 60)))
        unit = "minute" if minutes == 1 else "minutes"
        return f"This reading held for at least {minutes} {unit} before the alert was sent.\n"

    def _freeze_hold(self, rack_name: str) -> None:
        """Drop time spent without a fresh reading so a link gap cannot satisfy the hold."""
        candidate = self._hold_candidate.get(rack_name)
        if candidate is None:
            return
        status, accumulated, _last_seen = candidate
        self._hold_candidate[rack_name] = (status, accumulated, time.monotonic())

    def _status_after_hold(self, rack_name: str, observed: RackStatus) -> RackStatus:
        """Return the status alerts should treat as current.

        With hold disabled, that is the reading itself. With hold enabled, a new
        status is used only after it has been seen continuously for the hold time.
        """
        if not self.hold_enabled or self.hold_seconds <= 0:
            self._hold_candidate.pop(rack_name, None)
            return observed

        confirmed = self._rack_state.get(rack_name, RackStatus.UNKNOWN)
        if observed == confirmed:
            self._hold_candidate.pop(rack_name, None)
            return observed

        now = time.monotonic()
        candidate = self._hold_candidate.get(rack_name)
        if candidate is None or candidate[0] != observed:
            self._hold_candidate[rack_name] = (observed, 0.0, now)
            return confirmed

        status, accumulated, last_seen = candidate
        accumulated += max(0.0, now - last_seen)
        if accumulated >= self.hold_seconds:
            self._hold_candidate.pop(rack_name, None)
            return observed

        self._hold_candidate[rack_name] = (status, accumulated, now)
        return confirmed

    def process(
        self,
        racks: list[RackReading],
        notifier: AlertNotifier,
    ) -> None:
        for rack in racks:
            prev = self._rack_state.get(rack.name, RackStatus.UNKNOWN)
            incomplete = self._rack_telemetry_incomplete(rack)

            # Incomplete polls keep last-known kW for the UI; do not treat that as a
            # real threshold crossing (avoids false over-wattage alerts on link drops).
            if incomplete:
                self._freeze_hold(rack.name)
            else:
                curr = self._status_after_hold(rack.name, rack.status)
                hold_note = self._hold_note()
                if curr in (RackStatus.WARNING, RackStatus.CRITICAL) and curr != prev:
                    key = self._key("rack", rack.name, curr.value)
                    if self._can_send(key):
                        level = "WARNING" if curr == RackStatus.WARNING else "CRITICAL"
                        severity = "warning" if curr == RackStatus.WARNING else "critical"
                        notifier.send(
                            subject=f"[Rack Power Monitor] {level}: {rack.name} at {rack.power_kw:.2f} kW",
                            body=(
                                f"Rack {rack.name} has crossed the {level.lower()} threshold.\n\n"
                                f"Current draw: {rack.power_kw:.2f} kW\n"
                                f"Warning threshold: {rack.warning_kw:.2f} kW\n"
                                f"Critical threshold: {rack.critical_kw:.2f} kW\n"
                                f"{hold_note}"
                            ),
                            severity=severity,
                        )
                        self._mark_sent(key)

                if prev in (RackStatus.WARNING, RackStatus.CRITICAL) and curr == RackStatus.OK:
                    key = self._key("rack", rack.name, "recovery")
                    if self._can_send(key):
                        notifier.send(
                            subject=f"[Rack Power Monitor] RECOVERED: {rack.name} back to normal",
                            body=(
                                f"Rack {rack.name} is back under the warning threshold.\n\n"
                                f"Current draw: {rack.power_kw:.2f} kW\n"
                                f"{hold_note}"
                            ),
                            severity="recovery",
                        )
                        self._mark_sent(key)

                self._rack_state[rack.name] = curr

            for pdu in rack.pdus:
                pdu_key = f"{rack.name}:{pdu.host}"
                prev_pdu = self._pdu_state.get(pdu_key, PduStatus.OK)
                curr_pdu = pdu.status

                if self._pdu_offline(curr_pdu) and not self._pdu_offline(prev_pdu):
                    key = self._key("pdu", pdu_key, "unreachable")
                    if self._can_send(key):
                        notifier.send(
                            subject=f"[Rack Power Monitor] PDU UNREACHABLE: {pdu.name} ({pdu.host})",
                            body=(
                                f"PDU {pdu.name} at {pdu.host} is unreachable.\n"
                                f"Rack: {rack.name}\n"
                                f"Error: {pdu.error or 'timeout'}\n"
                            ),
                            severity="critical",
                        )
                        self._mark_sent(key)

                if curr_pdu == PduStatus.OK and self._pdu_offline(prev_pdu):
                    key = self._key("pdu", pdu_key, "recovery")
                    if self._can_send(key):
                        notifier.send(
                            subject=f"[Rack Power Monitor] PDU RECOVERED: {pdu.name} ({pdu.host})",
                            body=f"PDU {pdu.name} at {pdu.host} is responding again.",
                            severity="recovery",
                        )
                        self._mark_sent(key)

                self._pdu_state[pdu_key] = curr_pdu


class Poller:
    def __init__(self, config_path: str) -> None:
        self.config_path = config_path
        self._config = load_config(config_path)
        self._lock = threading.Lock()
        self._state = DashboardState(poll_interval_seconds=self._config.poll_interval_seconds)
        self._history = PowerHistory(history_path_for(config_path))
        self._alert_tracker = AlertTracker(
            self._config.alert_cooldown_minutes,
            self._config.alert_hold_enabled,
            self._config.alert_hold_minutes,
        )
        self._last_pdu_readings: dict[str, PduReading] = {}
        self._api_key_persist_at: dict[str, datetime] = {}
        self._task: asyncio.Task[None] | None = None
        self._stop: asyncio.Event | None = None
        self._init_state_from_config()

    @property
    def config(self) -> AppConfig:
        with self._lock:
            return self._config

    def get_state(self) -> DashboardState:
        with self._lock:
            config = self._config
            maintenance = config.maintenance
            names = {rack.name for rack in self._state.racks}
            return DashboardState(
                racks=list(self._state.racks),
                last_poll=self._state.last_poll,
                poll_interval_seconds=self._state.poll_interval_seconds,
                history={
                    name: points
                    for name, points in self._history.samples(hours=24).items()
                    if name in names
                },
                periods={
                    name: periods
                    for name, periods in self._history.periods().items()
                    if name in names
                },
                maintenance_enabled=is_maintenance_active(maintenance),
                maintenance_message=maintenance.message if is_maintenance_active(maintenance) else "",
                alerts_silenced=should_silence_alerts(maintenance),
            )

    def mutate_api_keys(
        self,
        mutator: Callable[[list[ApiKeyConfig]], list[ApiKeyConfig]],
    ) -> list[ApiKeyConfig]:
        """Replace API keys and write config without clearing live readings."""
        with self._lock:
            updated = mutator(list(self._config.api_keys))
            data = config_to_dict(self._config, mask_secrets=False)
            data["api_keys"] = [api_key_to_dict(key) for key in updated]
            saved = save_config(self.config_path, data)
            self._config = saved
            return list(saved.api_keys)

    def mark_api_key_used(self, key_id: str) -> None:
        with self._lock:
            now = datetime.now(timezone.utc)
            target = next((key for key in self._config.api_keys if key.id == key_id), None)
            if target is None:
                return
            target.last_used_at = now.isoformat()
            last_write = self._api_key_persist_at.get(key_id)
            if last_write is not None and (now - last_write) < timedelta(seconds=60):
                return
            data = config_to_dict(self._config, mask_secrets=False)
            try:
                saved = save_config(self.config_path, data)
            except Exception:
                logger.exception("Failed to record API key use")
                return
            self._config = saved
            self._api_key_persist_at[key_id] = now

    def reload_config(self) -> None:
        with self._lock:
            self._config = load_config(self.config_path)
            self._state.poll_interval_seconds = self._config.poll_interval_seconds
            self._alert_tracker.apply_timing(
                self._config.alert_cooldown_minutes,
                self._config.alert_hold_enabled,
                self._config.alert_hold_minutes,
            )
            self._init_state_from_config()

    def _init_state_from_config(self) -> None:
        self._state.racks = [
            RackReading(
                name=rack.name,
                description=rack.description,
                power_kw=None,
                warning_kw=rack.warning_kw,
                critical_kw=rack.critical_kw,
                status=RackStatus.UNKNOWN,
                pdus=[
                    PduReading(
                        name=pdu.name,
                        host=pdu.host,
                        power_kw=None,
                        energy_kwh=None,
                        status=PduStatus.UNREACHABLE,
                        last_poll=None,
                    )
                    for pdu in rack.pdus
                ],
            )
            for rack in self._config.racks
        ]

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="rack-power-monitor-poller")

    async def stop(self) -> None:
        if self._stop:
            self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._stop = None
        with self._lock:
            self._history.save()

    async def poll_now(self) -> DashboardState:
        await self._poll_once()
        return self.get_state()

    async def _run_loop(self) -> None:
        while self._stop and not self._stop.is_set():
            await self._poll_once()
            interval = self.config.poll_interval_seconds
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                continue

    async def _poll_once(self) -> None:
        config = self.config
        now = datetime.now(timezone.utc)

        try:
            rack_results: list[tuple[RackConfig, list[PduReading]]] = []
            for rack in config.racks:
                tasks = [self._read_pdu(pdu, config, now) for pdu in rack.pdus]
                pdu_readings = list(await asyncio.gather(*tasks))
                rack_results.append((rack, pdu_readings))
        except Exception:
            logger.exception("SNMP poll failed")
            return

        rack_readings = [
            self._aggregate_rack(rack, pdu_readings) for rack, pdu_readings in rack_results
        ]

        if not should_silence_alerts(config.maintenance):
            notifier = AlertNotifier(config.smtp, config.webhooks)
            self._alert_tracker.process(rack_readings, notifier)

        with self._lock:
            self._state.racks = rack_readings
            self._state.last_poll = now
            for rack in rack_readings:
                self._history.record(
                    rack.name,
                    rack.power_kw,
                    now,
                    config.poll_interval_seconds,
                )
            self._history.save()

    async def _read_pdu(self, pdu: PduConfig, config: AppConfig, now: datetime) -> PduReading:
        pdu_id = f"{pdu.host}:{pdu.name}"
        power_result, energy_result = await poll_pdu_power_energy(pdu, config.snmp)

        if not power_result.success:
            prev = self._last_pdu_readings.get(pdu_id)
            if prev and prev.power_kw is not None:
                return PduReading(
                    name=pdu.name,
                    host=pdu.host,
                    power_kw=prev.power_kw,
                    energy_kwh=prev.energy_kwh,
                    status=PduStatus.STALE,
                    last_poll=prev.last_poll,
                    error=power_result.error,
                )
            return PduReading(
                name=pdu.name,
                host=pdu.host,
                power_kw=None,
                energy_kwh=None,
                status=PduStatus.UNREACHABLE,
                last_poll=None,
                error=power_result.error,
            )

        power_kw = power_result.value / config.snmp.power_divisor if power_result.value is not None else None
        energy_kwh = None
        if energy_result.success and energy_result.value is not None:
            energy_kwh = energy_result.value / config.snmp.energy_divisor

        reading = PduReading(
            name=pdu.name,
            host=pdu.host,
            power_kw=power_kw,
            energy_kwh=energy_kwh,
            status=PduStatus.OK,
            last_poll=now,
            error=None,
        )
        self._last_pdu_readings[pdu_id] = reading
        return reading

    def _aggregate_rack(self, rack: RackConfig, pdus: list[PduReading]) -> RackReading:
        reachable = [p for p in pdus if p.status != PduStatus.UNREACHABLE]
        if not reachable:
            return RackReading(
                name=rack.name,
                description=rack.description,
                power_kw=None,
                warning_kw=rack.warning_kw,
                critical_kw=rack.critical_kw,
                status=RackStatus.UNKNOWN,
                pdus=pdus,
            )

        total_kw = sum(p.power_kw or 0 for p in reachable)

        # Threshold status is based on last-known kW only. Stale/unreachable PDUs are
        # surfaced on the PDU itself and must not upgrade the rack to WARNING — that
        # previously caused false over-wattage alerts whenever the link dropped.
        if total_kw >= rack.critical_kw:
            status = RackStatus.CRITICAL
        elif total_kw >= rack.warning_kw:
            status = RackStatus.WARNING
        else:
            status = RackStatus.OK

        headroom = rack.critical_kw - total_kw
        percent = (total_kw / rack.critical_kw * 100) if rack.critical_kw else None

        return RackReading(
            name=rack.name,
            description=rack.description,
            power_kw=round(total_kw, 2),
            warning_kw=rack.warning_kw,
            critical_kw=rack.critical_kw,
            status=status,
            pdus=pdus,
            headroom_kw=round(headroom, 2),
            percent_of_limit=round(percent, 1) if percent is not None else None,
        )
