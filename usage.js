"use strict";

// Integer scaling keeps even fractional media prices exact.
function largerUnit(units, amount, scale = 1) {
  if (!units?.length || !Number.isSafeInteger(amount)) return "";
  const unit = units.slice(1).reverse().find(u => BigInt(amount) >= BigInt(u.value) * BigInt(scale));
  if (!unit) return "";
  const divisor = BigInt(unit.value) * BigInt(scale), n = BigInt(amount);
  const fraction = String(n % divisor).padStart(String(divisor).length - 1, "0").replace(/0+$/, "");
  const value = (n / divisor).toLocaleString() + (fraction ? (1.1).toLocaleString()[1] + fraction : "");
  return `${unit.symbol} ${value} ${n === divisor ? unit.name : unit.plural}`;
}

// Keep simulations distinct from the authoritative money ledger.
function showSimulation(report, admin = false) {
  const section = document.getElementById("simulation");
  section.replaceChildren();
  section.hidden = !report;
  if (!report) return;
  const add = (parent, tag, text) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    parent.append(element);
    return element;
  };
  const count = n => n.toLocaleString();
  const cost = row => `${(row.micros / 1000000).toFixed(6)} ${["I$", "L$"].includes(row.currency) ? "Doritos" : row.currency}`;
  const source = row => row.source === "provider" ? "Provider reported" : "Estimated locally";
  add(section, "h2", "Simulated usage · no charges");
  const media = report.media || [];
  const outputs = report.outputs || [];
  add(section, "p", "Each completed image or song counts as 150,000 token-equivalents. No currency is deducted.");
  if (!report.totals.length && !media.length) {
    add(section, "p", "No completed simulation requests recorded yet.");
    return;
  }
  const combined = report.totals.reduce((t, r) =>
    t + r.prompt_tokens + r.completion_tokens, 0);
  const equivalents = media.reduce((t,r) => t+r.tokens,0);
  add(section, "strong", `${count(combined)} tokens from text + ${count(equivalents)} media equivalents = ` +
    `${count(combined+equivalents)} total since reporting started`);
  for (const r of media) {
    add(section,"p",`${r.kind === "image" ? "Images" : "Songs"} · ${count(r.items)} completed · ${count(r.tokens)} token-equivalents`);
  }
  if (outputs.length) {
    add(section, "h3", "Recent media · up to 200 outputs");
    const scroll = add(section,"div");
    scroll.className = "scroll";
    const table = add(scroll,"table");
    const heading = table.createTHead().insertRow();
    for (const name of ["Local time", ...(admin ? ["Account"] : []), "Type","Source","Token-equivalents"])
      add(heading,"th",name);
    const body = table.createTBody();
    for (const r of outputs) {
      const row = body.insertRow();
      for (const value of [new Date(1000*r.created).toLocaleString(), ...(admin ? [r.avatar] : []),
        r.kind,r.channel,count(r.equivalents)]) row.insertCell().textContent=value;
    }
  }
  if (!report.totals.length) return;
  add(section, "h3", "Text usage");
  for (const r of report.totals) {
    add(section, "p", `${source(r)} · ${count(r.calls)} requests · ${count(r.prompt_tokens)} input · ` +
      `${count(r.completion_tokens)} output · ${cost(r)} simulated`);
  }
  add(section, "p", "Latest 200 successful requests. Simulations do not spend money or consume allowances.");
  const scroll = add(section, "div");
  scroll.className = "scroll";
  const table = add(scroll, "table");
  const heading = table.createTHead().insertRow();
  for (const name of ["Local time", ...(admin ? ["Avatar"] : []), "Model", "Count source",
    "Input", "Output", "Free tokens", "Simulated cost"]) add(heading, "th", name);
  const body = table.createTBody();
  for (const r of report.recent) {
    const row = body.insertRow();
    for (const value of [new Date(1000*r.created).toLocaleString(), ...(admin ? [r.avatar] : []),
      r.model, source(r), count(r.prompt_tokens), count(r.completion_tokens), count(r.free_tokens), cost(r)]) {
      row.insertCell().textContent = value;
    }
  }
}
