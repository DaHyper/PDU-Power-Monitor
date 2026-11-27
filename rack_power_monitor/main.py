from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Security, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates
from pydantic import BaseModel

import yaml

from rack_power_monitor import __version__
from rack_power_monitor.alerts import AlertNotifier
from rack_power_monitor.api_keys import (
    ApiKeyError,
    ApiKeyNotFound,
    create_api_key,
    delete_api_key,
    extract_api_key,
    match_api_key,
    public_api_key,
    update_api_key,
)
from rack_power_monitor.config import (
    ApiKeyConfig,
    PduConfig,
    config_to_dict,
    config_to_yaml,
    load_config,
    merge_config_update,
    save_config,
)
from rack_power_monitor.poller import Poller
from rack_power_monitor.snmp_client import test_pdu_connection

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

DEFAULT_CONFIG = os.environ.get("RACK_POWER_MONITOR_CONFIG", str(BASE_DIR / "config.yaml"))


def _resolve_config_path() -> str:
    if Path(DEFAULT_CONFIG).exists():
        return DEFAULT_CONFIG
    example = BASE_DIR / "config.example.yaml"
    if example.exists():
        return str(example)
    return DEFAULT_CONFIG


config_path = _resolve_config_path()
poller = Poller(config_path)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await poller.start()
    yield
    await poller.stop()


app = FastAPI(
    title="Rack Power Monitor",
    version=__version__,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


class ConfigUpdate(BaseModel):
    poll_interval_seconds: int | None = None
    alert_cooldown_minutes: int | None = None
    alert_hold_enabled: bool | None = None
    alert_hold_minutes: int | None = None
    snmp: dict | None = None
    racks: list[dict] | None = None
    smtp: dict | None = None
    webhooks: list[dict] | None = None
    maintenance: dict | None = None
    server: dict | None = None


class PduTestRequest(BaseModel):
    host: str
    community: str = "public"
    snmp_version: str | None = None


class ApiKeyCreate(BaseModel):
    name: str
    expires_at: str
    description: str = ""


class ApiKeyUpdate(BaseModel):
    name: str | None = None
    expires_at: str | None = None
    description: str | None = None


_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, scheme_name="ApiKey")


def _api_key_http_error(exc: ApiKeyError, status_code: int = 400) -> HTTPException:
    headers = {"WWW-Authenticate": "ApiKey"} if status_code == 401 else None
    return HTTPException(status_code=status_code, detail=str(exc), headers=headers)


def require_api_key(
    x_api_key: str | None = Security(_api_key_header),
    authorization: str | None = Header(default=None),
) -> ApiKeyConfig:
    try:
        token = extract_api_key(x_api_key, authorization)
        record = match_api_key(poller.config.api_keys, token)
    except ApiKeyError as exc:
        raise _api_key_http_error(exc, status_code=401) from exc
    poller.mark_api_key_used(record.id)
    return record


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {"version": __version__},
    )


@app.get("/config", response_class=HTMLResponse)
async def config_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "config.html",
        {"version": __version__},
    )


@app.get("/docs", response_class=HTMLResponse)
async def docs_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "docs.html",
        {"version": __version__},
    )


@app.get("/api/status")
async def api_status() -> JSONResponse:
    return JSONResponse(poller.get_state().to_dict())


@app.post("/api/refresh")
async def api_refresh() -> JSONResponse:
    state = await poller.poll_now()
    return JSONResponse(state.to_dict())


@app.get("/api/config")
async def api_get_config() -> JSONResponse:
    config = poller.config
    data = config_to_dict(config)
    if data["smtp"].get("password"):
        data["smtp"]["password"] = "********"
    return JSONResponse(data)


@app.put("/api/config")
async def api_save_config(body: ConfigUpdate) -> JSONResponse:
    try:
        update = body.model_dump(exclude_none=True)
        merged = merge_config_update(poller.config, update)
        save_config(config_path, merged)
        poller.reload_config()
        data = config_to_dict(poller.config)
        if data["smtp"].get("password"):
            data["smtp"]["password"] = "********"
        return JSONResponse({"ok": True, "config": data})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/config/export")
async def api_export_config() -> Response:
    yaml_text = config_to_yaml(poller.config, mask_secrets=False)
    return Response(
        content=yaml_text,
        media_type="application/x-yaml",
        headers={
            "Content-Disposition": 'attachment; filename="rack-power-monitor-config.yaml"',
        },
    )


@app.post("/api/config/import")
async def api_import_config(file: UploadFile = File(...)) -> JSONResponse:
    try:
        raw = await file.read()
        data = yaml.safe_load(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Config must be a YAML mapping")
        save_config(config_path, data)
        poller.reload_config()
        result = config_to_dict(poller.config, mask_secrets=True)
        if result["smtp"].get("password"):
            result["smtp"]["password"] = "********"
        return JSONResponse({"ok": True, "config": result})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/test/pdu")
async def api_test_pdu(body: PduTestRequest) -> JSONResponse:
    config = poller.config
    pdu = PduConfig(
        name="test",
        host=body.host,
        community=body.community,
        snmp_version=body.snmp_version,
    )
    result = await test_pdu_connection(pdu, config.snmp)
    if result.success and result.value is not None:
        power_kw = result.value / config.snmp.power_divisor
        return JSONResponse(
            {
                "ok": True,
                "raw_value": result.value,
                "power_kw": round(power_kw, 3),
            }
        )
    return JSONResponse({"ok": False, "error": result.error or "Unknown error"})


@app.post("/api/test/pdu/all")
async def api_test_all_pdus() -> JSONResponse:
    config = poller.config
    tasks = []
    meta = []
    for rack in config.racks:
        for pdu in rack.pdus:
            tasks.append(test_pdu_connection(pdu, config.snmp))
            meta.append((rack.name, pdu))
    snmp_results = await asyncio.gather(*tasks)

    results = []
    for (rack_name, pdu), result in zip(meta, snmp_results, strict=True):
        entry = {
            "rack": rack_name,
            "name": pdu.name,
            "host": pdu.host,
            "ok": result.success,
            "error": result.error,
        }
        if result.success and result.value is not None:
            entry["raw_value"] = result.value
            entry["power_kw"] = round(result.value / config.snmp.power_divisor, 3)
        results.append(entry)
    return JSONResponse({"results": results})


@app.post("/api/test/smtp")
async def api_test_smtp() -> JSONResponse:
    notifier = AlertNotifier(poller.config.smtp, poller.config.webhooks)
    if not notifier.email.configured:
        raise HTTPException(status_code=400, detail="SMTP not configured")
    try:
        notifier.send_test_email()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return JSONResponse({"ok": True})


@app.get("/api/keys")
async def api_list_keys() -> JSONResponse:
    keys = [public_api_key(key) for key in poller.config.api_keys]
    return JSONResponse({"keys": keys})


@app.post("/api/keys", status_code=201)
async def api_create_key(body: ApiKeyCreate) -> JSONResponse:
    try:
        token, record = create_api_key(
            body.name,
            body.expires_at,
            body.description,
            list(poller.config.api_keys),
        )

        def add(existing: list[ApiKeyConfig]) -> list[ApiKeyConfig]:
            if any(key.name.casefold() == record.name.casefold() for key in existing):
                raise ApiKeyError("An API key with this name already exists")
            return [*existing, record]

        poller.mutate_api_keys(add)
    except ApiKeyError as exc:
        raise _api_key_http_error(exc) from exc
    return JSONResponse(
        {"key": token, "api_key": public_api_key(record)},
        status_code=201,
    )


@app.patch("/api/keys/{key_id}")
async def api_update_key(key_id: str, body: ApiKeyUpdate) -> JSONResponse:
    try:
        updated = poller.mutate_api_keys(
            lambda existing: update_api_key(
                existing,
                key_id,
                name=body.name,
                expires_at=body.expires_at,
                description=body.description,
            )
        )
    except ApiKeyNotFound as exc:
        raise _api_key_http_error(exc, status_code=404) from exc
    except ApiKeyError as exc:
        raise _api_key_http_error(exc) from exc
    record = next(key for key in updated if key.id == key_id)
    return JSONResponse({"api_key": public_api_key(record)})


@app.delete("/api/keys/{key_id}")
async def api_delete_key(key_id: str) -> JSONResponse:
    try:
        poller.mutate_api_keys(lambda existing: delete_api_key(existing, key_id))
    except ApiKeyNotFound as exc:
        raise _api_key_http_error(exc, status_code=404) from exc
    return JSONResponse({"ok": True})


def _kw(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value, 3)


def rack_power_payload(state) -> dict[str, object]:
    """Current kW for every rack, plus the sum. No per-PDU breakdown."""
    racks = [{"name": rack.name, "power_kw": _kw(rack.power_kw)} for rack in state.racks]
    known = [rack.power_kw for rack in state.racks if rack.power_kw is not None]
    total = round(sum(known), 3) if known else None
    return {"total_kw": total, "racks": racks}


def pdu_power_payload(state) -> dict[str, object]:
    """Current kW for each PDU. Separate from the rack summary."""
    pdus = [
        {"rack": rack.name, "name": pdu.name, "power_kw": _kw(pdu.power_kw)}
        for rack in state.racks
        for pdu in rack.pdus
    ]
    return {"pdus": pdus}


_HISTORY_RANGES = {
    "24h": "samples",
    "hourly": "hourly",
    "daily": "daily",
    "weekly": "weekly",
    "monthly": "monthly",
}


def history_payload(state, range_name: str | None = None) -> dict[str, object]:
    """Saved kW over time for each rack. Same series the dashboard charts."""
    selected = None
    if range_name is not None:
        selected = _HISTORY_RANGES.get(range_name)
        if selected is None:
            choices = ", ".join(_HISTORY_RANGES)
            raise ValueError(f"range must be one of: {choices}")

    racks = []
    for rack in state.racks:
        periods = state.periods.get(rack.name) or {}
        series = {
            "samples": list(state.history.get(rack.name) or []),
            "hourly": list(periods.get("hourly") or []),
            "daily": list(periods.get("daily") or []),
            "weekly": list(periods.get("weekly") or []),
            "monthly": list(periods.get("monthly") or []),
        }
        entry: dict[str, object] = {"name": rack.name}
        if selected is None:
            entry.update(series)
        else:
            entry[selected] = series[selected]
        racks.append(entry)
    return {"racks": racks}


@app.get("/v1/power")
async def v1_power(_key: ApiKeyConfig = Depends(require_api_key)) -> JSONResponse:
    return JSONResponse(rack_power_payload(poller.get_state()))


@app.get("/v1/pdus")
async def v1_pdus(_key: ApiKeyConfig = Depends(require_api_key)) -> JSONResponse:
    return JSONResponse(pdu_power_payload(poller.get_state()))


@app.get("/v1/history")
async def v1_history(
    _key: ApiKeyConfig = Depends(require_api_key),
    range_name: str | None = Query(default=None, alias="range"),
) -> JSONResponse:
    try:
        payload = history_payload(poller.get_state(), range_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(payload)


@app.post("/api/test/webhooks")
async def api_test_webhooks() -> JSONResponse:
    notifier = AlertNotifier(poller.config.smtp, poller.config.webhooks)
    if not notifier.webhooks.configured:
        raise HTTPException(status_code=400, detail="No webhooks configured")
    try:
        notifier.send_test_webhooks()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return JSONResponse({"ok": True})


def main() -> None:
    cfg_path = _resolve_config_path()
    try:
        config = load_config(cfg_path)
    except FileNotFoundError:
        print(f"Config not found: {cfg_path}", file=sys.stderr)
        print("Copy config.example.yaml to config.yaml and edit it.", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        print(f"Failed to load config ({cfg_path}): {exc}", file=sys.stderr)
        sys.exit(1)

    import uvicorn

    print(f"Rack Power Monitor starting on http://{config.server.host}:{config.server.port}")
    print(f"Config: {cfg_path}")

    try:
        uvicorn.run(
            "rack_power_monitor.main:app",
            host=config.server.host,
            port=config.server.port,
            reload=False,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Server failed to start: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
