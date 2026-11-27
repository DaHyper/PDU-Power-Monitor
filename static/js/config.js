const RACK_COLORS = ["#3dd68c", "#4da6ff", "#f5a623", "#c084fc", "#f472b6"];

let config = null;
let recipients = [];
let pduRows = [];

async function loadConfig() {
  const res = await fetch("/api/config");
  if (!res.ok) throw new Error("Failed to load config");
  config = await res.json();
  recipients = [...(config.smtp.recipients || [])];
  buildPduRows();
  render();
}

function buildPduRows() {
  pduRows = [];
  (config.racks || []).forEach((rack, rackIdx) => {
    (rack.pdus || []).forEach((pdu, pduIdx) => {
      pduRows.push({
        rackIdx,
        pduIdx,
        rackName: rack.name,
        rackDescription: rack.description ?? rack.location ?? "",
        warningKw: rack.warning_kw,
        criticalKw: rack.critical_kw,
        ...pdu,
        testStatus: "pending",
        testError: null,
      });
    });
  });
}

function renderPduTable() {
  const tbody = document.getElementById("pdu-tbody");
  tbody.innerHTML = pduRows
    .map((row, i) => {
      const color = RACK_COLORS[row.rackIdx % RACK_COLORS.length];
      const statusCls = row.testStatus === "ok" ? "ok" : row.testStatus === "fail" ? "fail" : "pending";
      const statusLabel =
        row.testStatus === "ok" ? "✓ OK" : row.testStatus === "fail" ? "✗ Timeout" : "—";
      return `
        <tr data-row="${i}">
          <td><span class="rack-dot" style="background:${color}"></span></td>
          <td><input type="text" class="pdu-name" value="${esc(row.name)}"></td>
          <td>
            <select class="pdu-rack">
              ${(config.racks || []).map((r, ri) =>
                `<option value="${ri}" ${ri === row.rackIdx ? "selected" : ""}>${esc(r.name)}</option>`
              ).join("")}
            </select>
          </td>
          <td><input type="text" class="pdu-host" value="${esc(row.host)}"></td>
          <td><input type="text" class="pdu-community" value="${esc(row.community)}"></td>
          <td><span class="conn-status ${statusCls}">${statusLabel}</span></td>
          <td><button class="btn btn-danger btn-sm remove-pdu" type="button">✕</button></td>
        </tr>`;
    })
    .join("");

  tbody.querySelectorAll(".remove-pdu").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.closest("tr").dataset.row, 10);
      pduRows.splice(idx, 1);
      syncRowsToConfig();
      buildPduRows();
      renderPduTable();
      renderThresholds();
    });
  });
}

function renderThresholds() {
  const grid = document.getElementById("threshold-grid");
  grid.innerHTML = (config.racks || [])
    .map(
      (rack, i) => `
      <div class="threshold-rack" data-rack="${i}">
        <div class="form-row">
          <label>
            Rack name
            <input type="text" class="rack-name" value="${esc(rack.name)}" placeholder="Rack A">
          </label>
          <label>
            Description
            <input type="text" class="rack-description" value="${esc(rack.description ?? rack.location ?? "")}" placeholder="Row 1 · Slots 1-2">
            <span class="hint">Shown below the rack name on the dashboard</span>
          </label>
        </div>
        <div class="form-row">
          <label>
            Warning threshold (kW)
            <input type="number" class="rack-warning" step="0.01" value="${rack.warning_kw}">
            <span class="hint">Sends first alert, highlights rack amber</span>
          </label>
          <label>
            Critical threshold (kW)
            <input type="number" class="rack-critical" step="0.01" value="${rack.critical_kw}">
            <span class="hint">Sends urgent alert, highlights rack red</span>
          </label>
        </div>
      </div>`
    )
    .join("");
}

function renderRecipients() {
  const wrap = document.getElementById("recipients-wrap");
  wrap.innerHTML = recipients
    .map(
      (email, i) => `
      <span class="recipient-chip">
        ${esc(email)}
        <button type="button" data-idx="${i}" class="remove-recipient">×</button>
      </span>`
    )
    .join("");

  wrap.querySelectorAll(".remove-recipient").forEach((btn) => {
    btn.addEventListener("click", () => {
      recipients.splice(parseInt(btn.dataset.idx, 10), 1);
      renderRecipients();
    });
  });
}

function renderWebhooks() {
  if (!config.webhooks) config.webhooks = [];
  const list = document.getElementById("webhook-list");
  if (!config.webhooks.length) {
    list.innerHTML = '<p class="hint">No webhooks configured. Add one for Slack, Discord, or a custom endpoint.</p>';
    return;
  }
  list.innerHTML = config.webhooks
    .map(
      (wh, i) => `
      <div class="webhook-item" data-webhook="${i}">
        <div class="webhook-item-header">
          <label>
            <input type="checkbox" class="webhook-enabled" ${wh.enabled !== false ? "checked" : ""}>
            Enabled
          </label>
          <button class="btn btn-danger btn-sm remove-webhook" type="button">Remove</button>
        </div>
        <div class="form-stack">
          <label>
            Name
            <input type="text" class="webhook-name" value="${esc(wh.name || "")}" placeholder="Ops Slack">
          </label>
          <label>
            Webhook URL
            <input type="url" class="webhook-url" value="${esc(wh.url || "")}" placeholder="https://hooks.slack.com/services/...">
          </label>
          <label>
            Format
            <select class="webhook-format">
              <option value="generic" ${wh.format === "generic" ? "selected" : ""}>Generic JSON</option>
              <option value="slack" ${wh.format === "slack" ? "selected" : ""}>Slack</option>
              <option value="discord" ${wh.format === "discord" ? "selected" : ""}>Discord</option>
            </select>
            <span class="hint">Slack/Discord use incoming webhook URLs from those services</span>
          </label>
        </div>
      </div>`
    )
    .join("");

  list.querySelectorAll(".remove-webhook").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.closest(".webhook-item").dataset.webhook, 10);
      config.webhooks.splice(idx, 1);
      renderWebhooks();
    });
  });
}

function syncWebhooksFromForm() {
  if (!config.webhooks) config.webhooks = [];
  config.webhooks = [];
  document.querySelectorAll(".webhook-item").forEach((el) => {
    config.webhooks.push({
      name: el.querySelector(".webhook-name").value.trim(),
      url: el.querySelector(".webhook-url").value.trim(),
      format: el.querySelector(".webhook-format").value,
      enabled: el.querySelector(".webhook-enabled").checked,
    });
  });
}

function toggleSnmpV3Panel() {
  const version = document.getElementById("snmp-version").value;
  document.getElementById("snmp-v3-panel").hidden = version !== "3";
}

function isoToLocalInput(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function localInputToIso(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  return d.toISOString();
}

function renderMaintenance() {
  const m = config.maintenance || {};
  document.getElementById("maintenance-enabled").checked = !!m.enabled;
  document.getElementById("maintenance-silence").checked = m.silence_alerts !== false;
  document.getElementById("maintenance-message").value = m.message || "";
  document.getElementById("maintenance-until").value = isoToLocalInput(m.until);
}

function syncMaintenanceFromForm() {
  if (!config.maintenance) config.maintenance = {};
  config.maintenance.enabled = document.getElementById("maintenance-enabled").checked;
  config.maintenance.silence_alerts = document.getElementById("maintenance-silence").checked;
  config.maintenance.message = document.getElementById("maintenance-message").value;
  const until = localInputToIso(document.getElementById("maintenance-until").value);
  config.maintenance.until = until || null;
}

function renderSnmp() {
  const snmp = config.snmp || {};
  const v3 = snmp.v3 || {};
  document.getElementById("snmp-version").value = snmp.version || "2c";
  document.getElementById("energy-oid").value = snmp.energy_oid || "";
  document.getElementById("v3-username").value = v3.username || "";
  document.getElementById("v3-security-level").value = v3.security_level || "authPriv";
  document.getElementById("v3-auth-password").value = "";
  document.getElementById("v3-auth-protocol").value = v3.auth_protocol || "SHA";
  document.getElementById("v3-priv-password").value = "";
  document.getElementById("v3-priv-protocol").value = v3.priv_protocol || "AES";
  toggleSnmpV3Panel();
}

function syncSnmpFromForm() {
  config.snmp.version = document.getElementById("snmp-version").value;
  config.snmp.energy_oid = document.getElementById("energy-oid").value;
  if (!config.snmp.v3) config.snmp.v3 = {};
  config.snmp.v3.username = document.getElementById("v3-username").value;
  config.snmp.v3.security_level = document.getElementById("v3-security-level").value;
  config.snmp.v3.auth_protocol = document.getElementById("v3-auth-protocol").value;
  config.snmp.v3.priv_protocol = document.getElementById("v3-priv-protocol").value;
  const authPw = document.getElementById("v3-auth-password").value;
  const privPw = document.getElementById("v3-priv-password").value;
  if (authPw) config.snmp.v3.auth_password = authPw;
  if (privPw) config.snmp.v3.priv_password = privPw;
}

function syncAlertHoldField() {
  const enabled = document.getElementById("alert-hold-enabled").checked;
  document.getElementById("alert-hold-minutes").disabled = !enabled;
}

function render() {
  document.getElementById("poll-interval").value = config.poll_interval_seconds;
  document.getElementById("alert-cooldown").value = config.alert_cooldown_minutes;
  document.getElementById("alert-hold-enabled").checked = !!config.alert_hold_enabled;
  document.getElementById("alert-hold-minutes").value = config.alert_hold_minutes ?? 5;
  syncAlertHoldField();
  document.getElementById("power-oid").value = config.snmp.power_oid;
  document.getElementById("power-divisor").value = config.snmp.power_divisor;

  renderSnmp();
  renderMaintenance();

  document.getElementById("smtp-host").value = config.smtp.host || "";
  document.getElementById("smtp-port").value = config.smtp.port || 587;
  document.getElementById("smtp-security").value = config.smtp.security || "tls";
  document.getElementById("smtp-username").value = config.smtp.username || "";
  document.getElementById("smtp-password").value = "";
  document.getElementById("smtp-from").value = config.smtp.from_address || "";

  renderPduTable();
  renderThresholds();
  renderWebhooks();
  renderRecipients();
}

function syncRowsToConfig() {
  const racks = (config.racks || []).map((r) => ({
    name: r.name,
    description: r.description ?? r.location ?? "",
    warning_kw: r.warning_kw,
    critical_kw: r.critical_kw,
    pdus: [],
  }));

  pduRows.forEach((row) => {
    if (!racks[row.rackIdx]) return;
    racks[row.rackIdx].pdus.push({
      name: row.name,
      host: row.host,
      community: row.community,
    });
  });

  config.racks = racks;
}

function readFormIntoConfig() {
  syncRowsFromTable();
  syncThresholdsFromForm();
  syncWebhooksFromForm();
  syncMaintenanceFromForm();
  syncSnmpFromForm();

  config.poll_interval_seconds = parseInt(document.getElementById("poll-interval").value, 10);
  config.alert_cooldown_minutes = parseInt(document.getElementById("alert-cooldown").value, 10);
  config.alert_hold_enabled = document.getElementById("alert-hold-enabled").checked;
  const holdMinutes = parseInt(document.getElementById("alert-hold-minutes").value, 10);
  config.alert_hold_minutes = Number.isFinite(holdMinutes) && holdMinutes >= 1 ? holdMinutes : 5;
  config.snmp.power_oid = document.getElementById("power-oid").value;
  config.snmp.power_divisor = parseFloat(document.getElementById("power-divisor").value);

  config.smtp.host = document.getElementById("smtp-host").value;
  config.smtp.port = parseInt(document.getElementById("smtp-port").value, 10);
  config.smtp.security = document.getElementById("smtp-security").value;
  config.smtp.username = document.getElementById("smtp-username").value;
  const pw = document.getElementById("smtp-password").value;
  if (pw) config.smtp.password = pw;
  config.smtp.from_address = document.getElementById("smtp-from").value;
  config.smtp.recipients = [...recipients];
}

function syncRowsFromTable() {
  const tbody = document.getElementById("pdu-tbody");
  tbody.querySelectorAll("tr").forEach((tr) => {
    const idx = parseInt(tr.dataset.row, 10);
    const row = pduRows[idx];
    if (!row) return;
    row.name = tr.querySelector(".pdu-name").value;
    row.rackIdx = parseInt(tr.querySelector(".pdu-rack").value, 10);
    row.host = tr.querySelector(".pdu-host").value;
    row.community = tr.querySelector(".pdu-community").value;
  });
  syncRowsToConfig();
}

function syncThresholdsFromForm() {
  document.querySelectorAll(".threshold-rack").forEach((el) => {
    const idx = parseInt(el.dataset.rack, 10);
    config.racks[idx].name = el.querySelector(".rack-name").value.trim() || `Rack ${idx + 1}`;
    config.racks[idx].description = el.querySelector(".rack-description").value;
    config.racks[idx].warning_kw = parseFloat(el.querySelector(".rack-warning").value);
    config.racks[idx].critical_kw = parseFloat(el.querySelector(".rack-critical").value);
  });
}

function showStatus(msg, ok) {
  const el = document.getElementById("save-status");
  el.textContent = msg;
  el.className = `save-status ${ok ? "success" : "error"}`;
  el.hidden = false;
  setTimeout(() => { el.hidden = true; }, 4000);
}

function esc(str) {
  const d = document.createElement("div");
  d.textContent = str ?? "";
  return d.innerHTML;
}

function escAttr(str) {
  return esc(str).replace(/"/g, "&quot;");
}

document.getElementById("save-btn").addEventListener("click", async () => {
  readFormIntoConfig();
  const res = await fetch("/api/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
  const data = await res.json();
  if (res.ok) {
    config = data.config;
    buildPduRows();
    render();
    showStatus("Configuration saved.", true);
  } else {
    showStatus(data.detail || "Save failed.", false);
  }
});

document.getElementById("test-all-btn").addEventListener("click", async () => {
  syncRowsFromTable();
  readFormIntoConfig();
  const btn = document.getElementById("test-all-btn");
  btn.disabled = true;
  pduRows.forEach((r) => { r.testStatus = "pending"; });
  renderPduTable();

  const res = await fetch("/api/test/pdu/all", { method: "POST" });
  const data = await res.json();

  data.results.forEach((result) => {
    const row = pduRows.find((r) => r.host === result.host && r.name === result.name);
    if (row) {
      row.testStatus = result.ok ? "ok" : "fail";
      row.testError = result.error;
    }
  });
  renderPduTable();
  btn.disabled = false;
});

document.getElementById("add-rack-btn").addEventListener("click", () => {
  syncRowsFromTable();
  syncThresholdsFromForm();
  const letter = String.fromCharCode(65 + config.racks.length);
  config.racks.push({
    name: `Rack ${letter}`,
    description: "",
    warning_kw: 2.5,
    critical_kw: 3.0,
    pdus: [],
  });
  buildPduRows();
  renderPduTable();
  renderThresholds();
});

document.getElementById("add-pdu-btn").addEventListener("click", () => {
  syncRowsFromTable();
  syncThresholdsFromForm();
  if (!config.racks.length) {
    config.racks.push({
      name: "Rack A",
      description: "",
      warning_kw: 2.5,
      critical_kw: 3.0,
      pdus: [],
    });
  }
  const rackIdx = 0;
  pduRows.push({
    rackIdx,
    pduIdx: config.racks[rackIdx].pdus.length,
    rackName: config.racks[rackIdx].name,
    name: `PDU ${pduRows.length + 1}`,
    host: "10.0.0.1",
    community: "public",
    testStatus: "pending",
  });
  syncRowsToConfig();
  buildPduRows();
  renderPduTable();
  renderThresholds();
});

document.getElementById("add-recipient-btn").addEventListener("click", () => {
  const input = document.getElementById("recipient-input");
  const email = input.value.trim();
  if (email && !recipients.includes(email)) {
    recipients.push(email);
    renderRecipients();
  }
  input.value = "";
});

document.getElementById("add-webhook-btn").addEventListener("click", () => {
  syncWebhooksFromForm();
  if (!config.webhooks) config.webhooks = [];
  config.webhooks.push({
    name: "",
    url: "",
    format: "slack",
    enabled: true,
  });
  renderWebhooks();
});

document.getElementById("test-webhooks-btn").addEventListener("click", async () => {
  readFormIntoConfig();
  await fetch("/api/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
  const res = await fetch("/api/test/webhooks", { method: "POST" });
  const data = await res.json();
  showStatus(res.ok ? "Test webhook sent." : (data.detail || "Webhook test failed."), res.ok);
});

document.getElementById("snmp-version").addEventListener("change", toggleSnmpV3Panel);
document.getElementById("alert-hold-enabled").addEventListener("change", syncAlertHoldField);

document.getElementById("export-config-btn").addEventListener("click", () => {
  window.location.href = "/api/config/export";
});

document.getElementById("import-config-input").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  const res = await fetch("/api/config/import", { method: "POST", body: form });
  const data = await res.json();
  if (res.ok) {
    config = data.config;
    buildPduRows();
    render();
    loadApiKeys().catch((err) => showStatus(err.message, false));
    showStatus("Configuration imported.", true);
  } else {
    showStatus(data.detail || "Import failed.", false);
  }
  e.target.value = "";
});

document.getElementById("test-smtp-btn").addEventListener("click", async () => {
  readFormIntoConfig();
  await fetch("/api/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
  const res = await fetch("/api/test/smtp", { method: "POST" });
  const data = await res.json();
  showStatus(res.ok ? "Test email sent." : (data.detail || "SMTP test failed."), res.ok);
});

let apiKeys = [];
let editingKeyId = null;

function formatWhen(iso) {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function refreshExpiryMin() {
  const input = document.getElementById("api-key-expires");
  input.min = isoToLocalInput(new Date().toISOString());
}

function setExpiryDays(days) {
  const input = document.getElementById("api-key-expires");
  const when = new Date();
  when.setSeconds(0, 0);
  when.setDate(when.getDate() + days);
  const formatted = isoToLocalInput(when.toISOString());
  input.value = formatted;
  if (input.value !== formatted) {
    input.valueAsNumber = Date.UTC(
      when.getFullYear(),
      when.getMonth(),
      when.getDate(),
      when.getHours(),
      when.getMinutes()
    );
  }
  document.querySelectorAll("[data-expiry-days]").forEach((btn) => {
    const selected = Number(btn.dataset.expiryDays) === days;
    btn.classList.toggle("active", selected);
    btn.setAttribute("aria-pressed", selected ? "true" : "false");
  });
}

function showApiKeyMessage(msg, ok) {
  const el = document.getElementById("api-key-message");
  if (!msg) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = msg;
  el.className = `api-key-message ${ok ? "success" : "error"}`;
}

async function loadApiKeys() {
  const res = await fetch("/api/keys");
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "Failed to load API keys");
  apiKeys = data.keys || [];
  renderApiKeyList();
}

function renderApiKeyList() {
  const list = document.getElementById("api-key-list");
  if (!apiKeys.length) {
    list.innerHTML = '<p class="hint">No API keys yet.</p>';
    return;
  }
  list.innerHTML = apiKeys
    .map((key) => {
      const status = key.expired
        ? '<span class="key-status expired">Expired</span>'
        : '<span class="key-status active">Active</span>';
      const note = key.description ? `<p class="hint">${esc(key.description)}</p>` : "";
      if (editingKeyId === key.id) {
        return `
          <form class="api-key-item api-key-edit" data-id="${escAttr(key.id)}" autocomplete="off">
            <div class="form-stack">
              <label>
                Key name
                <input type="text" class="api-key-edit-name" maxlength="80" required value="${escAttr(key.name)}">
              </label>
              <label>
                Expires
                <input type="datetime-local" class="api-key-edit-expires" required value="${escAttr(isoToLocalInput(key.expires_at))}">
              </label>
              <label>
                Note
                <input type="text" class="api-key-edit-description" maxlength="200" value="${escAttr(key.description || "")}">
              </label>
              <p class="api-key-prefix">${esc(key.prefix)}…</p>
              <div class="api-key-actions">
                <button class="btn btn-primary btn-sm" type="submit">Save key</button>
                <button class="btn btn-secondary btn-sm api-key-cancel" type="button">Cancel</button>
              </div>
            </div>
          </form>`;
      }
      return `
        <div class="api-key-item" data-id="${escAttr(key.id)}">
          <div class="api-key-item-header">
            <h3>${esc(key.name)}</h3>
            ${status}
          </div>
          <p class="api-key-prefix">${esc(key.prefix)}…</p>
          ${note}
          <p class="hint">Created ${esc(formatWhen(key.created_at))} · Expires ${esc(formatWhen(key.expires_at))} · Last used ${esc(key.last_used_at ? formatWhen(key.last_used_at) : "never")}</p>
          <div class="api-key-actions">
            <button class="btn btn-secondary btn-sm api-key-edit-btn" type="button">Edit</button>
            <button class="btn btn-danger btn-sm api-key-revoke" type="button">Revoke</button>
          </div>
        </div>`;
    })
    .join("");

  list.querySelectorAll(".api-key-edit-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      editingKeyId = btn.closest(".api-key-item").dataset.id;
      renderApiKeyList();
    });
  });
  list.querySelectorAll(".api-key-cancel").forEach((btn) => {
    btn.addEventListener("click", () => {
      editingKeyId = null;
      renderApiKeyList();
    });
  });
  list.querySelectorAll(".api-key-edit").forEach((form) => {
    form.addEventListener("submit", (event) => saveApiKeyEdit(event, form));
  });
  list.querySelectorAll(".api-key-revoke").forEach((btn) => {
    btn.addEventListener("click", () => revokeApiKey(btn.closest(".api-key-item").dataset.id));
  });
}

function showApiKeyReveal(secret) {
  const box = document.getElementById("api-key-reveal");
  box.hidden = false;
  box.innerHTML = `
    <strong>Copy this key now. It will not be shown again.</strong>
    <div class="api-key-secret-row">
      <input id="api-key-secret-value" type="text" readonly spellcheck="false" autocomplete="off">
      <button class="btn btn-secondary" id="api-key-copy" type="button">Copy</button>
    </div>
    <p class="hint">Example: <code>curl -H "X-API-Key: …" ${esc(window.location.origin)}/v1/power</code></p>
    <button class="btn btn-primary btn-sm" id="api-key-dismiss" type="button">I've copied it</button>`;
  const input = document.getElementById("api-key-secret-value");
  input.value = secret;
  document.getElementById("api-key-copy").addEventListener("click", async () => {
    const value = input.value;
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      input.focus();
      input.select();
    }
    document.getElementById("api-key-copy").textContent = "Copied";
  });
  document.getElementById("api-key-dismiss").addEventListener("click", () => {
    input.value = "";
    box.innerHTML = "";
    box.hidden = true;
  });
  box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  input.focus();
  input.select();
}

async function errorDetail(res) {
  const data = await res.json().catch(() => ({}));
  if (typeof data.detail === "string") return data.detail;
  return "Request failed.";
}

document.getElementById("api-key-presets").addEventListener("click", (event) => {
  const btn = event.target.closest("[data-expiry-days]");
  if (!btn) return;
  event.preventDefault();
  event.stopPropagation();
  const days = parseInt(btn.dataset.expiryDays, 10);
  if (!Number.isFinite(days)) return;
  setExpiryDays(days);
  showApiKeyMessage("", true);
});

document.getElementById("api-key-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  refreshExpiryMin();
  const name = document.getElementById("api-key-name").value.trim();
  const expiresValue = document.getElementById("api-key-expires").value;
  if (!name) {
    showApiKeyMessage("Enter a key name.", false);
    document.getElementById("api-key-name").focus();
    return;
  }
  if (!expiresValue) {
    showApiKeyMessage("Pick an expiration. Use 30 days, 90 days, 180 days, or 1 year.", false);
    return;
  }
  const button = document.getElementById("api-key-create");
  button.disabled = true;
  showApiKeyMessage("", true);
  const body = {
    name,
    expires_at: localInputToIso(expiresValue),
    description: document.getElementById("api-key-description").value,
  };
  try {
    const res = await fetch("/api/keys", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = typeof data.detail === "string" ? data.detail : "Could not create API key.";
      showApiKeyMessage(detail, false);
      return;
    }
    if (!data.key) {
      showApiKeyMessage("The key was saved without returning a secret. Revoke it and create another.", false);
      await loadApiKeys();
      return;
    }
    document.getElementById("api-key-form").reset();
    document.querySelectorAll("[data-expiry-days]").forEach((btn) => {
      btn.classList.remove("active");
      btn.setAttribute("aria-pressed", "false");
    });
    showApiKeyReveal(data.key);
    await loadApiKeys();
  } catch (err) {
    showApiKeyMessage(err.message, false);
  } finally {
    button.disabled = false;
  }
});

async function saveApiKeyEdit(event, form) {
  event.preventDefault();
  const id = form.dataset.id;
  const res = await fetch(`/api/keys/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: form.querySelector(".api-key-edit-name").value,
      expires_at: localInputToIso(form.querySelector(".api-key-edit-expires").value),
      description: form.querySelector(".api-key-edit-description").value,
    }),
  });
  if (!res.ok) {
    showStatus(await errorDetail(res), false);
    return;
  }
  editingKeyId = null;
  await loadApiKeys();
  showStatus("API key updated. The secret was not changed.", true);
}

async function revokeApiKey(id) {
  const key = apiKeys.find((item) => item.id === id);
  const name = key ? key.name : "this key";
  if (!window.confirm(`Revoke “${name}”? Programs using it will stop working.`)) return;
  const res = await fetch(`/api/keys/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!res.ok) {
    showStatus(await errorDetail(res), false);
    return;
  }
  if (editingKeyId === id) editingKeyId = null;
  await loadApiKeys();
  showStatus("API key revoked.", true);
}

refreshExpiryMin();
loadConfig().catch((err) => showStatus(err.message, false));
loadApiKeys().catch((err) => showStatus(err.message, false));
