const STATUS_LABELS = {
  ok: "Normal",
  warning: "Warning",
  critical: "Danger",
  unknown: "Unknown",
};

let pollTimer = null;
let chartRange = "24h";
let lastData = null;

const CHART_LABELS = {
  "24h": "Last 24 hours",
  hourly: "Hourly averages",
  daily: "Daily averages",
  weekly: "Weekly averages",
  monthly: "Monthly averages",
};

const PERIOD_STATS = [
  ["hour", "This hour"],
  ["day", "Today"],
  ["week", "This week"],
  ["month", "This month"],
];

async function fetchStatus() {
  const res = await fetch("/api/status");
  if (!res.ok) throw new Error("Failed to fetch status");
  return res.json();
}

function formatKw(value) {
  if (value == null) return "—";
  return value.toFixed(2);
}

function formatKwh(value) {
  if (value == null) return "—";
  if (value >= 100) return value.toFixed(0);
  if (value >= 10) return value.toFixed(1);
  return value.toFixed(2);
}

function chartSeries(samples, periods) {
  if (chartRange === "24h") {
    return { label: CHART_LABELS["24h"], points: samples || [] };
  }
  const buckets = Array.isArray(periods?.[chartRange]) ? periods[chartRange] : [];
  return {
    label: CHART_LABELS[chartRange] || chartRange,
    points: buckets
      .filter((bucket) => bucket.avg_kw != null)
      .map((bucket) => ({ t: bucket.start, kw: bucket.avg_kw })),
  };
}

function syncRangeButtons() {
  document.querySelectorAll("#history-ranges button").forEach((el) => {
    const on = el.dataset.range === chartRange;
    el.classList.toggle("active", on);
    el.setAttribute("aria-pressed", on ? "true" : "false");
  });
  const label = document.getElementById("history-label");
  if (label) label.textContent = CHART_LABELS[chartRange] || "History";
}

function renderPeriodStats(periods) {
  const cells = PERIOD_STATS.map(([key, label]) => {
    const bucket = periods && periods[key];
    if (!bucket || !bucket.samples) {
      return `
        <div class="period-stat">
          <div class="period-label">${label}</div>
          <div class="period-avg">—</div>
          <div class="period-detail">No samples yet</div>
        </div>`;
    }
    return `
      <div class="period-stat" title="${bucket.samples} samples">
        <div class="period-label">${label}</div>
        <div class="period-avg">${formatKw(bucket.avg_kw)} <span>kW avg</span></div>
        <div class="period-detail">${formatKw(bucket.min_kw)}–${formatKw(bucket.max_kw)} kW</div>
        <div class="period-detail">${formatKwh(bucket.kwh)} kWh</div>
      </div>`;
  }).join("");
  return `<div class="period-stats">${cells}</div>`;
}

function renderSparkline(points, warningKw, criticalKw, label) {
  const empty = `<div class="sparkline-wrap"><div class="sparkline-empty">Collecting ${label.toLowerCase()}…</div></div>`;
  const valid = (points || []).filter((p) => p.kw != null);
  if (!valid.length) return empty;

  const w = 300;
  const h = 52;
  const pad = 3;
  const maxY = Math.max(criticalKw * 1.15, ...valid.map((p) => p.kw), 0.5);
  const yFor = (kw) => h - pad - (kw / maxY) * (h - pad * 2);
  const warnY = yFor(warningKw);
  const critY = yFor(criticalKw);

  let series = "";
  if (valid.length === 1) {
    const y = yFor(valid[0].kw);
    series = `<circle cx="${(w / 2).toFixed(1)}" cy="${y.toFixed(1)}" r="3" class="sparkline-line"/>`;
  } else {
    const coords = valid
      .map((p, i) => {
        const x = pad + (i / (valid.length - 1)) * (w - pad * 2);
        return `${x.toFixed(1)},${yFor(p.kw).toFixed(1)}`;
      })
      .join(" ");
    series = `<polyline points="${coords}" class="sparkline-line"/>`;
  }

  return `
    <div class="sparkline-wrap">
      <div class="sparkline-header">
        <span>${label}</span>
        <span class="sparkline-legend">
          <span class="legend-warn">— warn</span>
          <span class="legend-crit">— limit</span>
        </span>
      </div>
      <svg class="sparkline" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
        <line x1="${pad}" y1="${warnY}" x2="${w - pad}" y2="${warnY}" class="sparkline-warn-line"/>
        <line x1="${pad}" y1="${critY}" x2="${w - pad}" y2="${critY}" class="sparkline-crit-line"/>
        ${series}
      </svg>
    </div>`;
}

function renderRackCard(rack, history, periods) {
  const status = rack.status || "unknown";
  const pct = rack.percent_of_limit ?? 0;
  const barWidth = Math.min(pct, 100);
  const series = chartSeries(history, periods);
  const sparkline = renderSparkline(series.points, rack.warning_kw, rack.critical_kw, series.label);
  const periodStats = renderPeriodStats(periods);

  const pduHtml = rack.pdus
    .map((pdu) => {
      const cls = pdu.status === "unreachable" ? "unreachable" : pdu.status === "stale" ? "stale" : "";
      const power = pdu.power_kw != null ? `${formatKw(pdu.power_kw)} kW` : "—";
      const err = pdu.error ? `<div class="pdu-error">${pdu.error}</div>` : "";
      return `
        <div class="pdu-item ${cls}">
          <div class="pdu-item-header">
            <span>🔗</span> ${pdu.name}
          </div>
          <div class="pdu-power">${power}</div>
          <div class="pdu-host">${pdu.host}</div>
          ${err}
        </div>`;
    })
    .join("");

  return `
    <div class="rack-card status-${status}">
      <div class="rack-header">
        <div>
          <div class="rack-name">${rack.name}</div>
          <div class="rack-description">${rack.description || rack.location || ""}</div>
        </div>
        <span class="status-badge ${status}">${STATUS_LABELS[status] || status}</span>
      </div>
      <div class="rack-power">
        <span class="power-value ${status}">${formatKw(rack.power_kw)}</span>
        <span class="power-limit"> kW / ${formatKw(rack.critical_kw)} kW limit</span>
      </div>
      <div class="progress-bar">
        <div class="progress-fill ${status}" style="width: ${barWidth}%"></div>
      </div>
      <div class="rack-meta">
        <span>${pct}% of limit</span>
        <span class="headroom ${status}">${formatKw(rack.headroom_kw)} kW headroom</span>
      </div>
      ${periodStats}
      ${sparkline}
      <div class="pdu-list">${pduHtml}</div>
    </div>`;
}

function renderCombinedView(racks) {
  const section = document.getElementById("combined-view");
  if (!racks.length) {
    section.hidden = true;
    return;
  }
  section.hidden = false;

  const maxCritical = Math.max(...racks.map((r) => r.critical_kw));
  const maxWarning = Math.max(...racks.map((r) => r.warning_kw));
  const totalKw = racks.reduce((sum, r) => sum + (r.power_kw || 0), 0);

  const rackParts = racks
    .map((r) => `${r.name} <strong>${formatKw(r.power_kw)} kW</strong>`)
    .join(" · ");

  document.getElementById("combined-summary").innerHTML =
    `${rackParts} · Warn at <strong>${formatKw(maxWarning)} kW</strong> · Limit <span class="limit">${formatKw(maxCritical)} kW</span>`;

  const scaleMax = maxCritical * 1.2;
  const warnPct = (maxWarning / scaleMax) * 100;
  const critPct = ((maxCritical - maxWarning) / scaleMax) * 100;
  const okPct = 100 - warnPct - critPct;

  const track = document.getElementById("gauge-track");
  track.querySelector(".gauge-zone-ok").style.width = `${okPct}%`;
  track.querySelector(".gauge-zone-warn").style.width = `${warnPct}%`;
  track.querySelector(".gauge-zone-critical").style.width = `${critPct}%`;

  const markerPct = (maxCritical / scaleMax) * 100;
  const marker = document.getElementById("gauge-marker");
  marker.style.left = `${markerPct}%`;
  document.getElementById("gauge-limit-label").style.left = `${markerPct}%`;
  document.getElementById("gauge-limit-label").textContent = `${formatKw(maxCritical)} kW`;

  const arrowPct = Math.min((totalKw / scaleMax) * 100, 100);
  document.getElementById("gauge-arrow").style.left = `${arrowPct}%`;
}

function updateMaintenanceBanner(data) {
  const banner = document.getElementById("maintenance-banner");
  if (!data.maintenance_enabled) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  const silence = data.alerts_silenced ? "Alerts silenced." : "Alerts active.";
  const msg = data.maintenance_message || "Maintenance mode is active.";
  banner.innerHTML = `<strong>Maintenance mode</strong> — ${msg} ${silence}`;
}

function updateHeader(racks, interval) {
  const pduCount = racks.reduce((n, r) => n + r.pdus.length, 0);
  document.getElementById("header-subtitle").textContent =
    `APC AP8841 · ${racks.length} rack${racks.length !== 1 ? "s" : ""} · ${pduCount} PDU${pduCount !== 1 ? "s" : ""}`;
  document.getElementById("poll-interval").textContent = interval;
}

function updateLastPoll(iso) {
  const el = document.getElementById("last-poll");
  if (!iso) {
    el.textContent = "Last poll: —";
    return;
  }
  const d = new Date(iso);
  el.textContent = `Last poll: ${d.toLocaleString()}`;
}

function render(data) {
  lastData = data;
  const grid = document.getElementById("rack-grid");
  if (!data.racks || !data.racks.length) {
    grid.innerHTML = '<p class="loading">No racks configured. <a href="/config" style="color:var(--blue)">Add PDUs</a>.</p>';
    return;
  }
  const history = data.history || {};
  const periods = data.periods || {};
  grid.innerHTML = data.racks
    .map((rack) => renderRackCard(rack, history[rack.name] || [], periods[rack.name] || null))
    .join("");
  renderCombinedView(data.racks);
  updateMaintenanceBanner(data);
  updateHeader(data.racks, data.poll_interval_seconds);
  updateLastPoll(data.last_poll);
  schedulePoll(data.poll_interval_seconds);
}

function schedulePoll(intervalSeconds) {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    try {
      const data = await fetchStatus();
      render(data);
    } catch (_) { /* retry next interval */ }
  }, intervalSeconds * 1000);
}

async function init() {
  try {
    const data = await fetchStatus();
    render(data);
  } catch (err) {
    document.getElementById("rack-grid").innerHTML =
      `<p class="loading">Error loading data: ${err.message}</p>`;
  }
}

document.getElementById("history-ranges").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-range]");
  if (!button || button.dataset.range === chartRange) return;
  chartRange = button.dataset.range;
  syncRangeButtons();
  if (lastData) render(lastData);
});

document.getElementById("refresh-btn").addEventListener("click", async () => {
  const btn = document.getElementById("refresh-btn");
  btn.disabled = true;
  try {
    const res = await fetch("/api/refresh", { method: "POST" });
    const data = await res.json();
    render(data);
  } finally {
    btn.disabled = false;
  }
});

init();
