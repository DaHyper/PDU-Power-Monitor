"""Persistent power history: raw samples plus hourly, daily, weekly, and monthly rollups.

Periods follow the server's local timezone. Weeks start on Monday. Energy (kWh) is
the integral of sampled kW. A gap longer than three poll intervals is not counted,
so time the app was stopped is not treated as continuous load.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SAMPLES_HOURS = 24
SAMPLES_MAX = 3000
RETENTION = {
    "hourly": 24 * 14,
    "daily": 400,
    "weekly": 104,
    "monthly": 36,
}
SERIES_KEYS = {
    "hour": "hourly",
    "day": "daily",
    "week": "weekly",
    "month": "monthly",
}


def history_path_for(config_path: str) -> Path:
    override = os.environ.get("RACK_POWER_MONITOR_HISTORY")
    if override:
        return Path(override)
    return Path(config_path).resolve().parent / "history.json"


def _parse_ts(value: str) -> datetime | None:
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def bucket_start(timestamp: datetime, period: str) -> datetime:
    local = timestamp.astimezone()
    if period == "hour":
        return local.replace(minute=0, second=0, microsecond=0)
    if period == "day":
        return local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        day = local.replace(hour=0, minute=0, second=0, microsecond=0)
        return day - timedelta(days=day.weekday())
    if period == "month":
        return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    raise ValueError(f"unknown period: {period}")


def _blank_rack() -> dict[str, Any]:
    return {
        "last_sample_at": None,
        "last_kw": None,
        "samples": [],
        "hourly": [],
        "daily": [],
        "weekly": [],
        "monthly": [],
    }


def _new_bucket(start: datetime) -> dict[str, Any]:
    return {
        "start": start.isoformat(),
        "sum_kw": 0.0,
        "min_kw": None,
        "max_kw": None,
        "kwh": 0.0,
        "samples": 0,
    }


def _public_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    samples = int(bucket.get("samples") or 0)
    sum_kw = float(bucket.get("sum_kw") or 0)
    min_kw = bucket.get("min_kw")
    max_kw = bucket.get("max_kw")
    return {
        "start": bucket.get("start"),
        "avg_kw": round(sum_kw / samples, 3) if samples else None,
        "min_kw": round(float(min_kw), 3) if min_kw is not None else None,
        "max_kw": round(float(max_kw), 3) if max_kw is not None else None,
        "kwh": round(float(bucket.get("kwh") or 0), 3),
        "samples": samples,
    }


class PowerHistory:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._racks: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("Could not read history file %s; starting empty", self.path)
            self._backup_corrupt()
            return
        racks = raw.get("racks") if isinstance(raw, dict) else None
        if not isinstance(racks, dict):
            logger.warning("History file %s has no racks object; starting empty", self.path)
            return
        loaded: dict[str, dict[str, Any]] = {}
        for name, entry in racks.items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                continue
            rack = _blank_rack()
            rack["last_sample_at"] = entry.get("last_sample_at")
            last_kw = entry.get("last_kw")
            rack["last_kw"] = float(last_kw) if isinstance(last_kw, (int, float)) else None
            samples = entry.get("samples")
            if isinstance(samples, list):
                rack["samples"] = [point for point in samples if isinstance(point, dict) and "t" in point]
            for key in SERIES_KEYS.values():
                buckets = entry.get(key)
                if isinstance(buckets, list):
                    rack[key] = [bucket for bucket in buckets if isinstance(bucket, dict) and bucket.get("start")]
            loaded[name] = rack
        self._racks = loaded

    def _backup_corrupt(self) -> None:
        backup = self.path.with_suffix(".json.bak")
        try:
            self.path.replace(backup)
        except OSError:
            logger.exception("Could not move corrupt history file aside")

    def save(self) -> None:
        payload = {"version": 1, "racks": self._racks}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            logger.exception("Could not save history file %s", self.path)

    def record(
        self,
        rack_name: str,
        power_kw: float | None,
        timestamp: datetime,
        poll_interval_seconds: int,
    ) -> None:
        rack = self._racks.get(rack_name)
        if rack is None:
            rack = _blank_rack()
            self._racks[rack_name] = rack

        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)

        if power_kw is None:
            rack["last_kw"] = None
            rack["last_sample_at"] = timestamp.isoformat()
            return

        power_kw = float(power_kw)
        kwh_delta = self._energy_delta(rack, power_kw, timestamp, poll_interval_seconds)

        rack["samples"].append({"t": timestamp.isoformat(), "kw": round(power_kw, 3)})
        self._trim_samples(rack, timestamp)

        for period, series_key in SERIES_KEYS.items():
            start = bucket_start(timestamp, period)
            bucket = self._bucket_for(rack[series_key], start, RETENTION[series_key])
            bucket["samples"] = int(bucket.get("samples") or 0) + 1
            bucket["sum_kw"] = round(float(bucket.get("sum_kw") or 0) + power_kw, 6)
            min_kw = bucket.get("min_kw")
            max_kw = bucket.get("max_kw")
            bucket["min_kw"] = power_kw if min_kw is None else min(float(min_kw), power_kw)
            bucket["max_kw"] = power_kw if max_kw is None else max(float(max_kw), power_kw)
            bucket["kwh"] = round(float(bucket.get("kwh") or 0) + kwh_delta, 6)

        rack["last_kw"] = power_kw
        rack["last_sample_at"] = timestamp.isoformat()

    def _energy_delta(
        self,
        rack: dict[str, Any],
        power_kw: float,
        timestamp: datetime,
        poll_interval_seconds: int,
    ) -> float:
        last_kw = rack.get("last_kw")
        last_at = _parse_ts(rack.get("last_sample_at") or "")
        if last_kw is None or last_at is None:
            return 0.0
        gap = (timestamp - last_at).total_seconds()
        max_gap = max(180, int(poll_interval_seconds) * 3)
        if gap <= 0 or gap > max_gap:
            return 0.0
        return ((float(last_kw) + power_kw) / 2.0) * (gap / 3600.0)

    def _trim_samples(self, rack: dict[str, Any], now: datetime) -> None:
        cutoff = now - timedelta(hours=SAMPLES_HOURS)
        kept = []
        for point in rack["samples"]:
            ts = _parse_ts(str(point.get("t", "")))
            if ts is not None and ts >= cutoff:
                kept.append(point)
        if len(kept) > SAMPLES_MAX:
            kept = kept[-SAMPLES_MAX:]
        rack["samples"] = kept

    def _bucket_for(self, buckets: list[dict[str, Any]], start: datetime, limit: int) -> dict[str, Any]:
        key = start.isoformat()
        for bucket in reversed(buckets):
            if bucket.get("start") == key:
                return bucket
        bucket = _new_bucket(start)
        buckets.append(bucket)
        buckets.sort(key=lambda item: _parse_ts(str(item.get("start", ""))) or datetime.min.replace(tzinfo=timezone.utc))
        overflow = len(buckets) - limit
        if overflow > 0:
            del buckets[:overflow]
        if bucket not in buckets:
            buckets.append(bucket)
        return bucket

    def samples(self, hours: float = 24) -> dict[str, list[dict[str, Any]]]:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        result: dict[str, list[dict[str, Any]]] = {}
        for name, rack in self._racks.items():
            filtered = []
            for point in rack.get("samples", []):
                ts = _parse_ts(str(point.get("t", "")))
                if ts is not None and ts >= cutoff and "kw" in point:
                    filtered.append({"t": point["t"], "kw": point.get("kw")})
            result[name] = filtered
        return result

    def periods(self, now: datetime | None = None) -> dict[str, dict[str, Any]]:
        if now is None:
            now = datetime.now(timezone.utc)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        current_starts = {period: bucket_start(now, period).isoformat() for period in SERIES_KEYS}
        result: dict[str, dict[str, Any]] = {}
        for name, rack in self._racks.items():
            entry: dict[str, Any] = {}
            for period, series_key in SERIES_KEYS.items():
                buckets = [
                    _public_bucket(bucket)
                    for bucket in rack.get(series_key, [])
                    if int(bucket.get("samples") or 0) > 0
                ]
                entry[series_key] = buckets
                entry[period] = next((bucket for bucket in buckets if bucket["start"] == current_starts[period]), None)
            result[name] = entry
        return result
