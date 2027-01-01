"use strict";
const $ = (id) => document.getElementById(id);
const integrated = location.pathname.endsWith("/api/v1/tasia/");
$("portalLink").hidden = !integrated;
$("displayHeading").hidden = !integrated;
$("sort").querySelector('[value="display_name"]').hidden = !integrated;
const token = integrated ? "same-origin" : location.hash.slice(1);
let settings, groups = [], providers = [], pendingSave;
let rows = [],
  before = null,
  historyRows = [],
  selected = new Set();
const key = (r) => r.provider + "." + r.id;
const info = (text) => ($("info").textContent = text);
const checkpoint = () => historyRows.push(structuredClone(rows));
const filtered = () =>
  rows.filter(
    (r) =>
      `${key(r)} ${r.display_name || ""}`.toLowerCase().includes($("query").value.toLowerCase()) &&
      (!$("aliasFilter").value || r.provider === $("aliasFilter").value) &&
      (!$("groupFilter").selectedIndex || r.group === $("groupFilter").value) &&
      (!$("priceFilter").selectedIndex ||
        (+r.input + +r.output === 0) === ($("priceFilter").value === "Free")) &&
      (!$("state").selectedIndex ||
        r.enabled === ($("state").selectedIndex === 1)),
  );
async function api(path, body = {}) {
  const res = await fetch("./" + path, {
    method: "POST",
    headers: { "X-Manager": token || "same-origin", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok)
    throw Error(
      res.status === 403
        ? "Administrator access required. Check your session or local manager URL."
        : await res.json().then((e) => e.error || e.detail || "Request failed"),
    );
  return res.json();
}
function rate(x) {
  if (!["string", "number"].includes(typeof x) || String(x).trim() === "" || !Number.isFinite(+x) || +x < 0 || +x > 100000)
    throw Error("Enter rates from 0 to 100000");
  return String(Math.round(+x * 1000) / 1000);
}
function normalize(list) {
  const seen = new Set();
  return list.map((r) => {
    if (
      !/^[A-Z][A-Z0-9_]{0,31}$/.test(r.provider) ||
      !/^[a-zA-Z0-9_][a-zA-Z0-9_.:/-]{0,180}$/.test(r.id) ||
      seen.has(key(r)) ||
      typeof r.enabled !== "boolean" ||
      (r.display_name != null && (typeof r.display_name !== "string" || r.display_name.length > 100)) ||
      (r.group != null && (typeof r.group !== "string" || r.group.length > 80))
    )
      throw Error("Invalid or duplicate model");
    seen.add(key(r));
    return {
      id: r.id,
      ...(integrated ? {display_name: (r.display_name || "").trim()} : {}),
      provider: r.provider,
      enabled: r.enabled,
      input: rate(r.input),
      output: rate(r.output),
      group: r.group || "",
    };
  });
}
function options(el, items, value = el.value) {
  el.replaceChildren(...items.map(([id, name]) => new Option(name, id)));
  if (items.some(([id]) => id === value)) el.value = value;
}
function groupItems(ids, empty = "All groups") {
  const map = new Map(groups.map(({id, name}) => [id, name]));
  for (const id of ids) if (id && !map.has(id)) map.set(id, id);
  return [["", empty], ...map];
}
function groupField(value, empty) {
  const el = document.createElement(integrated ? "select" : "input");
  if (integrated) options(el, groupItems([value], empty), value);
  else {
    el.maxLength = 80;
    el.value = value;
  }
  return el;
}
function render() {
  const aliases = [...new Set([...providers, ...rows.map(r => r.provider)])];
  options($("aliasFilter"), [["", "All providers"], ...aliases.map(id => [id, id])]);
  const filter = $("groupFilter");
  options(filter, [["*", "Any access"], ...groupItems(rows.map(r => r.group), "Unrestricted")],
    filter.selectedIndex === -1 ? "*" : filter.value);
  const body = $("rows");
  body.replaceChildren();
  const visible = filtered();
  const sort = $("sort").value;
  const sign = $("direction").ariaPressed === "true" ? -1 : 1;
  if (sort) visible.sort((a,b) => sign * (
    ["input","output","enabled"].includes(sort) ? Number(a[sort])-Number(b[sort])
      : a[sort].localeCompare(b[sort], undefined, {numeric:true})
  ));
  $("providerOn").disabled = $("providerOff").disabled = !$("aliasFilter").value;
  const checked = visible.filter(r => selected.has(key(r))).length;
  $("toggleFiltered").disabled = !visible.length;
  $("toggleFiltered").checked = !!checked && checked === visible.length;
  $("toggleFiltered").indeterminate = !!checked && checked < visible.length;
  $("count").textContent =
    selected.size + " selected (" + (selected.size - checked) +
    " hidden) · " + visible.length + " shown of " + rows.length;
  $("undo").disabled = !historyRows.length;
  for (const r of visible) {
    const tr = body.insertRow(),
      id = key(r);
    for (const field of [
      "select",
      "id",
      ...(integrated ? ["display_name"] : []),
      "provider",
      "enabled",
      "input",
      "output",
      "group",
    ]) {
      const cell = tr.insertCell();
      if (["id", "provider"].includes(field)) {
        cell.textContent = r[field];
        continue;
      }
      const el = field === "group" ? groupField(r.group) : document.createElement("input");
      el.setAttribute("aria-label", field + " " + id);
      if (field === "display_name") {
        el.className = "displayName";
        el.maxLength = 100;
        el.setAttribute("aria-label", "Display name " + id);
        el.placeholder = `Tasia · ${r.id} [${r.provider}]`;
        el.title = "Clear to restore the default name. Model ID and billing stay unchanged.";
      }
      if (["select", "enabled"].includes(field)) {
        el.type = "checkbox";
        el.checked = field === "select" ? selected.has(id) : r.enabled;
      } else el.value = r[field];
      el.onchange = () => {
        if (field === "select") {
          el.checked ? selected.add(id) : selected.delete(id);
          render();
          return;
        }
        try {
          const value =
            field === "enabled"
              ? el.checked
              : field === "group" || field === "display_name"
                ? el.value.trim()
                : rate(el.value);
          checkpoint();
          r[field] = value;
          if (field === "enabled" || field === "group" || $("priceFilter").selectedIndex) render();
          else el.value = value;
        } catch (e) {
          info(e.message);
          el.value = r[field];
        }
      };
      cell.append(el);
    }
  }
}
function bind(id, fn) {
  $(id).onclick = async () => {
    try {
      info("");
      await fn();
      render();
    } catch (e) {
      info(e.message);
    }
  };
}
async function load() {
  const data = await api("load");
  rows = normalize(JSON.parse(data.raw));
  before = data.raw;
  historyRows = [];
  selected.clear();
  if (integrated) await loadSettings();
  render();
  info("Loaded " + rows.length + " models");
}
$("query").oninput = render;
for (const id of ["state", "priceFilter", "aliasFilter", "groupFilter", "sort"]) $(id).onchange = render;
bind("direction", () => {
  const button = $("direction"), descending = button.ariaPressed !== "true";
  button.ariaPressed = String(descending);
  button.textContent = descending ? "Descending" : "Ascending";
});
for (const [id, enabled] of [["providerOn", true],["providerOff", false]]) {
  bind(id, () => {
    const alias = $("aliasFilter").value;
    const batch = rows.filter(r => r.provider === alias);
    if (!batch.length) throw Error("No models for this provider");
    const free = batch.filter(r => +r.input === 0 && +r.output === 0).length;
    if (!confirm(`${enabled ? "Enable" : "Disable"} all ${batch.length} managed ${alias} models, including hidden rows?` +
        (enabled && free ? ` ${free} will be free.` : ""))) return;
    checkpoint();
    batch.forEach(r => r.enabled = enabled);
    info("Provider draft changed. Preview before saving.");
  });
}
bind("selectAll", () => rows.forEach(r => selected.add(key(r))));
bind("toggleFiltered", () => filtered().forEach(r =>
  $("toggleFiltered").checked ? selected.add(key(r)) : selected.delete(key(r))));
bind("invert", () => filtered().forEach(r => selected.has(key(r)) ? selected.delete(key(r)) : selected.add(key(r))));
bind("select", () => filtered().forEach((r) => selected.add(key(r))));
bind("clear", () => selected.clear());
bind("undo", () => {
  if (historyRows.length) {
    rows = historyRows.pop();
    selected.clear();
  }
});
bind("reload", () => {
  if (confirm("Discard drafts and reload?")) return load();
});
$("action").onchange = () => {
  const action = $("action").value;
  $("a").hidden = !["Set prices", "Set input", "Change %", "Multiply prices"].includes(action) &&
    (integrated || action !== "Set group");
  $("a").placeholder = ({"Change %":"Signed %", "Multiply prices":"Multiplier", "Set group":"Group ID"})[action] || "Input rate";
  $("b").hidden = !["Set prices", "Set output"].includes(action);
  $("bulkGroup").hidden = !integrated || action !== "Set group";
  $("a").value = $("b").value = "";
};
$("action").onchange();
bind("apply", () => {
  if (!selected.size) throw Error("Select at least one model");
  const hidden = selected.size - filtered().filter(r => selected.has(key(r))).length;
  if (hidden && !confirm(`Include ${hidden} selected models hidden by filters?`)) return;
  const a = $("a").value.trim(),
    b = $("b").value.trim(),
    action = $("action").value;
  const draft = structuredClone(rows);
  for (const r of draft.filter((r) => selected.has(key(r)))) {
    switch (action) {
      case "Enable":
      case "Disable":
        r.enabled = action === "Enable";
        break;
      case "Free":
        r.input = r.output = "0";
        break;
      case "Set prices":
        r.input = rate(a);
        r.output = rate(b);
        break;
      case "Set input":
        r.input = rate(a);
        break;
      case "Set output":
        r.output = rate(b);
        break;
      case "Multiply prices":
        if (!a || !Number.isFinite(+a) || +a < 0) throw Error("Enter a nonnegative multiplier");
        for (const k of ["input", "output"]) r[k] = rate(r[k] * +a);
        break;
      case "Change %":
        if (!a || Number(a) < -100)
          throw Error("Enter a percentage of at least -100");
        for (const k of ["input", "output"])
          r[k] = rate(r[k] * (1 + Number(a) / 100));
        break;
      case "Set group":
        r.group = integrated ? $("bulkGroup").value : a;
        if (!r.group || r.group.length > 80) throw Error("Choose a group or use Clear group");
        break;
      case "Clear group":
        r.group = "";
        break;
    }
  }
  checkpoint();
  rows =
    action === "Remove" ? draft.filter((r) => !selected.has(key(r))) : draft;
  info(action + " · " + selected.size + " models changed in draft");
  selected.clear();
});
const provider = () => $("provider").value.trim().toUpperCase();
bind("add", () => {
  const draft = normalize([
    ...rows,
    {
      provider: provider(),
      id: $("mid").value.trim(),
      enabled: false,
      input: 0,
      output: 0,
    },
  ]);
  checkpoint();
  rows = draft;
  $("mid").value = "";
});
async function discover(aliases) {
  const rules = readRules(), list = [];
  const controls = document.querySelector("main");
  controls.inert = true;
  try {
    for (const provider of aliases) {
      info("Discovering " + provider + "…");
      list.push(...await api("discover", {provider, rules}));
    }
  } finally { controls.inert = false; }
  const existing = new Set(rows.map(key));
  const draft = normalize([
    ...rows,
    ...list.filter((r) => !existing.has(key(r))),
  ]);
  info(draft.length - rows.length + " new models added to draft");
  checkpoint();
  rows = draft;
}
bind("discover", () => discover([provider()]));
bind("discoverAll", () => discover(providers));
bind("export", () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob(
      [JSON.stringify({ rows, rules: readRules() }, null, 2)],
      { type: "application/json" },
    ),
  );
  a.download = "tasia-models.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
$("file").onchange = async (e) => {
  try {
    const data = JSON.parse(await e.target.files[0].text()),
      draft = normalize(data.rows);
    showRules(data.rules || []);
    checkpoint();
    rows = draft;
    selected.clear();
    render();
  } catch (err) {
    info(err.message);
  } finally {
    e.target.value = "";
  }
};
bind("preview", () => {
  if (before === null) throw Error("Load settings before saving");
  const previous = new Map(
    normalize(JSON.parse(before)).map((r) => [key(r), r]),
  );
  const lines = [];
  const desc = (r) =>
    [
      r.enabled ? "ON" : "OFF",
      r.input + "/" + r.output,
      r.group || "all groups",
      ...(integrated ? [r.display_name ? `Name: ${r.display_name}` : "Default name"] : []),
    ].join(" · ");
  for (const r of rows) {
    const old = previous.get(key(r));
    if (!old || desc(r) !== desc(old))
      lines.push(key(r) + "   " + (old ? desc(old) : "New") + " → " + desc(r));
    previous.delete(key(r));
  }
  for (const k of previous.keys()) lines.push(k + " → Remove");
  if (!lines.length) throw Error("No changes");
  review(lines, "Save to Open WebUI", async () => {
    const result = await api("save", { before, rows });
    before = result.raw;
    if (integrated) $("restore").hidden = false;
    info("Saved. Refresh Open WebUI to reload the model list.");
  });
});
function review(lines, label, save) {
  pendingSave = save;
  $("diff").textContent = lines.join("\n");
  $("save").textContent = label;
  $("dialog").showModal();
}
bind("cancel", () => $("dialog").close());
bind("save", async () => {
  $("dialog").close();
  document.querySelector("main").inert = true;
  try { await pendingSave(); }
  finally { document.querySelector("main").inert = false; }
});

function node(tag, text = "") {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}
function ruleRow(rule) {
  const tr = node("tr");
  for (const field of ["pattern", "enabled", "input", "output", "group"]) {
    const el = field === "group" ? groupField(rule.group || "") : node("input");
    el.setAttribute("aria-label", "Rule " + field);
    el.name = field;
    if (field === "enabled") {
      el.type = "checkbox";
      el.checked = rule.enabled === true;
    } else if (field !== "group") el.value = rule[field] ?? (field === "pattern" ? "" : "0");
    tr.insertCell().append(el);
  }
  const actions = tr.insertCell();
  for (const [label, fn] of [
    ["Up", () => tr.previousElementSibling?.before(tr)],
    ["Down", () => tr.nextElementSibling?.after(tr)],
    ["Delete", () => tr.remove()],
  ]) {
    const btn = node("button", label);
    btn.onclick = fn;
    actions.append(btn);
  }
  return tr;
}
function showRules(rules) {
  if (!Array.isArray(rules) || rules.some(r => typeof r?.pattern !== "string" ||
    (r.enabled != null && typeof r.enabled !== "boolean") ||
    (r.enabled && (r.input == null || r.output == null)))) throw Error("Invalid discovery rules");
  $("rules").replaceChildren(...rules.map(ruleRow));
}
function readRules() {
  return [...$("rules").rows].map(tr => {
    const field = name => tr.querySelector(`[name="${name}"]`);
    const pattern = field("pattern").value.trim();
    if (!pattern) throw Error("Enter a pattern for each discovery rule");
    return {pattern, enabled: field("enabled").checked, input: rate(field("input").value),
      output: rate(field("output").value), group: field("group").value.trim()};
  });
}
bind("addRule", () => $("rules").append(ruleRow({})));

const billingSections = [
  ["Billing", ["mode", "currency", "treasury", "admin_exempt", "minimum_balance", "low_balance"]],
  ["Global limits", ["daily_limit", "monthly_limit", "prompt_limit", "output_limit"]],
  ["Avatar identity", ["domain", "oauth_provider", "require_uuid_subject"]],
  ["Wallet connection", ["engine", "connector_url", "credentials_profile", "https_check"]],
  ["SQL connection", ["host", "port", "database", "username", "tls"]],
  ["SQL tables and columns", ["wallet_table", "uuid_column", "balance_column", "ledger_table"]],
];
const labels = {
  treasury: "Treasury UUID", admin_exempt: "Exempt administrators",
  low_balance: "Low balance warning", prompt_limit: "Prompt token limit",
  output_limit: "Output token limit", oauth_provider: "OAuth provider",
  require_uuid_subject: "Require UUID subject", connector_url: "HTTPS connector URL",
  https_check: "Legacy HTTPS balance check", credentials_profile: "Server credential profile",
  tls: "Use TLS", uuid_column: "UUID column", discovery_minutes: "Discover every (minutes; 0 = off)",
  models: "Model patterns", discount: "Discount (%)", daily_limit: "Daily spending limit",
  monthly_limit: "Monthly spending limit", daily_tokens: "Daily tokens", monthly_tokens: "Monthly tokens",
};
const choices = {
  mode: ["simulate", "off", "live"],
  engine: ["mysql", "mariadb", "postgres", "grid", "demo"],
};
const tiers = {admin: "Administrator", lifetime: "Lifetime", paid_sim: "Paid sim", grant: "Grant", regular: "Regular"};
const labelFor = key => labels[key] || key.replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
function fields(parent, heading, keys, values, tier = "") {
  const section = node("section"), grid = node("div");
  grid.className = "grid";
  section.append(node("h2", heading), grid);
  parent.append(section);
  for (const key of keys) {
    const value = values[key];
    if (value === undefined) continue;
    const label = node("label", labelFor(key));
    const el = key === "group" ? groupField(value, "No group") : node(choices[key] ? "select" : "input");
    el.id = tier ? tier + "_" + key : key;
    el.dataset.key = key;
    el.dataset.tier = tier;
    if (choices[key]) options(el, choices[key].map(id => [id, id]), value);
    if (typeof value === "boolean") {
      el.type = "checkbox";
      el.checked = value;
    } else {
      if (typeof value === "number") {
        el.type = "number";
        el.required = true;
        el.min = ["port", "prompt_limit", "output_limit"].includes(key) ? 1 : 0;
        el.max = ({port:65535, prompt_limit:2000000, output_limit:100000, discount:100})[key] || Number.MAX_SAFE_INTEGER;
      }
      if (key === "treasury") el.pattern = "[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}";
      if (key === "connector_url") el.type = "url";
      el.value = Array.isArray(value) ? value.join(", ") : value;
      if (key === "currency" && ["I$", "L$"].includes(value)) el.value = "Doritos";
    }
    label.append(el);
    grid.append(label);
  }
}
let denominations = [];
function displayUnits() {
  $("unitEditor").hidden = !denominations.length;
  $("unitFields").replaceChildren();
  for (const unit of denominations) {
    const row = node("div");
    row.className = "grid";
    for (const [key, title] of Object.entries({symbol:"Symbol", name:"Singular", plural:"Plural", value:"Doritos"})) {
      const label = node("label", title), input = node("input");
      input.name = key;
      if (key === "value") input.type = "number";
      input.value = unit[key];
      input.disabled = unit.value === 1;
      label.append(input);
      row.append(label);
    }
    $("unitFields").append(row);
  }
}
bind("saveUnits", async () => {
  const units = Array.from($("unitFields").children, row =>
    Object.fromEntries(Array.from(row.querySelectorAll("input"), el =>
      [el.name, el.type === "number" ? el.valueAsNumber : el.value.trim()])));
  if (!confirm("Update display denominations for all wallets? Balances and prices will not change.")) return;
  denominations = (await api("denominations", {before: denominations, units})).units;
  displayUnits();
  info("Denominations saved.");
});
function displaySettings() {
  displayUnits();
  for (const id of ["billingFields", "tiers", "schedule"]) $(id).replaceChildren();
  for (const [title, keys] of billingSections) fields($("billingFields"), title, keys, settings);
  fields($("schedule"), "Automatic discovery", ["discovery_minutes"], settings);
  for (const [tier, name] of Object.entries(tiers))
    fields($("tiers"), name, ["group", "models", "daily_tokens", "monthly_tokens",
      "discount", "daily_limit", "monthly_limit", "unlimited"], settings.benefits[tier], tier);
  showRules(settings.rules);
  $("rules").dataset.original = JSON.stringify(readRules());
  $("modeBadge").textContent = settings.mode.toUpperCase();
  $("modeBadge").classList.toggle("live", settings.mode === "live");
}
async function loadSettings() {
  const data = await api("settings");
  ({settings, providers, groups} = data);
  denominations = data.denominations || [];
  const providerSelect = node("select");
  providerSelect.id = "provider";
  providerSelect.setAttribute("aria-label", "Provider");
  options(providerSelect, providers.map(id => [id, id]), $("provider").value);
  $("provider").replaceWith(providerSelect);
  options($("bulkGroup"), groupItems([], "Choose group"));
  $("restore").hidden = !data.previous;
  $("discoverAll").hidden = providers.length < 2;
  $("ruleHint").textContent = "Review all settings to persist rules and the schedule.";
  for (const button of document.querySelectorAll("nav button")) button.hidden = false;
  displaySettings();
}
bind("resetSettings", () => {
  if (confirm("Discard unsaved billing, benefits and discovery settings?")) displaySettings();
});
bind("configure", () => {
  const updated = structuredClone(settings), changes = [];
  for (const el of document.querySelectorAll("[data-key]")) {
    const {tier, key} = el.dataset;
    const target = tier ? updated.benefits[tier] : updated;
    const label = (tier ? tiers[tier] + " · " : "") + labelFor(key);
    if (!el.checkValidity()) throw Error(label + ": " + el.validationMessage);
    let value = el.value.trim();
    if (key === "currency" && value === "Doritos" && ["I$", "L$"].includes(target[key])) continue;
    if (el.type === "checkbox") value = el.checked;
    if (el.type === "number") value = el.valueAsNumber;
    if (key === "models") value = value.split(",").map(s => s.trim()).filter(Boolean);
    if (key === "connector_url" && value) {
      const url = new URL(value);
      if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash)
        throw Error("Use an HTTPS connector without credentials, query or fragment");
    }
    if (JSON.stringify(value) !== JSON.stringify(target[key])) {
      changes.push(`${label}: ${target[key]} → ${value}`);
      target[key] = value;
    }
  }
  const rules = readRules();
  if (JSON.stringify(rules) !== $("rules").dataset.original) {
    updated.rules = rules;
    changes.push("Replace discovery rules:\n" + (rules.map(r =>
      `${r.pattern} · ${r.enabled ? "ON" : "OFF"} · ${r.input}/${r.output} · ${r.group || "all groups"}`).join("\n") || "No rules"));
  }
  if (!changes.length) throw Error("No settings changes");
  if (updated.mode === "live") changes.unshift("LIVE billing: real wallet funds may be debited.");
  if (updated.mode === "off") changes.unshift("Billing is off: wallet checks are bypassed.");
  review(changes, updated.mode === "live" ? "Confirm live settings" : "Save settings", async () => {
    await api("configure", {before: settings, settings: updated});
    await loadSettings();
    info("Settings saved. Model drafts are separate.");
  });
});
bind("restore", () => review(["Replace the saved model catalog and discard current model drafts?",
  "Billing, benefits and discovery settings are not included."], "Restore previous catalog", async () => {
  await api("restore", {before});
  const data = await api("load");
  rows = normalize(JSON.parse(data.raw));
  before = data.raw;
  historyRows = [];
  selected.clear();
  $("restore").hidden = !(await api("settings")).previous;
  info("Previous catalog restored");
}));

let transactions = [];
function showStats() {
  $("transactions").replaceChildren();
  const query = $("txFilter").value.trim().toLowerCase();
  for (const tx of transactions) {
    if (![tx.avatar, tx.model, tx.state].join(" ").toLowerCase().includes(query)) continue;
    const tr = $("transactions").insertRow();
    for (const key of ["created", "avatar", "model", "state", "charged", "prompt_tokens", "completion_tokens"])
      tr.insertCell().textContent = tx[key] ?? "—";
  }
  if (!$("transactions").rows.length) info("No matching live transactions");
  else info($("transactions").rows.length + " live transactions");
}
async function stats() {
  const data = await api("stats");
  showSimulation((data.mode || settings.mode) === "simulate" ? data.simulation : null, true);
  transactions = data.transactions;
  $("summary").replaceChildren();
  function metric(name, value) {
    if (value !== null && typeof value === "object") {
      for (const [key, count] of Object.entries(value)) metric(name + " · " + key, count);
      return;
    }
    const card = node("div", labelFor(name));
    card.append(node("strong", value ?? "—"));
    $("summary").append(card);
  }
  for (const [name, value] of Object.entries(data.summary))
    if (["charged","total_charged"].includes(name) && data.currency) {
      const alt = largerUnit(data.denominations, value);
      metric(name, `${value} ${data.currency}${alt ? ` (${alt})` : ""}`);
    } else metric(name, value);
  showStats();
}
$("txFilter").oninput = showStats;
bind("refreshStats", stats);
for (const button of document.querySelectorAll("nav button")) {
  button.onclick = () => {
    const panel = button.dataset.panel;
    for (const el of document.querySelectorAll(".panel")) el.hidden = el.id !== panel;
    for (const tab of document.querySelectorAll("nav button")) tab.setAttribute("aria-pressed", tab === button);
    $("settingsActions").hidden = !integrated || ["models", "activity"].includes(panel);
    info("");
    if (panel === "activity") stats().catch(e => info(e.message));
  };
}
showRules([{pattern:"*-preview", enabled:false}]);
load().catch((e) => info(e.message));
