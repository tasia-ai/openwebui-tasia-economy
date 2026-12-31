"use strict";
const $ = (id) => document.getElementById(id);
const token = location.hash.slice(1);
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
      key(r).toLowerCase().includes($("query").value.toLowerCase()) &&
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
  if (String(x).trim() === "" || !Number.isFinite(+x) || +x < 0 || +x > 100000)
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
      typeof r.enabled !== "boolean"
    )
      throw Error("Invalid or duplicate model");
    seen.add(key(r));
    return {
      id: r.id,
      provider: r.provider,
      enabled: r.enabled,
      input: rate(r.input),
      output: rate(r.output),
      group: r.group || "",
    };
  });
}
function render() {
  const body = $("rows");
  body.replaceChildren();
  const visible = filtered();
  $("count").textContent =
    selected.size + " selected · " + visible.length + " shown";
  for (const r of visible) {
    const tr = body.insertRow(),
      id = key(r);
    for (const field of [
      "select",
      "id",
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
      const el = document.createElement("input");
      el.setAttribute("aria-label", field + " " + id);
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
              : field === "group"
                ? el.value.trim()
                : rate(el.value);
          checkpoint();
          r[field] = value;
          if (field === "enabled") render();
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
  render();
  info("Loaded " + rows.length + " models");
}
$("query").oninput = render;
$("state").onchange = render;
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
bind("apply", () => {
  if (!selected.size) throw Error("Select at least one model");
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
      case "Change %":
        if (!a || Number(a) < -100)
          throw Error("Enter a percentage of at least -100");
        for (const k of ["input", "output"])
          r[k] = rate(r[k] * (1 + Number(a) / 100));
        break;
      case "Set group":
        r.group = a;
        break;
    }
  }
  checkpoint();
  rows =
    action === "Remove" ? draft.filter((r) => !selected.has(key(r))) : draft;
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
bind("discover", async () => {
  const list = await api("discover", {
    provider: provider(),
    rules: JSON.parse($("rules").value),
  });
  const existing = new Set(rows.map(key));
  const draft = normalize([
    ...rows,
    ...list.filter((r) => !existing.has(key(r))),
  ]);
  info(draft.length - rows.length + " new models added to draft");
  checkpoint();
  rows = draft;
});
bind("export", () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob(
      [JSON.stringify({ rows, rules: JSON.parse($("rules").value) }, null, 2)],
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
    checkpoint();
    rows = draft;
    selected.clear();
    $("rules").value = JSON.stringify(data.rules || []);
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
    ].join(" · ");
  for (const r of rows) {
    const old = previous.get(key(r));
    if (!old || desc(r) !== desc(old))
      lines.push(key(r) + "   " + (old ? desc(old) : "New") + " → " + desc(r));
    previous.delete(key(r));
  }
  for (const k of previous.keys()) lines.push(k + " → Remove");
  if (!lines.length) throw Error("No changes");
  $("diff").textContent = lines.join("\n");
  $("dialog").showModal();
});
bind("cancel", () => $("dialog").close());
bind("save", async () => {
  $("dialog").close();
  const result = await api("save", { before, rows });
  before = result.raw;
  info("Saved. Refresh Open WebUI to reload the model list.");
});
load().catch((e) => info(e.message));
