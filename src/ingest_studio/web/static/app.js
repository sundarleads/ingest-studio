"use strict";

/* Ingest Studio user interface.
   All text from files and from the workspace goes into the page with textContent,
   never as HTML. */

const S = {
  me: null, settings: null, step: null,
  name: "", folder: "", editing: false,
  browse: { catalog: "", schema: "", volume: "", path: "" },
  openLane: null, aiResult: null,
  monitorSel: null, openRun: null, runsShown: 10, explain: null,
  specsSel: null, timers: [],
};

const ZONES = ["Asia/Singapore", "UTC", "Asia/Kuala_Lumpur", "Asia/Jakarta", "Asia/Bangkok", "Asia/Manila",
  "Asia/Ho_Chi_Minh", "Asia/Seoul", "Asia/Tokyo", "Asia/Kolkata", "Australia/Sydney", "Europe/London"];
const ENV_VERSIONS = [["2", "2 (Python 3.11)"], ["3", "3 (Python 3.12)"], ["4", "4 (Python 3.12)"],
  ["5", "5 (Python 3.12)"], ["6", "6 (Python 3.12)"]];
const DELIMS = [[",", "comma"], ["|", "pipe"], ["\t", "tab"], [";", "semicolon"]];

/* Helpers ------------------------------------------------------------------ */

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "value") node.value = value;
    else if (key === "checked") node.checked = true;
    else if (key === "style") node.style.cssText = value;
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return node;
}

async function api(method, path, body) {
  const options = { method, headers: { "X-Ingest-Studio": "1" } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  let data = null;
  try { data = await response.json(); } catch (e) { data = null; }
  if (!response.ok) {
    const error = new Error((data && data.detail) ? (typeof data.detail === "string" ? data.detail : "The request is not valid.") : `The request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return data;
}

/* Three kinds of message: "err" (red) for errors only, "wait" (amber) when something must end first
   (HTTP 409 from the server), and the normal kind for information. */
function toast(message, kind) {
  const node = el("div", { class: "toast" + (kind ? " " + kind : ""), role: kind === "err" ? "alert" : "status", text: message });
  document.body.append(node);
  setTimeout(() => node.remove(), kind ? 9000 : 4000);
}
function toastError(error) { toast(error.message || String(error), error.status === 409 ? "wait" : "err"); }

function ask(title, text, okLabel) {
  return new Promise((resolve) => {
    const close = (answer) => { back.remove(); resolve(answer); };
    const back = el("div", { class: "modal-back" },
      el("div", { class: "modal", role: "dialog", "aria-modal": "true" },
        el("h2", { text: title }), el("p", { class: "muted", style: "margin:0", text: text }),
        el("div", { style: "display:flex;gap:10px;justify-content:flex-end" },
          el("button", { class: "btn", text: "Cancel", onclick: () => close(false) }),
          el("button", { class: "btn go", text: okLabel, onclick: () => close(true) }))));
    document.body.append(back);
  });
}

const badge = (text, kind) => el("span", { class: "badge b-" + kind, text });
const fmtNum = (n) => Number(n || 0).toLocaleString("en-GB");
const plural = (n, word) => `${fmtNum(n)} ${word}${Number(n) === 1 ? "" : "s"}`;
function fmtBytes(n) {
  const units = ["bytes", "KB", "MB", "GB", "TB"];
  let value = Number(n || 0); let i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
  return i === 0 ? `${value} bytes` : `${value.toFixed(1)} ${units[i]}`;
}
function fmtTime(ms) {
  if (!ms) return "";
  const d = new Date(Number(ms));
  return d.toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
function fill(node, ...kids) {
  node.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
  return node;
}
function clearTimers() { S.timers.forEach(clearTimeout); S.timers = []; }
function later(fn, ms) { S.timers.push(setTimeout(fn, ms)); }
function view() { return document.getElementById("view"); }
function show(...nodes) { const v = view(); fill(v, ...nodes.flat()); }
function pageTop(title, lead, actions) {
  return el("div", { class: "top" },
    el("div", {}, el("h1", { text: title }), lead ? el("p", { class: "lead" }, lead) : null),
    actions && actions.length ? el("div", { class: "actions" }, actions) : null);
}
function errorNote(error) {
  if (error && error.status === 409) return el("div", { class: "note warn", role: "status", text: error.message });
  return el("div", { class: "note err", role: "alert", text: (error && error.message) || String(error) });
}
/* A link to a workspace page, in a new tab. Only https links: any other link from the server is not shown. */
function ext(href, text, cls) {
  return typeof href === "string" && /^https:\/\//.test(href) ? el("a", { class: cls || "ext", href, target: "_blank", rel: "noopener noreferrer", text }) : null;
}
function track(stage) {
  const names = ["Source", "Discover", "Map", "Review", "Run"];
  const now = names.indexOf(stage) + 1;
  return el("div", { class: "track", "aria-label": "Progress" }, names.map((n, i) =>
    el("span", { class: i + 1 < now ? "done" : (i + 1 === now ? "now" : "") }, n)));
}

/* Display choices of each user (kept in this browser only) -------------------------- */

const THEMES = [["teal", "Teal", "#0E7C86"], ["ocean", "Ocean", "#1F5FAD"], ["plum", "Plum", "#7A3E9D"],
  ["forest", "Forest", "#2F7D4A"], ["graphite", "Graphite", "#4A5560"]];
const SIZES = [["normal", "Normal"], ["large", "Large"]];

const PREFS = {};  // the choices of this page; the browser storage keeps them for the next visit, when it can
function pref(key, fallback) {
  if (key in PREFS) return PREFS[key];
  try { return localStorage.getItem("ingest-studio." + key) || fallback; } catch (e) { return fallback; }
}
function savePref(key, value) {
  PREFS[key] = value;
  try { localStorage.setItem("ingest-studio." + key, value); } catch (e) { /* the choice stays for this page only */ }
}
function applyPrefs() {
  const theme = pref("theme", "teal");
  const size = pref("size", "normal");
  document.documentElement.dataset.theme = THEMES.some((t) => t[0] === theme) ? theme : "teal";
  document.documentElement.dataset.size = SIZES.some((x) => x[0] === size) ? size : "normal";
  const pinned = pref("menu", "pinned") !== "collapsed";
  document.getElementById("app").classList.toggle("collapsed", !pinned);
  const pin = document.getElementById("pin");
  const label = pinned ? "Unpin the menu" : "Pin the menu";
  pin.setAttribute("aria-label", label); pin.title = label; pin.setAttribute("aria-pressed", pinned ? "true" : "false");
}
function initMenu() {
  applyPrefs();
  document.getElementById("pin").addEventListener("click", () => {
    savePref("menu", pref("menu", "pinned") === "collapsed" ? "pinned" : "collapsed");
    applyPrefs();
  });
  document.getElementById("me").addEventListener("click", (e) => { e.stopPropagation(); togglePanel(); });
  document.addEventListener("click", (e) => { const pop = document.getElementById("pop"); if (pop && !pop.contains(e.target)) closePanel(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && document.getElementById("pop")) { closePanel(); document.getElementById("me").focus(); }
  });
}
function closePanel() {
  const pop = document.getElementById("pop");
  if (pop) { pop.remove(); document.getElementById("me").setAttribute("aria-expanded", "false"); }
}
/* Mark the pressed button of a group in place, so the keyboard focus stays on it. */
function pressOnly(group, button) {
  group.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b === button ? "true" : "false"));
}
function togglePanel() {
  if (document.getElementById("pop")) return closePanel();
  const me = S.me || {};
  const swatches = el("div", { class: "swatches", role: "group", "aria-label": "Colours" }, THEMES.map(([key, name, colour]) =>
    el("button", { class: "swatch", type: "button", title: name, "aria-label": name, "aria-pressed": pref("theme", "teal") === key ? "true" : "false", style: `background:${colour}`,
      onclick: (e) => { e.stopPropagation(); savePref("theme", key); applyPrefs(); pressOnly(swatches, e.currentTarget); } })));
  const sizes = el("div", { class: "seg", role: "group", "aria-label": "Text size" }, SIZES.map(([key, name]) =>
    el("button", { type: "button", text: name, "aria-pressed": pref("size", "normal") === key ? "true" : "false",
      onclick: (e) => { e.stopPropagation(); savePref("size", key); applyPrefs(); pressOnly(sizes, e.currentTarget); } })));
  const pop = el("div", { class: "pop", id: "pop", role: "dialog", "aria-label": "Your profile", onclick: (e) => e.stopPropagation() },
    el("div", { style: "display:flex;gap:12px;align-items:center" }, el("span", { class: "avatar", text: initials(me.user) }),
      el("div", { style: "min-width:0" }, el("div", { style: "font-weight:600;overflow-wrap:anywhere", text: displayName(me.user) }),
        el("div", { class: "small muted", style: "overflow-wrap:anywhere", text: me.user || "" }))),
    el("div", { class: "small" }, el("span", { class: "muted", text: "Role: " }), me.admin ? "App admin" : "User"),
    el("div", { style: "display:flex;flex-direction:column;gap:8px" }, el("h3", { text: "Colours" }), swatches),
    el("div", { style: "display:flex;flex-direction:column;gap:8px" }, el("h3", { text: "Text size" }), sizes),
    el("a", { class: "ext", href: "#/setup", text: "Open Setup", onclick: () => closePanel() }));
  document.getElementById("app").append(pop);
  document.getElementById("me").setAttribute("aria-expanded", "true");
  const current = pop.querySelector('.swatch[aria-pressed="true"]');
  if (current) current.focus({ preventScroll: true });
}
function initials(email) {
  const name = String(email || "").split("@")[0].replace(/[^A-Za-z]+/g, " ").trim();
  const parts = name.split(" ").filter(Boolean);
  if (!parts.length) return "?";
  return (parts.length > 1 ? parts[0][0] + parts[1][0] : parts[0].slice(0, 2)).toUpperCase();
}
function displayName(email) {
  const name = String(email || "").split("@")[0].replace(/[._-]+/g, " ").replace(/[0-9]+/g, "").trim();
  return name ? name.replace(/\b[a-z]/g, (c) => c.toUpperCase()) : "Signed-in user";
}
function showConnection(problem) {
  const box = document.getElementById("conn");
  box.hidden = !problem;
  box.textContent = problem || "";
}

/* Router ------------------------------------------------------------------- */

async function render() {
  clearTimers();
  const parts = (location.hash || "#/").slice(2).split("/");
  const route = parts[0] || "";
  document.querySelectorAll("aside nav a").forEach((a) => a.classList.toggle("on", a.dataset.route === route));
  document.getElementById("main").scrollTop = 0;
  try {
    if (!S.settings) await loadSettings();
    showConnection("");
    if (route === "setup" || (!route && !S.settings.ready)) return await renderSetup();
    if (route === "new") return await renderNew(parts[1], parts[2]);
    if (route === "specs") return await renderSpecs();
    if (route === "monitor" || !route) return await renderMonitor(parts[1]);
    location.hash = "#/monitor";
  } catch (error) {
    if (!S.settings) showConnection("Cannot reach Ingest Studio. Check your connection, then open the page again.");
    show(errorNote(error));
  }
}
window.addEventListener("hashchange", render);

async function loadSettings() {
  S.settings = await api("GET", "/api/settings");
  if (!S.me) {
    try { S.me = await api("GET", "/api/me"); } catch (e) { S.me = { user: "", catalog: S.settings.catalog, admin: false }; }
  }
  document.getElementById("avatar").textContent = initials(S.me.user);
  document.getElementById("me-name").textContent = displayName(S.me.user);
  document.getElementById("me").title = S.me.user || "";
}

/* Setup -------------------------------------------------------------------- */

const STEPS = [
  { key: "storage", title: "Storage", required: true, sub: (s) => `Bronze tables go to ${S.settings.catalog}.${s.storage.bronze_schema}` },
  { key: "compute", title: "Compute", required: true, sub: (s) => s.compute.type === "classic" ? "Classic job cluster" : `Serverless, environment version ${s.compute.environment_version}` },
  { key: "warehouse", title: "Warehouse and time zone", required: true, sub: (s) => `${s.warehouse.warehouse_id || "No warehouse"}, ${s.warehouse.time_zone}` },
  { key: "ai", title: "AI assistance", required: false, sub: (s) => s.ai.enabled ? `On, ${s.ai.endpoint}` : "Optional. Names, clustering, explanations" },
];

async function renderSetup() {
  const s = S.settings.settings;
  if (!S.step) S.step = (STEPS.find((x) => x.required && !s[x.key].done) || STEPS[0]).key;
  const list = STEPS.map((step, i) => {
    const done = s[step.key].done;
    const active = S.step === step.key;
    const state = done ? badge("Done", "ready") : active ? badge("In progress", "run") : step.required ? badge("To do", "skip") : badge("Optional", "skip");
    return el("button", { class: "stepbtn" + (active ? " active" : ""), "aria-current": active ? "step" : null, onclick: () => { S.step = step.key; S.setupNote = null; renderSetup(); } },
      el("span", { class: "num" + (done ? " ok" : active ? " now" : ""), text: String(i + 1) }),
      el("span", { style: "flex:1" }, el("h3", { text: step.title }), el("span", { class: "small muted", text: step.sub(s) })),
      state);
  });
  const ready = S.settings.required_done;
  const box = el("div", { style: "padding:16px 18px;border-radius:14px;background:var(--grey-bg)" },
    el("div", { style: "display:flex;justify-content:space-between;font-weight:600" },
      el("span", { text: S.settings.ready ? "Ready to ingest" : "Almost ready" }), el("span", { text: `${ready} of 3 required` })),
    el("div", { class: "bar", style: "margin-top:10px" }, el("i", { style: `width:${Math.round(ready / 3 * 100)}%` })),
    el("div", { class: "small muted", style: "margin-top:8px", text: S.settings.ready ? "Every new ingestion uses these settings." : "Save the required steps to finish. AI assistance is optional." }));
  const form = await setupForm(S.step, s);
  show(
    pageTop("Connect once", "Four settings for this workspace. After that, every ingestion uses them, and you only choose a folder.",
      [el("button", { class: "btn go", text: "Start the first ingestion", disabled: !S.settings.ready, onclick: () => { location.hash = "#/new"; } })]),
    el("div", { class: "split" }, el("div", { style: "display:flex;flex-direction:column;gap:10px" }, list, box), form));
}

const RESERVED = ["app", "specs", "landing", "information_schema"];

function workspaceLink(key, values) {
  const host = S.settings.host;
  if (!host) return null;
  const enc = encodeURIComponent;
  if (key === "storage") return ext(`${host}/explore/data/${enc(S.settings.catalog)}/${enc(values.bronze_schema || "")}`, "Open the schema in Catalog Explorer");
  if (key === "compute") return ext(`${host}/compute`, "Open Compute");
  if (key === "warehouse") return values.warehouse_id ? ext(`${host}/sql/warehouses/${enc(values.warehouse_id)}`, "Open the SQL warehouse") : null;
  return values.endpoint ? ext(`${host}/ml/endpoints/${enc(values.endpoint)}`, "Open the serving endpoint") : ext(`${host}/ml/endpoints`, "Open Serving");
}

async function setupForm(key, s) {
  const values = JSON.parse(JSON.stringify(s[key]));
  const body = el("div", { style: "display:flex;flex-direction:column;gap:18px" });
  let title = ""; let lead = "";
  if (key === "storage") {
    title = "Storage"; lead = `The app keeps its state, the specs and the bronze tables in the catalog ${S.settings.catalog}.`;
    let schemas = [];
    try { schemas = await api("GET", "/api/schemas"); } catch (e) { schemas = [values.bronze_schema]; }
    const choices = schemas.filter((x) => !RESERVED.includes(x));
    body.append(el("label", { class: "field" }, "Bronze schema",
      el("input", { type: "text", list: "schema-list", value: values.bronze_schema, maxlength: "255", autocomplete: "off",
        "aria-describedby": "schema-help", oninput: (e) => { values.bronze_schema = e.target.value.trim(); } }),
      el("datalist", { id: "schema-list" }, choices.map((x) => el("option", { value: x }))),
      el("span", { id: "schema-help", class: "small muted", text: `Select a schema of ${S.settings.catalog}, or type a new name. Save and continue makes a new schema.` })));
  } else if (key === "compute") {
    title = "Compute"; lead = "Choose where Ingest Studio runs the onboarding job and the pipelines.";
    const detail = el("div");
    const tiles = el("div", { class: "tiles" });
    const draw = () => {
      fill(tiles, 
        tile("Serverless", "No cluster to manage. Starts in seconds. The only choice on Free Edition.", values.type === "serverless", () => { values.type = "serverless"; draw(); }),
        tile("Classic job cluster", "You choose the runtime, node type and workers.", values.type === "classic", () => { values.type = "classic"; draw(); }));
      if (values.type === "serverless") {
        fill(detail, el("label", { class: "field" }, "Serverless environment version",
          el("select", { onchange: (e) => { values.environment_version = e.target.value; } },
            ENV_VERSIONS.map(([v, label]) => el("option", { value: v, selected: v === String(values.environment_version), text: label })))));
      } else {
        fill(detail, el("div", { class: "grid2" },
          el("label", { class: "field" }, "Databricks Runtime version", el("input", { type: "text", value: values.spark_version, placeholder: "16.4.x-scala2.12", oninput: (e) => { values.spark_version = e.target.value; } })),
          el("label", { class: "field" }, "Node type", el("input", { type: "text", value: values.node_type_id, placeholder: "i3.xlarge", oninput: (e) => { values.node_type_id = e.target.value; } })),
          el("label", { class: "field" }, "Workers", el("input", { type: "text", inputmode: "numeric", value: String(values.num_workers), oninput: (e) => { values.num_workers = e.target.value; } }))));
      }
    };
    draw();
    body.append(tiles, detail);
  } else if (key === "warehouse") {
    title = "Warehouse and time zone"; lead = "The app reads the pipeline event logs on this warehouse. The time zone applies to time stamps without an offset.";
    let warehouses = [];
    try { warehouses = await api("GET", "/api/warehouses"); } catch (e) { warehouses = []; }
    if (!values.warehouse_id && warehouses.length) values.warehouse_id = warehouses[0].id;
    body.append(el("div", { class: "grid2" },
      el("label", { class: "field" }, "SQL warehouse",
        el("select", { onchange: (e) => { values.warehouse_id = e.target.value; } },
          warehouses.length ? warehouses.map((w) => el("option", { value: w.id, selected: w.id === values.warehouse_id, text: `${w.name} (${w.id})` })) : el("option", { value: values.warehouse_id, text: values.warehouse_id || "No warehouse found" }))),
      el("label", { class: "field" }, "Source time zone",
        el("input", { type: "text", list: "zones", value: values.time_zone, oninput: (e) => { values.time_zone = e.target.value; } }),
        el("datalist", { id: "zones" }, ZONES.map((z) => el("option", { value: z }))))));
  } else {
    title = "AI assistance"; lead = "Optional. AI suggests names, descriptions and clustering, and explains failed runs. It never receives data values.";
    const box = el("input", { type: "checkbox", id: "aion", checked: values.enabled, onchange: (e) => { values.enabled = e.target.checked; } });
    body.append(el("label", { style: "display:flex;gap:10px;align-items:center" }, box, "Turn on AI assistance"),
      el("label", { class: "field" }, "Serving endpoint (Unity AI Gateway)",
        el("input", { type: "text", value: values.endpoint, placeholder: "databricks-claude-sonnet-4", oninput: (e) => { values.endpoint = e.target.value; } })));
  }
  const result = el("div", { style: "display:flex;flex-direction:column;gap:10px" });
  if (S.setupNote && S.setupNote.key === key) {
    result.append(el("div", { class: "note", text: "Saved." }), el("div", { class: "note warn" }, S.setupNote.notes.map((n) => el("div", { text: n }))));
  }
  const notes = (answer) => (answer.notes && answer.notes.length) ? el("div", { class: "note warn" }, answer.notes.map((n) => el("div", { text: n }))) : null;
  const send = async (testOnly) => {
    fill(result, el("div", { class: "bar busy" }, el("i")));
    try {
      const answer = await api("POST", `/api/settings/${key}`, { values, test_only: testOnly });
      if (answer.passed) {
        await loadSettings();
        if (testOnly) { fill(result, el("div", { class: "note", text: "The test passed." }), notes(answer)); return; }
        toast(`${STEPS.find((x) => x.key === key).title} is saved.`);
        if (answer.notes && answer.notes.length) { S.setupNote = { key, notes: answer.notes }; return renderSetup(); }
        const next = STEPS.find((x) => !S.settings.settings[x.key].done && x.key !== key);
        S.step = next ? next.key : key;
        return renderSetup();
      }
      if (!testOnly) await loadSettings();
      fill(result, el("div", { class: "note err", role: "alert" }, answer.problems.map((p) => el("div", { text: p }))), notes(answer));
    } catch (error) { fill(result, errorNote(error)); }
  };
  const admin = Boolean(S.settings.admin);
  return el("div", { class: "panel pad", style: "display:flex;flex-direction:column;gap:20px" },
    el("div", {}, el("h2", { text: title }), el("p", { class: "muted", style: "margin:6px 0 0", text: lead })),
    admin ? null : el("div", { class: "note warn", text: "Only app admins can change the setup. You can see the values." }),
    body, el("div", {}, workspaceLink(key, values)), result,
    el("div", { style: "display:flex;justify-content:space-between;align-items:center;padding-top:14px;border-top:1px solid #E7ECF0;gap:10px;flex-wrap:wrap" },
      el("span", { class: "small muted", text: "Saved values apply to the next load of each ingestion." }),
      el("div", { style: "display:flex;gap:10px" },
        el("button", { class: "btn", text: "Test", disabled: !admin, onclick: () => send(true) }),
        el("button", { class: "btn go", text: "Save and continue", disabled: !admin, onclick: () => send(false) }))));
}

function tile(title, text, on, onclick) {
  return el("button", { class: "tilepick" + (on ? " on" : ""), onclick, "aria-pressed": on ? "true" : "false" },
    el("div", { style: "display:flex;justify-content:space-between;align-items:center;gap:8px" }, el("h3", { text: title }), on ? badge("Selected", "ready") : null),
    el("div", { class: "small muted", text }));
}

/* New ingestion ------------------------------------------------------------- */

async function renderNew(name, stage) {
  if (!S.settings.ready) {
    return show(pageTop("New ingestion", "Complete the required Setup steps first.", [el("a", { class: "btn go", href: "#/setup", text: "Open Setup" })]));
  }
  if (!name) {
    // The menu link starts a new ingestion: forget an earlier "Edit tables" or "Scan again".
    S.editing = false; S.folder = "";
    return renderSource();
  }
  if (!/^[a-z][a-z0-9_]{2,39}$/.test(name)) return show(errorNote(new Error("This address has no valid ingestion name.")), el("a", { class: "btn", href: "#/new", text: "New ingestion" }));
  if (name !== S.name) { S.editing = false; S.folder = ""; }
  S.name = name;
  if (stage === "discover") return renderDiscover();
  if (stage === "map") return renderMap();
  if (stage === "review") return renderReview();
  if (stage === "run") return renderRun();
  return renderSource();
}

/* Enter or Space on an element with the button role, but not on a field or a tick box inside it. */
function keyActivate(e) {
  if (e.target !== e.currentTarget || (e.key !== "Enter" && e.key !== " ")) return;
  e.preventDefault();
  e.currentTarget.click();
}
function backToSource() { return S.editing && S.name ? `#/new/${S.name}/source` : "#/new"; }

/* Folder picker: columns like the Databricks file browser. A tick on a folder ticks everything below it.
   The user can untick an item below a ticked folder, and tick items in other places. */

const MAX_COLUMNS = 5;

function pickState(root) {
  if (!S.pick || S.pick.root !== root) S.pick = { root, open: [], cache: {}, ticked: new Set(), unticked: new Set(), errors: {} };
  return S.pick;
}
function parentOf(path) {
  const trimmed = path.endsWith("/") ? path.slice(0, -1) : path;
  const at = trimmed.lastIndexOf("/");
  return at < 0 ? "" : trimmed.slice(0, at + 1);
}
function isOn(pk, path) {
  for (let p = path; ; p = parentOf(p)) {
    if (pk.unticked.has(p)) return false;
    if (pk.ticked.has(p)) return true;
    if (!p) return false;
  }
}
/* True when "other" is below the folder "path". A file has nothing below it. */
function under(path, other) { return (path === "" || path.endsWith("/")) && other !== path && other.startsWith(path); }
function mixed(pk, path) {
  const on = isOn(pk, path);
  return [...(on ? pk.unticked : pk.ticked)].some((p) => under(path, p));
}
/* A ticked folder whose listing is cut at 500 items cannot have an untick below it:
   the page does not know its other items, so the scan would lose them. */
function cutFolderAbove(pk, path) {
  for (let p = parentOf(path); ; p = parentOf(p)) {
    if (pk.cache[p] && pk.cache[p].more && isOn(pk, p)) return p;
    if (!p) return null;
  }
}
const MAX_SELECTION = 200;
function toggle(pk, path) {
  // A click on a partly ticked box ticks all of it.
  const value = mixed(pk, path) ? true : !isOn(pk, path);
  if (!value && cutFolderAbove(pk, path) !== null) {
    toast("This folder has more than 500 items, so you cannot untick items in it. Tick the folders or files that you need, not the folder above them.", "wait");
    return;
  }
  for (const set of [pk.ticked, pk.unticked]) for (const p of [...set]) if (under(path, p)) set.delete(p);
  pk.ticked.delete(path); pk.unticked.delete(path);
  if (value !== isOn(pk, path)) (value ? pk.ticked : pk.unticked).add(path);
}
function expand(pk, path) {
  // "" is the volume root, a folder.
  if (path !== "" && !path.endsWith("/")) return isOn(pk, path) ? [path] : [];
  if (isOn(pk, path) && !mixed(pk, path)) return [path];
  if (!isOn(pk, path) && !mixed(pk, path)) return [];
  const listing = pk.cache[path];
  if (!listing) return isOn(pk, path) ? [path] : [];
  return [...listing.folders.map((f) => path + f + "/"), ...listing.files.map((f) => path + f.name)].flatMap((child) => expand(pk, child));
}
function selectionOf(pk) {
  const items = expand(pk, "");
  if (!items.length) return null;
  const folders = items.map((i) => (i.endsWith("/") ? i : parentOf(i)));
  let common = folders[0];
  for (const f of folders) while (!f.startsWith(common)) common = parentOf(common);
  const rel = items.map((i) => i.slice(common.length)).filter((i) => i !== "");
  return { folder: pk.root + "/" + common, items, selection: items.length === 1 && items[0] === common ? [] : rel };
}

async function renderSource() {
  const b = S.browse;
  const nameInput = el("input", { type: "text", value: S.editing ? S.name : "", placeholder: "hr_payroll", maxlength: "40", disabled: S.editing, "aria-label": "Ingestion name" });
  const pickBox = el("div");
  const result = el("div");
  const selects = el("div", { class: "grid2", style: "grid-template-columns:repeat(3,minmax(0,1fr))" });
  const options = (items, current, label) => [el("option", { value: "", text: `Select a ${label}` }), items.map((x) => el("option", { value: x, selected: x === current, text: x }))];
  const scanBtn = el("button", { class: "btn go", text: "Scan folder" });
  const load = async (pk, path) => {
    if (pk.cache[path]) return;
    try { pk.cache[path] = await api("GET", "/api/browse/entries?path=" + encodeURIComponent(pk.root + "/" + path)); }
    catch (error) { pk.errors[path] = error.message; pk.cache[path] = { folders: [], files: [], more: false }; }
  };
  const drawPicker = async () => {
    if (!b.volume) { fill(pickBox); scanBtn.textContent = "Scan folder"; return; }
    const root = `/Volumes/${b.catalog}/${b.schema}/${b.volume}`;
    if (S.editing) {
      fill(pickBox, el("div", { class: "field" }, "Landing folder", el("span", { class: "mono", text: S.folder })),
        el("div", { class: "small muted", text: "A new scan of an ingestion reads its whole folder." }));
      scanBtn.textContent = "Scan folder";
      return;
    }
    const pk = pickState(root);
    const paths = ["", ...pk.open];
    await Promise.all(paths.map((path) => load(pk, path)));
    const shown = paths.slice(-MAX_COLUMNS);
    const column = (path) => {
      const listing = pk.cache[path];
      const next = pk.open[pk.open.indexOf(path) + 1] || (path === "" ? pk.open[0] : null);
      const row = (item, isFolder, size) => {
        const full = path + item + (isFolder ? "/" : "");
        const box = el("input", { type: "checkbox", "aria-label": `Select ${item}`, checked: isOn(pk, full) && !mixed(pk, full),
          onclick: (e) => e.stopPropagation(), onchange: () => { toggle(pk, full); drawPicker(); } });
        box.indeterminate = mixed(pk, full);
        const open = isFolder && next === full;
        return el("div", { class: "prow" + (open ? " open" : ""), role: isFolder ? "button" : null, tabindex: isFolder ? "0" : null,
          onclick: isFolder ? () => { const at = path === "" ? 0 : pk.open.indexOf(path) + 1; pk.open = [...pk.open.slice(0, at), full]; drawPicker(); } : () => { toggle(pk, full); drawPicker(); },
          onkeydown: isFolder ? keyActivate : null },
          box, el("span", { class: "n", text: item + (isFolder ? "/" : "") }), el("span", { class: "k", text: isFolder ? "" : fmtBytes(size) }));
      };
      return el("div", { class: "col" }, el("div", { class: "col-h", text: path ? path.split("/").filter(Boolean).pop() + "/" : b.volume }),
        pk.errors[path] ? el("div", { class: "small", style: "padding:10px 12px;color:var(--rose-tx)", text: pk.errors[path] }) : null,
        listing.folders.map((f) => row(f, true)), listing.files.map((f) => row(f.name, false, f.size)),
        !listing.folders.length && !listing.files.length && !pk.errors[path] ? el("div", { class: "small muted", style: "padding:10px 12px", text: "Empty folder" }) : null,
        listing.more ? el("div", { class: "small muted", style: "padding:10px 12px", text: "The first 500 items show. Tick the folder to read all of it." }) : null);
    };
    const sel = selectionOf(pk);
    const folders = sel ? sel.items.filter((i) => i === "" || i.endsWith("/")).length : 0;
    const files = sel ? sel.items.length - folders : 0;
    scanBtn.textContent = !sel ? "Scan folder" : [folders ? plural(folders, "folder") : null, files ? plural(files, "file") : null].filter(Boolean).join(" and ").replace(/^/, "Scan ");
    fill(pickBox, el("div", { class: "field" }, "Landing folders and files",
      el("div", { class: "pick" },
        el("div", { class: "pick-top" }, root, pk.open.length ? "/" + pk.open[pk.open.length - 1] : "/"),
        el("div", { class: "cols", style: `grid-template-columns:repeat(${shown.length},minmax(200px,1fr))` }, shown.map(column)),
        el("div", { class: "pick-bar" }, el("span", { class: "small muted", text: "Selected" }),
          sel ? sel.items.slice(0, 12).map((i) => el("span", { class: "chip", text: i || b.volume + "/" })) : el("span", { class: "small muted", text: "Nothing yet. Tick a folder or a file." }),
          sel && sel.items.length > 12 ? el("span", { class: "small muted", text: `and ${sel.items.length - 12} more` }) : null),
        sel && sel.selection.length > MAX_SELECTION ? el("div", { class: "note warn", role: "status", style: "margin:0 12px 12px",
          text: `The selection has ${sel.selection.length} items. The limit is ${MAX_SELECTION}. Tick a folder in place of its items.` }) : null)));
  };
  const drawSelects = async () => {
    let catalogs = []; let schemas = []; let volumes = [];
    try {
      catalogs = await api("GET", "/api/browse/catalogs");
      if (b.catalog) schemas = await api("GET", "/api/browse/schemas?catalog=" + encodeURIComponent(b.catalog));
      if (b.catalog && b.schema) volumes = await api("GET", `/api/browse/volumes?catalog=${encodeURIComponent(b.catalog)}&schema=${encodeURIComponent(b.schema)}`);
    } catch (error) { fill(result, errorNote(error)); }
    fill(selects,
      el("label", { class: "field" }, "Catalog", el("select", { disabled: S.editing, onchange: (e) => { b.catalog = e.target.value; b.schema = ""; b.volume = ""; drawSelects(); } }, options(catalogs, b.catalog, "catalog"))),
      el("label", { class: "field" }, "Schema", el("select", { disabled: !b.catalog || S.editing, onchange: (e) => { b.schema = e.target.value; b.volume = ""; drawSelects(); } }, options(schemas, b.schema, "schema"))),
      el("label", { class: "field" }, "Volume", el("select", { disabled: !b.schema || S.editing, onchange: (e) => { b.volume = e.target.value; drawSelects(); } }, options(volumes, b.volume, "volume"))));
    drawPicker();
  };
  if (S.editing && S.folder) {
    const parts = S.folder.split("/").filter(Boolean);
    Object.assign(b, { catalog: parts[1], schema: parts[2], volume: parts[3] });
  }
  let starting = false;
  const scan = async () => {
    if (starting) return;
    const name = S.editing ? S.name : nameInput.value.trim();
    if (!b.volume) { fill(result, errorNote(new Error("Select a catalog, a schema and a volume."))); return; }
    let body = { folder: S.folder, editing: true };
    if (!S.editing) {
      const sel = selectionOf(pickState(`/Volumes/${b.catalog}/${b.schema}/${b.volume}`));
      if (!sel) { fill(result, errorNote(new Error("Tick at least one folder or file."))); return; }
      if (sel.selection.length > MAX_SELECTION) { fill(result, errorNote(new Error(`Tick at most ${MAX_SELECTION} items. Tick a folder in place of its items.`))); return; }
      body = { folder: sel.folder, editing: false, selection: sel.selection };
    }
    starting = true; scanBtn.disabled = true;
    try {
      await api("POST", `/api/ingestions/${encodeURIComponent(name)}/scan`, body);
      S.name = name; S.folder = body.folder; S.openLane = null; S.aiResult = null;
      location.hash = `#/new/${name}/discover`;
    } catch (error) { fill(result, errorNote(error)); }
    finally { starting = false; scanBtn.disabled = false; }
  };
  scanBtn.addEventListener("click", scan);
  show(track("Source"),
    pageTop(S.editing ? `Scan ${S.name} again` : "Choose the landing folders", "Tick the folders and files where the agency files land. A tick on a folder takes everything below it. The scan reads samples only. It does not change your files.",
      [scanBtn]),
    el("div", { class: "panel pad", style: "display:flex;flex-direction:column;gap:18px" },
      el("label", { class: "field", style: "max-width:420px" }, "Ingestion name", nameInput,
        el("span", { class: "small muted", text: "3 to 40 characters: a to z, 0 to 9 and _. Start with a letter." })),
      selects, pickBox, result));
  drawSelects();
}

function lane(kind, src, srcMeta, chips, dst, dstMeta, state, extra) {
  return el("div", Object.assign({ class: `lane ${kind}` }, extra || {}),
    el("div", { class: "src" }, el("div", { class: "p", text: src }), el("div", { class: "meta", text: srcMeta })),
    el("div", { class: "pipe" }, chips.map((c) => el("span", { class: "f", text: c }))),
    el("div", { class: "dst" }, dst instanceof Node ? dst : el("div", { class: "p", text: dst }), el("div", { class: "meta", text: dstMeta })),
    el("div", { class: "st" }, state));
}

function srcMeta(d) {
  return [plural(d.file_count, "file"), fmtBytes(d.total_size)].join(", ");
}
/* The file name filter in a short form: [0-9][0-9] becomes <2 digits>, and the escape marks go away. */
function readableGlob(glob) {
  if (!glob) return "";
  let text = glob.replace(/(\[0-9\])+/g, (m) => `<${m.length / 5} digit${m.length === 5 ? "" : "s"}>`)
    .replace(/\[[ \\._-]+\]/g, "<separator>");
  const groups = text.match(/\{[^{}]*\}/g) || [];
  if (groups.length === 1) {
    const parts = groups[0].slice(1, -1).split(/(?<!\\),/);
    if (parts.length <= 4) text = parts.map((part) => text.replace(groups[0], part)).join(" or ");
  }
  return text.replace(/\\(.)/g, "$1");
}

async function renderDiscover() {
  let data;
  try { data = await api("GET", `/api/ingestions/${S.name}/scan`); } catch (error) {
    return show(track("Discover"), errorNote(error), el("a", { class: "btn", href: backToSource(), text: "Back to Source" }));
  }
  // The scan knows whether it is a new scan of an ingestion that exists, also after a reload of the page.
  S.editing = Boolean(data.editing);
  if (S.editing) S.folder = data.folder;
  if (data.state === "running") {
    show(track("Discover"), pageTop("Scanning the folder", el("span", {}, el("span", { class: "mono", text: data.folder }), ` ${plural(data.listed, "file")} listed.`)),
      el("div", { class: "panel pad" }, el("div", { class: "bar busy" }, el("i"))));
    return later(renderDiscover, 1500);
  }
  if (data.state === "failed") {
    return show(track("Discover"), pageTop("The scan stopped", data.folder), errorNote(new Error(data.error)), el("a", { class: "btn", href: backToSource(), text: "Back to Source" }));
  }
  const r = data.result;
  const ds = r.datasets;
  const ready = ds.filter((d) => d.state === "ready");
  const check = ds.filter((d) => d.state === "check");
  const dLane = (d) => lane(d.state, d.rel_folder || r.root, srcMeta(d), d.chips,
    "bronze." + d.table, d.format === "text" ? "one text column" : plural(d.columns.length, "column"),
    d.state === "ready" ? badge("Ready", "ready") : badge("Check", "check"));
  const inv = r.inventory.map((i) => lane(i.severity, i.rel_folder + (i.file_count === 1 ? i.example : ""),
    i.kind === "delta" ? "Delta table folder" : plural(i.file_count, "file"), [i.chip], i.message, "",
    i.severity === "block" ? badge("Not supported", "block") : badge("Skipped", "skip")));
  const group = (title, sub, lanes) => lanes.length ? el("section", { class: "group" }, el("div", { class: "ghead" }, el("h2", { text: title }), el("span", { class: "small muted", text: sub })), lanes) : null;
  const rescan = async () => {
    // A new ingestion scans the same ticked items again; an ingestion that exists reads its whole folder.
    // The scan status tells which kind of scan it was, also after a reload of the page.
    const body = data.editing ? { folder: data.folder, editing: true } : { folder: data.folder, editing: false, selection: data.selection || [] };
    try { await api("POST", `/api/ingestions/${S.name}/scan`, body); renderDiscover(); } catch (error) { toastError(error); }
  };
  show(track("Discover"),
    pageTop(`We found ${plural(ds.length, "table")} in your folder`,
      el("span", {}, el("span", { class: "mono", text: r.root }), `, ${plural(r.file_count, "file")}, ${fmtBytes(r.total_size)}. The scan read samples only, in ${r.seconds} seconds. No AI was used.`),
      [el("button", { class: "btn", text: "Scan again", onclick: rescan }), el("button", { class: "btn go", text: "Continue to Map", disabled: !ds.length, onclick: () => { location.hash = `#/new/${S.name}/map`; } })]),
    el("div", { class: "panel pad", style: "display:flex;flex-direction:column;gap:14px" },
      el("div", { class: "triage", role: "img", "aria-label": `${r.counts.ready} ready, ${r.counts.check} to check, ${r.counts.not_processed} not processed` },
        el("i", { style: `flex:${r.counts.ready};background:var(--lagoon)` }), el("i", { style: `flex:${r.counts.check};background:var(--mari)` }), el("i", { style: `flex:${r.counts.not_processed};background:#AAB7C0` })),
      el("div", { class: "legend" }, el("span", {}, el("b", { text: String(r.counts.ready) }), "ready to load"), el("span", {}, el("b", { text: String(r.counts.check) }), "need your check"), el("span", {}, el("b", { text: String(r.counts.not_processed) }), "not processed"))),
    group("Ready to load", "Format, options and columns are certain", ready.map(dLane)),
    group("Need your check", "Ingest Studio is not sure. You confirm in Map", check.map(dLane)),
    group("Not processed", "Listed in the file inventory, not loaded", inv),
    !ds.length && !inv.length ? el("div", { class: "panel empty", text: "The folder has no files." }) : null);
}

function stateBadge(t) {
  if (t.state === "excluded") return badge("Left out", "skip");
  if (t.state === "ready") return badge("Ready", "ready");
  return badge(`${t.open_reasons.length} to confirm`, "check");
}

async function patchTable(id, changes) {
  try {
    const draft = await api("PATCH", `/api/ingestions/${S.name}/draft/tables/${id}`, { changes });
    drawMap(draft);
  } catch (error) { toastError(error); }
}

async function renderMap() {
  let draft;
  try { draft = await api("GET", `/api/ingestions/${S.name}/draft`); } catch (error) {
    return show(track("Map"), errorNote(error), el("a", { class: "btn", href: backToSource(), text: "Back to Source" }));
  }
  drawMap(draft);
}

function drawMap(draft) {
  S.draft = draft;
  const lanes = draft.tables.map((t) => {
    const open = S.openLane === t.dataset_id;
    const nameField = el("div", { style: "display:flex;align-items:center;gap:4px" },
      el("span", { class: "mono muted", text: draft.bronze_schema + "." }),
      el("input", { class: "tname", type: "text", value: t.table, "aria-label": "Table name", disabled: t.loaded, title: t.loaded ? "A loaded table keeps its name." : null, onclick: (e) => e.stopPropagation(),
        onchange: (e) => patchTable(t.dataset_id, { table: e.target.value.trim() }) }));
    const clusterText = t.clustering.mode === "auto" ? "clustering automatic" : t.clustering.mode === "columns" ? "cluster by " + t.clustering.columns.join(", ") : "no clustering";
    const node = lane(t.state === "excluded" ? "excluded" : t.state, t.rel_folder, srcMeta(t), t.chips, nameField, clusterText, stateBadge(t),
      { onclick: () => { S.openLane = open ? null : t.dataset_id; drawMap(S.draft); }, role: "button", tabindex: "0", "aria-expanded": open ? "true" : "false", onkeydown: keyActivate });
    node.classList.add("clickable");
    if (open) { node.classList.add("open"); node.append(laneDetail(t)); }
    return node;
  });
  const continueBtn = el("button", { class: "btn go", text: "Continue to Review", disabled: !draft.ready, onclick: () => { location.hash = `#/new/${S.name}/review`; } });
  const waiting = draft.tables.filter((t) => t.include && t.state === "check");
  const why = draft.ready ? null : waiting.length
    ? el("button", { class: "reason", text: `${plural(waiting.length, "table")} to confirm`, onclick: () => { S.openLane = waiting[0].dataset_id; drawMap(S.draft); const node = document.querySelector(".lane.open"); if (node) node.scrollIntoView({ block: "start" }); } })
    : el("span", { class: "small", style: "color:var(--mari-tx)", text: draft.included ? "Check the table names." : "Include at least one table." });
  const left = el("div", {}, lanes);
  show(track("Map"),
    pageTop("Name your tables", el("span", {}, `${plural(draft.included, "table")} will load into `, el("span", { class: "mono", text: `${draft.catalog}.${draft.bronze_schema}` }), ". Open a table to change its options."),
      [why, el("button", { class: "btn", text: "Back", onclick: () => { location.hash = `#/new/${S.name}/discover`; } }), continueBtn]),
    draft.ai ? el("div", { class: "split wide" }, left, assistant(draft)) : left);
}

function laneDetail(t) {
  const stop = (e) => e.stopPropagation();
  const detail = el("div", { class: "detail", onclick: stop, onkeydown: stop });
  const opt = t.options;
  const fields = [];
  fields.push(el("label", { class: "field" }, "Include in this ingestion",
    el("select", { disabled: t.loaded, onchange: (e) => patchTable(t.dataset_id, { include: e.target.value === "yes" }) },
      el("option", { value: "yes", selected: t.include, text: "Yes" }), el("option", { value: "no", selected: !t.include, text: "No, leave it out" })),
    t.loaded ? el("span", { class: "hint", text: "This table is loaded. It stays in the ingestion and keeps its name." }) : null));
  if (["csv", "json", "xml", "excel"].includes(t.format)) {
    fields.push(el("label", { class: "field" }, "Column types",
      el("select", { onchange: (e) => patchTable(t.dataset_id, { infer_types: e.target.value === "infer" }) },
        el("option", { value: "text", selected: !t.infer_types, text: "Keep values as text" }), el("option", { value: "infer", selected: t.infer_types, text: "Infer column types" }))));
  }
  if (["csv", "json", "xml", "text"].includes(t.format)) {
    fields.push(el("label", { class: "field" }, "Encoding",
      el("input", { type: "text", value: opt.encoding || "UTF-8", onchange: (e) => patchTable(t.dataset_id, { option: { key: "encoding", value: e.target.value.trim() } }) }),
      t.encoding !== "UTF-8" ? el("span", { class: "hint", text: `Found ${t.encoding}. Check the sample rows.` }) : null));
  }
  if (t.format === "csv") {
    fields.push(el("label", { class: "field" }, "Delimiter",
      el("select", { onchange: (e) => patchTable(t.dataset_id, { option: { key: "sep", value: e.target.value } }) },
        DELIMS.map(([v, label]) => el("option", { value: v, selected: opt.sep === v, text: label })))));
    fields.push(el("label", { class: "field" }, "First line",
      el("select", { onchange: (e) => patchTable(t.dataset_id, { option: { key: "header", value: e.target.value } }) },
        el("option", { value: "true", selected: opt.header === "true", text: "Header" }), el("option", { value: "false", selected: opt.header !== "true", text: "Data" }))));
  }
  if (t.format === "csv") {
    fields.push(el("label", { class: "field" }, "Bad rows",
      el("select", { onchange: (e) => patchTable(t.dataset_id, { bad_rows: e.target.value }) },
        el("option", { value: "keep", selected: t.bad_rows !== "drop", text: "Keep in bronze" }), el("option", { value: "drop", selected: t.bad_rows === "drop", text: "Drop" })),
      el("span", { class: "small muted", text: t.bad_rows === "drop" ? "Rows with another number of fields do not load." : "Rows with another number of fields still load. Check them in bronze." })));
  }
  if (t.format === "xml") {
    fields.push(el("label", { class: "field" }, "Row element",
      el("input", { type: "text", value: opt.rowTag || "", "aria-describedby": "rowtag-help", onchange: (e) => patchTable(t.dataset_id, { option: { key: "rowTag", value: e.target.value.trim() } }) }),
      el("span", { id: "rowtag-help", class: "small muted", text: "The XML tag that holds one row. Example: station in <stations><station>...</station></stations>." })));
  }
  const clusterSel = el("select", { onchange: (e) => {
    const mode = e.target.value;
    if (mode === "columns") { S.clusterPick = t.dataset_id; drawMap(S.draft); } else patchTable(t.dataset_id, { clustering: { mode, columns: [] } });
  } }, el("option", { value: "none", selected: t.clustering.mode === "none", text: "None" }),
    el("option", { value: "auto", selected: t.clustering.mode === "auto", text: "Automatic" }),
    el("option", { value: "columns", selected: t.clustering.mode === "columns" || S.clusterPick === t.dataset_id, text: "Columns" }));
  fields.push(el("label", { class: "field" }, "Clustering", clusterSel));
  detail.append(...fields);
  if ((t.clustering.mode === "columns" || S.clusterPick === t.dataset_id) && t.columns.length) {
    const chosen = new Set(t.clustering.columns);
    detail.append(el("div", { class: "field wide" }, "Clustering columns (up to 4)",
      el("div", { style: "display:flex;flex-wrap:wrap;gap:8px 16px" }, t.columns.map((c) => el("label", { class: "small", style: "display:flex;gap:6px;align-items:center;color:var(--ink)" },
        el("input", { type: "checkbox", checked: chosen.has(c), onchange: (e) => { if (e.target.checked) chosen.add(c); else chosen.delete(c); } }), el("span", { class: "mono", text: c })))),
      el("div", {}, el("button", { class: "btn sm", text: "Save clustering", onclick: () => { S.clusterPick = null; patchTable(t.dataset_id, { clustering: { mode: "columns", columns: Array.from(chosen) } }); } }))));
  }
  detail.append(el("label", { class: "field wide" }, "Description",
    el("input", { type: "text", value: t.description, maxlength: "500", placeholder: "What this table holds", onchange: (e) => patchTable(t.dataset_id, { description: e.target.value }) })));
  const sample = el("div", { class: "wide" }, el("div", { class: "small muted", text: "Reading sample rows" }));
  detail.append(sample);
  api("GET", `/api/ingestions/${S.name}/draft/tables/${t.dataset_id}/sample`).then((s) => {
    const head = s.head ? el("div", { class: "field", style: "margin-top:10px" }, "First lines of the file", el("pre", { class: "code", style: "max-height:160px", text: s.head })) : null;
    if (!s.rows.length) { fill(sample, el("div", { class: "small muted", text: s.note || "No sample rows to show." }), head); return; }
    const flagged = new Set(t.infer_types ? t.leading_zero_columns : []);
    fill(sample, el("div", { class: "table-wrap" }, el("table", { class: "mini" },
      el("thead", {}, el("tr", {}, s.columns.map((c) => el("th", { text: c })))),
      el("tbody", {}, s.rows.map((row) => el("tr", {}, s.columns.map((c, i) => el("td", { class: flagged.has(c) ? "flag" : null, title: row[i] || "", text: row[i] === undefined ? "" : row[i] }))))))),
      el("div", { class: "small muted", style: "margin-top:8px", text: "Sample rows read with the options above. Spark reads the full files at load time." }), head);
  }).catch((error) => fill(sample, errorNote(error)));
  const confirmed = new Set(t.confirmed);
  if (t.all_reasons.length) {
    detail.append(el("div", { class: "wide", style: "display:flex;flex-direction:column;gap:8px" }, t.all_reasons.map((r) =>
      el("label", { class: "confirm" + (confirmed.has(r.code) ? " ok" : "") },
        el("input", { type: "checkbox", checked: confirmed.has(r.code), onchange: (e) => patchTable(t.dataset_id, { confirm: { code: r.code, confirmed: e.target.checked } }) }),
        el("span", { text: r.text + (confirmed.has(r.code) ? " Confirmed." : " Tick to confirm.") })))));
  }
  if (t.notes.length) detail.append(el("div", { class: "wide note" }, t.notes.map((n) => el("div", { text: n }))));
  if (t.glob) {
    detail.append(el("details", { class: "wide small" }, el("summary", { class: "muted", style: "cursor:pointer", text: "Advanced" }),
      el("div", { style: "margin-top:8px" }, el("span", { class: "muted", text: "Files that this table reads: " }), el("span", { class: "mono", text: readableGlob(t.glob) })),
      el("div", { class: "muted", style: "margin-top:4px" }, "Filter: ", el("span", { class: "mono", style: "overflow-wrap:anywhere", text: t.glob }))));
  }
  return detail;
}

function assistant(draft) {
  const box = el("div", { class: "assist" });
  const input = el("textarea", { placeholder: "For example: start the HR tables with hr_ and cluster the journal by posting date", maxlength: "1000" });
  const out = el("div");
  const showResult = () => {
    const r = S.aiResult;
    if (!r) { fill(out, ); return; }
    fill(out, 
      r.changes.length ? el("div", { class: "diff" }, r.changes.map((c) => el("div", { class: "chg" },
        el("span", { class: "small muted" }, `${c.op === "rename" ? "Rename" : c.op === "describe" ? "Description of" : c.op === "cluster" ? "Clustering of" : "Include"} ${c.table}, was `, el("span", { class: "old", text: c.old || "empty" })),
        el("span", { class: "mono new", text: c.new })))) : el("div", { class: "small muted", text: "The AI proposed no usable change." }),
      r.dropped.length ? el("div", { class: "note warn", style: "margin-top:10px" }, el("b", { text: "Dropped changes" }), r.dropped.map((d) => el("div", { class: "small", text: d.reason }))) : null,
      r.changes.length ? el("div", { style: "display:flex;gap:10px;margin-top:12px" },
        el("button", { class: "btn sm go", text: `Apply ${plural(r.changes.length, "change")}`, onclick: async () => {
          try { const d = await api("POST", `/api/ingestions/${S.name}/ai/apply`, { changes: r.changes }); S.aiResult = null; drawMap(d); toast("Changes applied."); } catch (error) { toastError(error); }
        } }),
        el("button", { class: "btn sm", text: "Discard", onclick: () => { S.aiResult = null; showResult(); } })) : null);
  };
  const run = async (path, body) => {
    fill(out, el("div", { class: "bar busy" }, el("i")));
    try { S.aiResult = await api("POST", path, body); showResult(); } catch (error) { fill(out, errorNote(error)); }
  };
  box.append(
    el("div", { style: "display:flex;justify-content:space-between;align-items:center" }, el("h2", { text: "Assistant" }), badge("AI", "ai")),
    el("div", { class: "small muted", text: "Ask for a change in plain English. Ingest Studio checks each change before you apply it. AI does not see data values." }),
    input,
    el("div", { style: "display:flex;gap:10px;flex-wrap:wrap" },
      el("button", { class: "btn sm ai", text: "Ask", onclick: () => run(`/api/ingestions/${S.name}/ai/request`, { text: input.value }) }),
      el("button", { class: "btn sm ai", text: "Suggest names and descriptions", onclick: () => run(`/api/ingestions/${S.name}/ai/suggest`) })),
    out);
  showResult();
  return box;
}

async function renderReview() {
  let r;
  try { r = await api("GET", `/api/ingestions/${S.name}/review`); } catch (error) {
    return show(track("Review"), errorNote(error), el("a", { class: "btn", href: `#/new/${S.name}/map`, text: "Back to Map" }));
  }
  const code = el("pre", { class: "code", hidden: true, text: r.onboarding });
  const mode = el("select", {}, el("option", { value: "none", selected: r.schedule.mode === "none", text: "No schedule" }), el("option", { value: "daily", selected: r.schedule.mode === "daily", text: "Every day" }));
  const time = el("input", { type: "time", value: r.schedule.time });
  const timeField = el("label", { class: "field", hidden: r.schedule.mode !== "daily" }, `Time (${S.settings.settings.warehouse.time_zone})`, time);
  const saveSchedule = async () => {
    timeField.hidden = mode.value !== "daily";
    try { await api("POST", `/api/ingestions/${S.name}/draft/schedule`, { mode: mode.value, time: time.value }); toast("Schedule saved."); } catch (error) { toastError(error); }
  };
  mode.addEventListener("change", saveSchedule); time.addEventListener("change", saveSchedule);
  const loadBtn = el("button", { class: "btn go", text: "Load to bronze", disabled: !r.passed });
  let starting = false;
  const load = async () => {
    if (starting) return; // one load only: more clicks have no effect
    starting = true; loadBtn.disabled = true; loadBtn.textContent = "Starting...";
    try { await api("POST", `/api/ingestions/${S.name}/load`); location.hash = `#/new/${S.name}/run`; }
    catch (error) { toastError(error); starting = false; loadBtn.disabled = false; loadBtn.textContent = "Load to bronze"; }
  };
  loadBtn.addEventListener("click", load);
  show(track("Review"),
    pageTop(r.sentence, "Check the plan. The load writes the onboarding file, runs the sdp-meta onboarding job and starts the pipeline.",
      [el("button", { class: "btn", text: "Back", onclick: () => { location.hash = `#/new/${S.name}/map`; } }), loadBtn]),
    r.reload.length ? el("div", { class: "note warn" }, el("b", { text: "Reload in full. " }), `The options of these loaded tables changed, so the load reloads them: ${r.reload.join(", ")}.`) : null,
    el("div", { class: "split" },
      el("div", { class: "panel pad" }, el("h2", { text: "Checks", style: "margin-bottom:12px" }),
        el("div", { class: "steps-done" }, r.checks.map((c) => el("div", {}, el("span", {}, c.text, c.detail ? el("span", { class: "small muted", text: ` (${c.detail})` }) : null), c.passed ? badge("Passed", "ready") : badge("Failed", "block"))))),
      el("div", { style: "display:flex;flex-direction:column;gap:18px" },
        el("div", { class: "panel pad" }, el("h2", { text: "Schedule", style: "margin-bottom:12px" }), el("div", { class: "grid2" }, el("label", { class: "field" }, "Runs", mode), timeField)),
        el("div", { class: "panel pad" }, el("div", { style: "display:flex;justify-content:space-between;align-items:center;margin-bottom:12px" }, el("h2", { text: "Onboarding file" }),
          el("button", { class: "btn sm", text: "Show the file", onclick: (e) => { code.hidden = !code.hidden; e.target.textContent = code.hidden ? "Show the file" : "Hide the file"; } })),
          code, el("div", { class: "small muted", style: "margin-top:10px", text: "Written by Ingest Studio from your choices. Not written by AI." })))));
}

async function renderRun() {
  let r;
  try { r = await api("GET", `/api/ingestions/${S.name}/run`); } catch (error) { return show(track("Run"), errorNote(error)); }
  const task = r.task;
  const finished = ["COMPLETED", "FAILED", "CANCELED"].includes(r.update_state);
  const rows = r.tables.map((t) => el("div", { class: "loadrow" },
    el("span", { class: "mono", style: "font-weight:500;overflow-wrap:anywhere", text: "bronze." + t.table }),
    el("div", { class: "bar" + (t.state === "Loading" || (t.state === "Waiting" && task && task.state === "done" && !finished) ? " busy" : "") }, el("i", { style: ["Loaded", "Done"].includes(t.state) ? "width:100%" : ["Waiting", "Not in this run"].includes(t.state) ? "width:0" : "" })),
    el("span", { class: "small muted", text: t.rows ? plural(t.rows, "row") : (t.state === "Waiting" ? "waiting" : "") }),
    el("span", { style: "justify-self:end" }, badge(t.state, ["Loaded", "Done"].includes(t.state) ? "ready" : t.state === "Failed" ? "block" : ["Stopped", "Not in this run"].includes(t.state) ? "skip" : "run"))));
  const stepLink = { specs: "Open the job run", pipeline: "Open the pipeline", run: "Open the pipeline update" };
  const steps = task ? task.steps.map((s) => el("div", {}, el("span", { style: "display:flex;flex-direction:column;gap:2px" }, el("span", { text: s.text }), ext(s.url, stepLink[s.code] || "Open")),
    s.state === "done" ? badge("Done", "ready") : s.state === "failed" ? badge("Failed", "block") : badge("Running", "run"))) : [];
  const stop = async () => { if (await ask("Stop the run?", "The pipeline stops. Tables keep the rows that are loaded.", "Stop")) { try { await api("POST", `/api/ingestions/${S.name}/stop`); toast("Stop requested."); } catch (error) { toastError(error); } } };
  const loaded = r.tables.filter((t) => ["Loaded", "Done"].includes(t.state)).length;
  show(track("Run"),
    pageTop(`Loading ${plural(r.tables.length, "table")} into bronze`,
      el("span", {}, "Pipeline ", el("span", { class: "mono", text: r.pipeline }), r.started ? ` started at ${fmtTime(r.started * 1000)}` : "", ". You can close this page. The run continues."),
      [ext(r.pipeline_url, "Open pipeline", "btn"),
        el("button", { class: "btn", text: "Stop", disabled: finished || !r.has_pipeline, onclick: stop })]),
    task && task.state === "failed" ? errorNote(Object.assign(new Error(task.error), { status: task.busy ? 409 : 400 })) : null,
    r.update_state === "COMPLETED" ? el("div", { class: "note" }, "The load is complete. ", el("a", { class: "link", href: `#/monitor/${S.name}`, text: "Open Monitor" })) : null,
    el("div", { class: "split wide", style: "grid-template-columns:minmax(0,1fr) 360px" },
      el("div", { class: "panel pad" }, el("div", { style: "display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;gap:10px" }, el("h2", { text: "Tables" }),
        el("span", { class: "small muted", text: `${loaded} of ${r.tables.length} loaded, ${fmtNum(r.tables.reduce((a, t) => a + t.rows, 0))} rows so far` })), rows),
      el("div", { class: "panel pad" }, el("h2", { text: "What ran before the load", style: "margin-bottom:12px" }), el("div", { class: "steps-done small" }, steps))));
  if (!finished && !(task && task.state === "failed")) later(renderRun, 5000);
}

/* Specs --------------------------------------------------------------------- */

async function renderSpecs() {
  const items = await api("GET", "/api/specs");
  if (!items.length) return show(pageTop("Specs", "Each ingestion has one onboarding file and one DataflowSpec table."), el("div", { class: "panel empty", text: "There are no ingestions yet." }));
  if (!S.specsSel || !items.find((i) => i.name === S.specsSel)) S.specsSel = items[0].name;
  const sel = items.find((i) => i.name === S.specsSel);
  const edit = () => { S.editing = true; S.name = sel.name; S.folder = sel.folder; S.openLane = null; location.hash = `#/new/${sel.name}/map`; };
  const facts = [["Landing folder", sel.folder], ["Tables", String(sel.tables)], ["DataflowSpec table", sel.spec_table], ["Onboarding file", sel.onboarding_path], ["Onboarding job ID", sel.job_id ? String(sel.job_id) : "Not made yet"], ["Pipeline ID", sel.pipeline_id || "Not made yet"]];
  show(pageTop("Specs", "Each ingestion has one onboarding file and one DataflowSpec table. Ingest Studio writes them from the plan."),
    el("div", { class: "split mon" },
      el("div", { class: "list" }, items.map((i) => el("button", { class: "item" + (i.name === S.specsSel ? " on" : ""), onclick: () => { S.specsSel = i.name; renderSpecs(); } },
        el("div", { class: "row1" }, el("span", { style: "font-weight:600;font-size:16px", text: i.name }), el("span", { class: "small muted", text: plural(i.tables, "table") })),
        el("div", { class: "mono muted", style: "margin-top:4px;overflow-wrap:anywhere", text: i.folder })))),
      el("div", { class: "panel pad", style: "display:flex;flex-direction:column;gap:16px" },
        el("div", { class: "top" }, el("h2", { style: "font-size:22px", text: sel.name }),
          el("div", { class: "actions" }, el("button", { class: "btn sm", text: "Edit tables", onclick: edit }),
            el("a", { class: "btn sm", href: `/api/ingestions/${sel.name}/onboarding.json`, download: `${sel.name}_onboarding.json`, text: "Download" }),
            ext(sel.job_url, "Open onboarding job", "btn sm"),
            ext(sel.pipeline_url, "Open pipeline", "btn sm"))),
        el("div", {}, facts.map(([k, v]) => el("div", { class: "tabrow", style: "grid-template-columns:200px minmax(0,1fr)" }, el("span", { class: "small muted", text: k }), el("span", { class: "mono", style: "overflow-wrap:anywhere", text: v })))),
        el("pre", { class: "code", text: sel.onboarding || "No onboarding file yet." }))));
}

/* Monitor ------------------------------------------------------------------- */

async function renderMonitor(name) {
  const items = await api("GET", "/api/monitor");
  if (!items.length) {
    return show(pageTop("Monitor", "One ingestion is one landing folder and one pipeline. Each run loads only the files that are new since the last run.",
      [el("a", { class: "btn go", href: "#/new", text: "New ingestion" })]), el("div", { class: "panel empty", text: "There are no ingestions yet. Start a new ingestion." }));
  }
  if (name) S.monitorSel = name;
  if (!S.monitorSel || !items.find((i) => i.name === S.monitorSel)) S.monitorSel = items[0].name;
  const list = el("div", { class: "list" }, el("div", { class: "small muted", style: "padding:0 4px", text: plural(items.length, "ingestion") }),
    items.map((i) => el("button", { class: "item" + (i.name === S.monitorSel ? " on" : ""), onclick: () => { S.openRun = null; S.runsShown = 10; S.explain = null; location.hash = `#/monitor/${i.name}`; } },
      el("div", { class: "row1" }, el("span", { style: "font-weight:600;font-size:16px", text: i.name }), badge(i.badge, i.badge_kind)),
      el("div", { class: "mono muted", style: "margin-top:4px;overflow-wrap:anywhere", text: i.folder.split("/").slice(5).join("/") || i.folder }))));
  const detail = el("div", { style: "display:flex;flex-direction:column;gap:18px" }, el("div", { class: "panel pad" }, el("div", { class: "bar busy" }, el("i"))));
  show(pageTop("Monitor", "One ingestion is one landing folder and one pipeline. Each run loads only the files that are new since the last run.",
    [el("a", { class: "btn go", href: "#/new", text: "New ingestion" })]), el("div", { class: "split mon" }, list, detail));
  let m;
  try { m = await api("GET", `/api/monitor/${S.monitorSel}`); } catch (error) { fill(detail, errorNote(error)); return; }
  drawMonitor(detail, m);
  if (m.badge === "Running") later(() => renderMonitor(S.monitorSel), 10000);
}

function drawMonitor(detail, m) {
  const run = async (body, title, text) => {
    if (title && !(await ask(title, text, "Reload"))) return;
    try {
      let answer = await api("POST", `/api/ingestions/${m.name}/run-now`, body);
      if (answer.needs_confirm) {
        if (!(await ask("Rows can be lost", answer.message, "Reload anyway"))) return;
        answer = await api("POST", `/api/ingestions/${m.name}/run-now`, { ...body, confirm_missing: true });
      }
      toast("The run has started."); later(() => renderMonitor(m.name), 3000);
    } catch (error) { toastError(error); }
  };
  const rescan = async () => {
    try { S.editing = true; S.name = m.name; S.folder = m.folder; await api("POST", `/api/ingestions/${m.name}/scan`, { folder: m.folder, editing: true }); location.hash = `#/new/${m.name}/discover`; } catch (error) { toastError(error); }
  };
  const head = el("div", { class: "panel pad" },
    el("div", { class: "top", style: "align-items:flex-start" },
      el("div", {}, el("h2", { style: "font-size:22px", text: m.name }), el("div", { class: "mono muted", style: "margin-top:4px;overflow-wrap:anywhere", text: m.folder }),
        el("div", { class: "small muted", style: "margin-top:2px" }, "Pipeline ", el("span", { class: "mono", text: m.pipeline }), `, ${m.schedule}`)),
      el("div", { class: "actions" },
        el("button", { class: "btn sm", text: "Reload all files", disabled: m.badge === "Running", onclick: () => run({ full_refresh: true }, "Reload all files?", "This empties all tables of this ingestion and reads all their files again.") }),
        el("button", { class: "btn sm go", text: "Run now", disabled: m.badge === "Running", onclick: () => run({ full_refresh: false }) }))),
    el("div", { class: "stats" },
      el("div", { class: "stat" }, el("span", { class: "small muted", text: "Files loaded" }), el("b", { text: m.files_known ? fmtNum(m.files_loaded) : "Not known" }),
        el("span", { class: "small muted", text: "In all runs of this ingestion" })),
      el("div", { class: "stat" }, el("span", { class: "small muted", text: "Rows in bronze" }), el("b", { text: fmtNum(m.rows_in_bronze) }),
        el("span", { class: "small muted", text: "In the bronze tables now" })),
      el("div", { class: "stat" }, el("span", { class: "small muted", text: "New files to load" }), el("b", { text: m.files_known ? fmtNum(m.new_files) : "Not known" }),
        el("span", { class: "small muted", text: "In the folder, not loaded yet. The next run loads them." }))));
  const warnings = [];
  m.subfolders.forEach((s) => warnings.push(el("div", { class: "note err", role: "alert" },
    el("b", { text: `The folder of ${s.table} has sub-folders. ` }),
    "Auto Loader also reads files in sub-folders, so their files can load two times. Move these folders out of the landing folder. Run now is blocked until then. A schedule still runs.",
    el("div", { class: "mono small", style: "margin-top:6px;overflow-wrap:anywhere", text: s.folders.join(", ") }))));
  m.problems.forEach((text) => warnings.push(el("div", { class: "note warn", text })));
  if (m.reload_pending.length) warnings.push(el("div", { class: "note err", role: "alert" },
    el("b", { text: "A full reload is waiting. " }),
    `The options of ${m.reload_pending.join(", ")} changed. Use Reload table for each of them. Run now and the schedule wait until then.`));
  if (m.unread_count) warnings.push(el("div", { class: "note", style: "display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap" },
    el("span", {}, `${plural(m.unread_count, "file")} in the table folders ${m.unread_count === 1 ? "is" : "are"} not read by any table: `,
      el("span", { class: "mono", style: "overflow-wrap:anywhere", text: m.unread_files.slice(0, 5).join(", ") })),
    el("button", { class: "btn sm", text: "Scan again", onclick: rescan })));
  if (m.changed_files.length) warnings.push(el("div", { class: "note warn" }, `${plural(m.changed_files.length, "changed file")} ${m.changed_files.length === 1 ? "is" : "are"} not loaded. Bronze only adds new files. Use Reload table to read all files of the table again.`,
    el("div", { class: "mono small", style: "margin-top:6px;overflow-wrap:anywhere" }, m.changed_files.slice(0, 5).map((p) => el("div", { text: p })))));
  if (m.new_folders.length) warnings.push(el("div", { class: "note", style: "display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap" },
    el("span", {}, "New folders found: ", el("span", { class: "mono", text: m.new_folders.slice(0, 5).join(", ") })), el("button", { class: "btn sm", text: "Scan again", onclick: rescan })));
  const runs = m.runs.slice(0, S.runsShown).map((r) => runRow(m, r));
  const runsPanel = el("div", { class: "panel pad" },
    el("div", { style: "display:flex;justify-content:space-between;align-items:baseline" }, el("h2", { text: "Runs" }), el("span", { class: "small muted", text: "Newest first" })),
    m.runs.length ? runs : el("div", { class: "empty", text: "No runs yet." }),
    m.runs.length > S.runsShown ? el("div", { style: "margin-top:12px" }, el("button", { class: "btn sm", text: "Show older runs", onclick: () => { S.runsShown += 10; drawMonitor(detail, m); } })) : null,
    el("div", { class: "note", style: "margin-top:14px" }, el("b", { text: "How runs work. " }), "Each run reads only the new files. Click a run to see each table: new rows for a table that had data, or a new table for its first load."));
  const tables = el("div", { class: "panel pad" }, el("h2", { text: "Tables" }),
    m.tables.map((t) => el("div", { class: "tabrow" },
      el("span", { class: "mono", style: "font-weight:500;overflow-wrap:anywhere", text: t.full_name.split(".").slice(1).join(".") }),
      el("span", { class: "small muted", text: t.files === null ? "files not known" : plural(t.files, "file") + (t.new ? `, ${t.new} new` : "") + (t.changed ? `, ${t.changed} changed` : "") }),
      el("span", { class: "small", style: "text-align:right", text: plural(t.rows, "row") }),
      el("span", { style: "justify-self:end" }, el("button", { class: t.reload_pending ? "btn sm go" : "btn sm", text: "Reload table", disabled: m.badge === "Running", onclick: () => run({ dataset_id: t.dataset_id }, `Reload ${t.table}?`, "This empties the table and reads all its files again.") })))),
    el("div", { class: "small muted", style: "margin-top:12px", text: "Reload empties a table and reads all its files again." }));
  fill(detail, head, ...warnings, runsPanel, tables);
}

function runRow(m, r) {
  const open = S.openRun === r.update_id;
  const kind = { Loaded: "ready", "Nothing new": "skip", Failed: "block", Running: "run", Stopped: "skip" }[r.state] || "skip";
  const row = el("button", { class: "runrow" + (open ? " open" : ""), "aria-expanded": open ? "true" : "false", onclick: () => { S.openRun = open ? null : r.update_id; S.explain = null; renderMonitor(m.name); } },
    el("span", { class: "muted", "aria-hidden": "true", text: open ? "\u2212" : "+" }), el("span", { style: "font-weight:600", text: `Run ${r.number}` }),
    el("span", { class: "small", text: fmtTime(r.started) }), el("span", { class: "small", text: r.totals.files === null ? "files not known" : plural(r.totals.files, "new file") }),
    el("span", { class: "small", text: `${fmtNum(r.totals.rows)} rows added` }), el("span", { style: "justify-self:end" }, badge(r.state, kind)));
  if (!open) return row;
  const explain = el("div");
  if (r.state === "Failed") {
    const load = async () => {
      fill(explain, el("div", { class: "bar busy" }, el("i")));
      try { S.explain = await api("POST", `/api/ingestions/${m.name}/explain`, { update_id: r.update_id }); drawExplain(explain, m); } catch (error) { fill(explain, errorNote(error)); }
    };
    explain.append(el("button", { class: "btn sm ai", text: "Explain", onclick: load }));
    if (S.explain) drawExplain(explain, m);
  }
  const lines = r.lines.map((l) => el("div", { class: "trow" },
    el("span", { class: "mono", style: "font-weight:500;overflow-wrap:anywhere", text: "bronze." + l.table }),
    el("span", {}, badge(l.type, l.type === "New table" ? "run" : l.type === "New rows" ? "ready" : l.type === "Reloaded" ? "check" : "skip")),
    el("span", { class: "small", text: l.files === null ? "not known" : plural(l.files, "file") }), el("span", { class: "small", style: "text-align:right", text: plural(l.rows, "row") })));
  return el("div", {}, row, el("div", { class: "rundetail" },
    el("div", { class: "trow small muted", style: "border-bottom:1px solid #D8E0E6" }, el("span", { text: "Table" }), el("span", { text: "Type" }), el("span", { text: "New files" }), el("span", { style: "text-align:right", text: "Rows added" })),
    lines.length ? lines : el("div", { class: "small muted", style: "padding:10px 0", text: r.state === "Running" ? "The run is not finished." : "No table had new data in this run." }),
    el("div", { class: "small", style: "margin-top:10px;display:flex;gap:22px;flex-wrap:wrap;align-items:center" },
      el("span", {}, el("b", { text: String(r.totals.new_tables) }), " new tables"),
      el("span", {}, el("b", { text: String(r.totals.tables_with_new_rows) }), " tables with new rows"),
      el("span", {}, el("b", { text: fmtNum(r.totals.rows) }), " rows added"),
      ext(r.url, "Open this run in the pipeline")),
    explain));
}

function drawExplain(node, m) {
  const x = S.explain;
  const parts = [el("div", { class: "note err", style: "margin-top:10px" }, el("b", { text: "Errors from the event log" }),
    x.errors.length ? x.errors.map((e) => el("div", { class: "mono small", style: "white-space:pre-wrap;margin-top:6px", text: e })) : el("div", { text: "No error lines found." }))];
  if (x.ai) {
    parts.push(el("div", { class: "diff", style: "margin-top:10px" }, badge("AI explanation", "ai"), el("div", { style: "margin-top:6px", text: x.ai.explanation }),
      x.ai.fix ? el("div", { style: "margin-top:8px" }, el("b", { text: "Fix. " }), `Set ${Object.entries(x.ai.fix.options).map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join(", ")} for ${x.ai.fix.table}, then reload this table only.`) : null,
      x.ai.dropped && x.ai.dropped.length ? el("div", { class: "small muted", style: "margin-top:6px" }, x.ai.dropped.map((d) => el("div", { text: `Dropped: ${d.reason}` }))) : null));
    if (x.ai.fix) {
      parts.push(el("div", { style: "display:flex;gap:10px;margin-top:10px" }, el("button", { class: "btn sm go", text: "Apply fix and reload", onclick: async () => {
        if (!(await ask("Apply the fix?", `The app changes the options of ${x.ai.fix.table}, loads the plan again and reloads this table.`, "Apply and reload"))) return;
        try { await api("POST", `/api/ingestions/${m.name}/fix`, { fix: x.ai.fix }); S.name = m.name; S.editing = true; S.folder = m.folder; location.hash = `#/new/${m.name}/run`; } catch (error) { toastError(error); }
      } })));
    }
  }
  fill(node, ...parts);
}

initMenu();
render();
