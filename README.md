# Rack Power Monitor

Per-rack power monitoring for APC PDUs. Combines **kW draw** across multiple PDUs via SNMP and alerts before you hit your colo power cap.

## Features

- **SNMP polling** of APC AP8841 PDUs (rPDU2 MIB, SNMP v2c)
- **Per-rack aggregation** — sums power from configured PDUs per rack
- **Web dashboard** with OK / Warning / Danger states and per-PDU breakdown
- **Configuration UI** for PDUs, thresholds, poll interval, and SMTP alerts
- **Email alerts** with cooldown (warning, critical, PDU unreachable, recovery)
- **Webhook alerts** for Slack, Discord, or custom JSON endpoints
- **Power history** saved across restarts — 24-hour chart plus hourly, daily, weekly, and monthly average, peak, and energy
- **SNMP v3** support (auth/priv protocols configurable)
- **Maintenance mode** to silence alerts during planned work
- **Config export/import** (download/upload YAML from the config page)
- **External API** with named, expiring keys (the secret is shown once)
- **Stale/unreachable PDUs** are clearly flagged — never silently shown as zero
- Single **YAML config file** — no hardcoded IPs or credentials

## Quick start

### 1. Copy and edit config

```bash
cp config.example.yaml config.yaml
# Edit config.yaml with your PDU IPs, community strings, racks, and SMTP settings
```

### 2. Verify SNMP OIDs (important)

APC firmware returns power in scaled integer units. Confirm with a live walk:

```bash
snmpwalk -v2c -c public 10.0.1.11 1.3.6.1.4.1.318.1.1.26.4.3.1.5
```

Adjust `snmp.power_divisor` in config until the dashboard matches your expected kW reading. Common values:

| Raw SNMP value | Divisor | Result |
|----------------|---------|--------|
| 1410 (watts)   | 1000    | 1.41 kW |
| 14100 (tenths of W) | 10000 | 1.41 kW |

### 3. Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
rack-power-monitor
# or: python -m rack_power_monitor.main
```

Open http://localhost:8080 for the dashboard and http://localhost:8080/config for settings.

**Mac users:** see [MAC_SETUP.md](MAC_SETUP.md) for full step-by-step instructions.

### 4. Docker

```bash
cp config.example.yaml config.yaml
# edit config.yaml
docker build -t rack-power-monitor .
docker run -d -p 8080:8080 \
  -v $(pwd)/config.yaml:/app/config.yaml \
  -v $(pwd)/data:/app/data \
  rack-power-monitor
```

History is stored in `data/history.json` inside the container (`/app/data`). Mount that directory so it survives container recreation.

## Configuration

All settings live in `config.yaml`:

| Section | Purpose |
|---------|---------|
| `poll_interval_seconds` | How often to poll PDUs (30–60s typical) |
| `alert_cooldown_minutes` | Minimum time between repeat alert emails |
| `alert_hold_enabled` | When on, threshold alerts wait until the reading holds |
| `alert_hold_minutes` | How long a rack must stay in a state before that alert is sent |
| `snmp` | OIDs, timeout, power scaling divisor |
| `racks` | Rack name, description, thresholds, PDU list |
| `smtp` | Host, port, TLS, auth, recipients |
| `webhooks` | Slack/Discord/custom webhook URLs and format |

### Threshold logic (kW draw)

Per rack, combined instantaneous power from all reachable PDUs:

- **OK** (green): below warning threshold (default 2.5 kW)
- **Warning** (yellow): at or above warning threshold
- **Danger** (red): at or above critical threshold (default 3.0 kW)

> **Note:** Colo caps are almost always **kW** (instantaneous draw), not kWh (energy over time). Threshold alerts use kW draw. The dashboard also keeps energy (kWh) estimated by integrating sampled kW.

### History

Readings are written to `history.json` next to the config file. Set `RACK_POWER_MONITOR_HISTORY` to use a different path. In Docker the default path is `/app/data/history.json`.

Each rack stores average, minimum, peak kW, and energy for the current hour, day, week, and month. Older buckets are kept so the chart can switch range: 14 days of hours, 400 days, 2 years of weeks, and 3 years of months. The 24-hour chart uses the raw samples. Periods follow the server's local timezone, and weeks start on Monday.

Energy is not counted across a gap longer than three poll intervals, so time the app was stopped is not treated as continuous load.

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/status` | Current rack/PDU readings |
| POST | `/api/refresh` | Force immediate poll |
| GET/PUT | `/api/config` | Read/save configuration |
| POST | `/api/test/pdu` | Test single PDU SNMP |
| POST | `/api/test/pdu/all` | Test all configured PDUs |
| POST | `/api/test/smtp` | Send test alert email |
| POST | `/api/test/webhooks` | Send test webhook |
| GET | `/api/config/export` | Download config as YAML |
| POST | `/api/config/import` | Upload and apply YAML config |
| GET | `/api/keys` | List API keys (name, prefix, expiration — never the secret) |
| POST | `/api/keys` | Create a key. The response includes the secret once |
| PATCH | `/api/keys/{id}` | Rename a key or change its note or expiration |
| DELETE | `/api/keys/{id}` | Revoke a key |

### External API

Callers send a key created on the Configuration page. Each key needs a name and an expiration date. The secret is returned once at creation and is not shown again. A key can read current kW and the saved history. It cannot change settings or trigger a poll.

`GET /v1/power` is the draw across every rack. PDU detail is a separate call, `GET /v1/pdus`. History is another call, `GET /v1/history`.

```bash
curl -H "X-API-Key: rpm_..." http://localhost:8080/v1/power
# or: -H "Authorization: Bearer rpm_..."
curl -H "X-API-Key: rpm_..." http://localhost:8080/v1/pdus
curl -H "X-API-Key: rpm_..." "http://localhost:8080/v1/history?range=daily"
```

| Method | Path | Description |
|--------|------|-------------|
| GET | `/v1/power` | Current kW total and each rack |
| GET | `/v1/pdus` | Current kW for each PDU |
| GET | `/v1/history` | kW over time for each rack. Optional `range`: `24h`, `hourly`, `daily`, `weekly`, `monthly` |

`24h` is the raw samples (`t`, `kw`). The other ranges are each bucket’s average, minimum, maximum, and energy (`avg_kw`, `min_kw`, `max_kw`, `kwh`). Omit `range` to get every series.

## Project structure

```
rack_power_monitor/   Python package (SNMP, polling, alerts, API)
templates/          Dashboard and config HTML
static/             CSS and JavaScript
config.example.yaml Example configuration
Dockerfile          Container build
```

## License

MIT
