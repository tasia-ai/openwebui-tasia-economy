"use strict";

const byId = (id) => document.getElementById(id);
const write = (id, value) => (byId(id).textContent = value);
const money = new Intl.NumberFormat(undefined, { maximumFractionDigits: 6 });
const modes = new Map([
  ["live", ["Live", "Paid usage can debit your wallet."]],
  ["simulate", ["Simulation", "Your balance may be checked, but no funds are debited."]],
  ["off", ["Billing off", "Wallet billing is disabled."]],
]);
let revision = null;
let busy = false;

async function post(endpoint, data) {
  const response = await fetch("./" + endpoint, {
    method: "POST",
    mode: "same-origin",
    credentials: "same-origin",
    redirect: "error",
    cache: "no-store",
    headers: { "Content-Type": "application/json", "X-Manager": "same-origin" },
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) throw new Error();
  return response;
}

function text(value) {
  if (typeof value !== "string") throw new Error();
  return value;
}

function whole(value) {
  if (!Number.isSafeInteger(value) || value < 0) throw new Error();
  return value;
}

function rate(value) {
  if (typeof value !== "number" && !/^\d+(\.\d+)?$/.test(text(value)))
    throw new Error();
  if (!Number.isFinite(Number(value)) || Number(value) < 0) throw new Error();
  return value;
}

function populate(id, records, empty, values) {
  const body = byId(id);
  body.replaceChildren();
  if (!Array.isArray(records)) throw new Error();
  for (const record of records) {
    const row = body.insertRow();
    for (const value of values(record)) row.insertCell().textContent = value;
  }
  if (!records.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = body.closest("table").tHead.rows[0].cells.length;
    cell.textContent = empty;
  }
}

function render(data) {
  if (!modes.has(data.mode) || !text(data.revision).trim() ||
      !text(data.currency).trim() || typeof data.consent !== "boolean" ||
      typeof data.unlimited !== "boolean") throw new Error();
  const [mode, description] = modes.get(data.mode);
  write("mode", mode);
  write("billing", description);
  showSimulation(data.mode === "simulate" ? data.simulation : null);
  document.querySelectorAll(".currency").forEach((el) => {
    el.textContent = data.currency;
  });
  if (data.balance !== null && !Number.isSafeInteger(data.balance)) throw new Error();
  const units = data.denominations || [];
  const base = data.balance === null ? "Unavailable" : `${data.balance.toLocaleString()} ${data.currency}`;
  const primary = largerUnit(units, data.balance);
  write("amount", primary || base);
  write("equivalent", primary ? base : "");
  byId("unitGuide").hidden = !units.length;
  byId("unitList").replaceChildren(...units.map(u => {
    const line = document.createElement("div");
    line.textContent = `${u.symbol} 1 ${u.name}` + (u.value === 1 ? " (base unit)" : ` = ${u.value.toLocaleString()} ${data.currency}`);
    return line;
  }));
  const threshold = whole(data.low_balance);
  write("notice", data.balance !== null && data.balance <= threshold ?
    `Low balance · threshold ${threshold.toLocaleString()} ${data.currency}` : "");
  const preview = data.mode === "simulate" && data.preview_limit > 0;
  byId("preferences").closest("section").hidden = preview;
  byId("allowances").hidden = preview;
  if (preview) {
    write("mode", "Free chat preview");
    write("notice", `${whole(data.preview_remaining)} of ${whole(data.preview_limit)} requests remaining. Resets at 00:00 UTC.`);
    write("billing", "No funds or payment consent required. Failed provider requests release their slots. Prices below are examples only.");
    if (data.balance === null) write("amount", "Wallet and live history unavailable");
  }
  if (data.mode === "live" && data.free_chats) {
    write("mode", `Live billing · ${whole(data.free_chats)} free chats per day`);
    write("billing", `${whole(data.chats_remaining)} of ${whole(data.free_chats)} free chats available across all models. ` +
      `Resets at 00:00 UTC. Pending chats reserve slots. Paid requests require your consent and deduct ${data.currency} from your wallet. ` +
      "Rates below apply to cl100k_base tokens counted separately for each input message (including history and system text) " +
      "and the returned answer. A temporary hold covers input and maximum output; unused funds are returned. Fractional costs carry forward.");
  }
  write("member", text(data.member) || "Standard");
  write("discount", `${whole(data.discount)}%`);
  write("day", data.unlimited ? "Unlimited" : whole(data.daily_remaining).toLocaleString());
  write("month", data.unlimited ? "Unlimited" : whole(data.monthly_remaining).toLocaleString());
  populate("models", data.models, "No models available.", (model) => [
    text(model.provider), model.display_name ? `${text(model.display_name)} (${text(model.id)})` : text(model.id), rate(model.input), rate(model.output),
  ]);
  populate("history", data.transactions, "No recent transactions.", (tx) => [
    new Date(whole(tx.created) * 1000).toLocaleString(),
    text(tx.model), text(tx.state), whole(tx.prompt_tokens).toLocaleString(),
    whole(tx.completion_tokens).toLocaleString(),
    money.format(whole(tx.micros) / 1_000_000), whole(tx.charged).toLocaleString(),
  ]);
  byId("consent").checked = data.consent;
  byId("longControls").hidden = !data.long_context_limit;
  byId("longContext").checked = data.long_context === true;
  byId("longContext").disabled = !data.consent;
  byId("consent").onchange = () => {
    byId("longContext").disabled = !byId("consent").checked;
    if (!byId("consent").checked) byId("longContext").checked = false;
  };
  if (data.long_context_limit) write("longTerms",`Allow longer paid chat history: up to ${whole(data.default_context_limit).toLocaleString()} input tokens, or ${whole(data.long_context_limit).toLocaleString()} for local Tasia. Longer history can increase charges. Free chats already include this context.`);
  byId("mediaControls").hidden = !(data.mode === "live" && data.media_micros > 0);
  byId("mediaConsent").checked = data.media_consent === true;
  if (!byId("mediaControls").hidden) {
    const price = (whole(data.media_micros)/1000000).toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:6});
    const alt = largerUnit(units, data.media_micros, 1000000);
    write("mediaTerms", `I agree to pay ${price} ${data.currency}${alt ? ` (${alt})` : ""} before discounts and allowances per completed image, edit or song (150,000 output units each), including tool calls. Separate from free chats. Batches reserve the full requested amount; incomplete outputs are refunded.`);
  }
  byId("daily").value = whole(data.daily_limit);
  byId("monthly").value = whole(data.monthly_limit);
  revision = data.revision;
}

async function update(preferences = null) {
  if (busy) return;
  busy = true;
  revision = null;
  byId("dashboard").hidden = true;
  byId("save").disabled = byId("refresh").disabled = true;
  byId("status").removeAttribute("data-error");
  write("status", preferences ? "Saving preferences…" : "Loading your wallet…");
  try {
    if (preferences) await post("preferences", preferences);
    const response = await post("overview", {});
    render(await response.json());
    byId("dashboard").hidden = false;
    byId("save").disabled = false;
    write("status", (preferences ? "Preferences saved. " : "") +
      `Updated at ${new Date().toLocaleTimeString()}.`);
    if (preferences) byId("save").focus();
  } catch {
    byId("status").toggleAttribute("data-error", true);
    write("status", preferences ?
      "Could not confirm your changes. Refresh to check your current preferences before trying again." :
      "Wallet unavailable. Check your sign-in and refresh.");
  } finally {
    busy = false;
    byId("refresh").disabled = false;
  }
}

for (const id of ["daily", "monthly"]) {
  const input = byId(id);
  input.addEventListener("input", () => {
    input.setCustomValidity(/^\d+$/.test(input.value) &&
      Number.isSafeInteger(Number(input.value)) ? "" : "Enter a whole amount of zero or more.");
  });
}
byId("preferences").addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy || !revision) return;
  update({
    consent: byId("consent").checked,
    ...(!byId("longControls").hidden ? {long_context:byId("longContext").checked} : {}),
    ...(!byId("mediaControls").hidden ? {media_consent:byId("mediaConsent").checked} : {}),
    daily_limit: whole(Number(byId("daily").value)),
    monthly_limit: whole(Number(byId("monthly").value)),
    revision,
  });
});
byId("refresh").addEventListener("click", () => {
  byId("daily").setCustomValidity("");
  byId("monthly").setCustomValidity("");
  update();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) update();
});
update();
