// inkdash web UI: Shared helpers, dialogs, the corner menu, tabs, status and the X4 preview.
// Plain scripts sharing one global scope, loaded in this order by index.html:
// core.js, dashboards.js, library.js, setup.js, boot.js.

const $ = s => document.querySelector(s);
const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));
const S = { status: null, settings: null, cur: null, saved: "", page: 0, timer: null, preview: null,
            art: { artworks: {}, collections: {} }, artCol: "", artSel: null, edit: null, side: [] };
const ACTIONS = [["previous", "◀ previous"], ["next", "▶ next"], ["hide", "discard"], ["review", "▶ next, then done"], ["random", "random"], ["", "nothing"]];

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText || `the server answered ${r.status}${r.status >= 502 ? " (it, or the proxy in front of it, timed out)" : ""}`;
    try { const j = await r.json(); msg = j.error || j.detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return r;
}
const json = (p, o) => api(p, o).then(r => r.json());
const send = (method, p, body) => json(p, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function short(s, n = 48) { s = String(s ?? ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; }
function ago(ts) { if (!ts) return "never"; const s = Date.now() / 1000 - ts;
  return s < 90 ? "just now" : s < 5400 ? Math.round(s / 60) + " min ago" : s < 129600 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " days ago"; }
function flash(el, text, kind) { if (!el) return; el.innerHTML = text ? `<span class="chip ${kind || "good"}">${esc(text)}</span>` : ""; if (text && kind !== "bad") setTimeout(() => el.innerHTML = "", 3000); }
const dash = id => S.status?.dashboards.find(d => d.id === id);
const dashName = id => dash(id)?.name || id;
const actionLabel = a => (ACTIONS.find(x => x[0] === a) || [0, a])[1];
async function setSlots(mut) {
  const slots = [...(S.settings.slots || [])]; while (slots.length < 4) slots.push(null);
  mut(slots);
  S.settings = (await send("PUT", "/api/settings", { ...S.settings, slots })).settings;
  await loadStatus();
}

// ------------------------------------------------------------------ dialogs (in the page: browsers can block their own)
function dialog({ title, body = "", ok = "OK", cancel = "Cancel", danger = false, input = null, choices = null, value = null }) {
  return new Promise(resolve => {
    $("#dlg-title").textContent = title;
    let html = body ? `<p class="muted">${esc(body)}</p>` : "";
    if (input !== null) html += `<input type="text" id="dlg-input" value="${esc(input)}">`;
    if (choices) html += `<div class="vlist">${choices.map(([v, l]) => `<label class="choice"><input type="radio" name="dlg-c" value="${esc(v)}" ${v === value ? "checked" : ""}> ${esc(l)}</label>`).join("")}</div>`;
    $("#dlg-body").innerHTML = html;
    $("#dlg-ok").textContent = ok; $("#dlg-ok").className = danger ? "primary danger-fill" : "primary";
    $("#dlg-cancel").hidden = cancel === null; $("#dlg-cancel").textContent = cancel || "";
    const done = v => { $("#dlg").classList.remove("open"); document.removeEventListener("keydown", key); resolve(v); };
    const val = () => input !== null ? $("#dlg-input").value : choices ? ($("input[name=dlg-c]:checked")?.value ?? null) : true;
    const key = e => { if (e.key === "Escape") done(input !== null || choices ? null : false); if (e.key === "Enter" && e.target.tagName !== "TEXTAREA") done(val()); };
    $("#dlg-ok").onclick = () => done(val());
    $("#dlg-cancel").onclick = () => done(input !== null || choices ? null : false);
    document.addEventListener("keydown", key);
    $("#dlg").classList.add("open");
    setTimeout(() => ($("#dlg-input") || $("#dlg-ok")).focus(), 30);
  });
}
const ask = (title, o = {}) => dialog({ title, ...o });
const askText = (title, value) => dialog({ title, input: value, ok: "Save" });
const choose = (title, body, choices, value, ok = "OK") => dialog({ title, body, choices, value, ok });
const tell = (title, body) => dialog({ title, body, cancel: null });

// ------------------------------------------------------------------ corner menu: refetch, theme, logs, about
$("#menu-btn").onclick = e => { e.stopPropagation(); $("#menu").hidden = !$("#menu").hidden; };
document.addEventListener("click", e => { if (!e.target.closest(".menu-wrap")) $("#menu").hidden = true; });
function applyTheme(t) {
  if (t === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.dataset.theme = t;
  $$("[data-theme-set]").forEach(b => b.classList.toggle("on", b.dataset.themeSet === t));
  $("#dd-theme-val").textContent = { auto: "Auto", light: "Light", dark: "Dark" }[t];
}
// submenus: a click opens one (and closes the other); on a computer hovering does too
$$(".dd-sub > button").forEach(b => b.onclick = e => {
  e.stopPropagation(); const sub = b.parentElement, open = !sub.classList.contains("open");
  $$(".dd-sub").forEach(x => x.classList.remove("open")); sub.classList.toggle("open", open);
});
$("#menu-btn").addEventListener("click", () => $$(".dd-sub").forEach(x => x.classList.remove("open")));
// 24- or 12-hour times, everywhere: this page and the X4 (a setting on the server)
const clock12 = () => String(S.settings?.clock) === "12";
function showClock() {
  $$("[data-clock-set]").forEach(b => b.classList.toggle("on", b.dataset.clockSet === (clock12() ? "12" : "24")));
  $("#dd-clock-val").textContent = clock12() ? "12-hour" : "24-hour";
}
function clockText(h, m = 0) {  // a time of day as the settings ask
  if (!clock12()) return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
  return `${h % 12 || 12}:${String(m).padStart(2, "0")}${h < 12 ? "am" : "pm"}`;
}
// "18:00", "6pm", "6:00 pm" -> "18:00" (every time typed in, whichever clock)
function parseTime(t) {
  const m = String(t).trim().toLowerCase().match(/^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$/);
  if (!m) return null;
  let h = +m[1]; const min = +(m[2] || 0);
  if (m[3]) { if (h < 1 || h > 12) return null; h = h % 12 + (m[3] === "pm" ? 12 : 0); }
  return h < 24 && min < 60 ? `${String(h).padStart(2, "0")}:${String(min).padStart(2, "0")}` : null;
}
// the "Sync at" box: times separated by commas (bad ones kept as typed, so the server says what's wrong)
const syncList = (v, keepBad) => (v || "").split(",").map(x => x.trim()).filter(Boolean).map(x => parseTime(x) || (keepBad ? x : null)).filter(Boolean);
const hmStr = s => { const [h, m] = String(s).split(":").map(Number); return isNaN(h) ? s : clockText(h, m || 0); };
const fmtTime = d => clockText(d.getHours(), d.getMinutes());
const fmtDayTime = d => d.toLocaleDateString([], { weekday: "short" }) + " " + fmtTime(d);
$$("[data-clock-set]").forEach(b => b.onclick = async e => {
  e.stopPropagation();
  try { S.settings = (await send("PUT", "/api/settings", { ...S.settings, clock: b.dataset.clockSet })).settings; } catch (err) { tell("Couldn't save", err.message); return; }
  showClock(); $("#menu").hidden = true;
  if ($("#s-syncs").value) $("#s-syncs").value = syncList($("#s-syncs").value).map(hmStr).join(", ");
  $("#s-syncs").placeholder = ["06:00", "12:00", "18:00"].map(hmStr).join(", ");
  await loadStatus(); if ($("#rot").classList.contains("active")) { renderDay(); renderRotations(); } refreshPreview(); setTimeout(loadSummary, 4000);
});
let theme = "auto"; try { theme = localStorage.getItem("inkdash-theme") || "auto"; } catch (e) {}
applyTheme(theme);
$$("[data-theme-set]").forEach(b => b.onclick = e => { e.stopPropagation(); applyTheme(b.dataset.themeSet); try { localStorage.setItem("inkdash-theme", b.dataset.themeSet); } catch (err) {} });
$$("[data-m]").forEach(b => b.onclick = async () => {
  $("#menu").hidden = true;
  if (b.dataset.m === "refetch") { await json("/api/refresh-data", { method: "POST" }); setTimeout(refreshPreview, 1500); }
  if (b.dataset.m === "backup") location.href = "/api/backup";
  if (b.dataset.m === "restore") $("#restore-file").click();
  if (b.dataset.m === "logs") openLogs();
  if (b.dataset.m === "about") openAbout();
});
async function loadLogs() {
  const t = await (await api(`/api/logs?lines=600&level=${$("#log-level").value}`)).text();
  const el = $("#log-text"); el.textContent = t || "Nothing logged yet.";
  if ($("#log-follow").checked) el.scrollTop = el.scrollHeight;
}
function openLogs() { $("#logs").classList.add("open"); loadLogs(); clearInterval(S.logTimer); S.logTimer = setInterval(() => $("#logs").classList.contains("open") ? loadLogs() : clearInterval(S.logTimer), 3000); }
$("#log-level").onchange = loadLogs;
$("#logs-close").onclick = () => $("#logs").classList.remove("open");
async function openAbout() {
  const a = await json("/api/about");
  $("#about-ver").textContent = `Version ${a.version}`;
  const rows = [["Server", a.version], ["X4 firmware", a.device_firmware || "not seen yet"], ["Firmware offered", a.firmware_offered || "none"],
    ["Dashboards", a.dashboards], ["Widgets", a.widgets], ["Config folder", a.config_dir], ["Python", a.python]];
  $("#about-table").innerHTML = rows.map(([k, v]) => `<tr><th>${k}</th><td>${esc(v)}</td></tr>`).join("");
  const repo = `https://github.com/${a.repo || "quantumicrowave/inkdash"}`;
  $("#about-repo").href = repo; $("#about-repo").textContent = repo.replace("https://", "");
  $("#about-changes").href = repo + "/blob/main/CHANGELOG.md";
  $("#about").classList.add("open");
}
$("#about-close").onclick = () => $("#about").classList.remove("open");

// ------------------------------------------------------------------ tabs
$$("#tabs button").forEach(b => b.onclick = () => openTab(b.dataset.tab));
function openTab(t) {
  $$("#tabs button").forEach(x => x.classList.toggle("active", x.dataset.tab === t));
  $$(".tab").forEach(x => x.classList.toggle("active", x.id === t));
  ({ dashboards: renderDashboards, art: openArt, hl: openHighlights, photos: openPhotos, rot: openRotations, x4tab: loadDevice, conn: openConnections })[t]?.();
}
function showTab(t) {
  $$("#tabs button").forEach(x => x.classList.toggle("active", x.dataset.tab === t));
  $$(".tab").forEach(x => x.classList.toggle("active", x.id === t));
}

// ------------------------------------------------------------------ status
async function loadStatus() {
  const s = await json("/api/status");
  S.status = s;
  showClock();
  const errs = [s.config_error, ...Object.entries(s.dashboard_errors || {}).map(([k, v]) => `${k}: ${v}`)].filter(Boolean);
  const cc = $("#chip-config");
  cc.textContent = errs.length ? `${errs.length} config error${errs.length > 1 ? "s" : ""}` : "config ok";
  cc.className = "chip " + (errs.length ? "bad" : "good"); cc.title = errs.join("\n");
  const d = s.device || {};
  // 1.8+ syncs every few hours: say when it comes back, so "seen 2 h ago" doesn't look like a fault
  const next = d.next_wake && d.next_wake * 1000 > Date.now()
    ? ` · next<span class="wide-only"> sync</span> ${fmtTime(new Date(d.next_wake * 1000))}` : "";
  // green: synced and on schedule; amber: a sync is overdue; red: the battery ran out
  const overdue = d.last_seen && d.next_wake && Date.now() / 1000 > d.next_wake + 1800;
  const wc = d.wake_check || {}, trouble = wc.missed > 0 || (wc.restarts || []).length > 0;
  $("#chip-device").className = "chip " + (d.battery_empty ? "bad" : overdue || trouble ? "warn" : d.last_seen ? "good" : "");
  $("#chip-device").innerHTML = d.battery_empty ? `X4: battery empty since ${ago(d.battery_empty)}, charge it`
    : "X4: " + (d.last_seen ? `synced ${ago(d.last_seen)}${next}<span class="wide-only"> · fw ${esc(d.fw || "")}</span>` + (d.battery !== undefined ? ` · ${d.battery}%` : "") : "never seen");
  $("#chip-device").title = trouble ? wakeText(wc) : "Changes you make here reach the X4 at its next sync, or at once with Sync now in its menu.";
  if (trouble && !d.battery_empty) $("#chip-device").innerHTML += ` · <b>${wc.missed ? `missed ${wc.missed} wake${wc.missed === 1 ? "" : "s"}` : "restarted"}</b>`;
  const ns = s.now_showing || {}, sh = $("#chip-showing");
  sh.hidden = !ns.dashboard;
  if (ns.dashboard) sh.innerHTML = `showing ${esc(dashName(ns.dashboard))}<span class="wide-only">` + (ns.manual ? " (button)" : ns.timeline ? " (timeline)" : "") + "</span>";
  layoutX4();
}

// ------------------------------------------------------------------ what the X4 keeps
const mb = b => b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(b >= 1e8 ? 0 : 1) + " MB" : Math.max(1, Math.round(b / 1e3)) + " KB";
async function loadSummary() {
  try { S.summary = await json("/api/sync/summary"); } catch (e) { return; }
  const s = S.summary, el = $("#x4-store");
  if (s.building) {
    el.textContent = s.total ? `Preparing frames for the X4: ${s.done} of ${s.total}…` : "Working out what the X4 keeps…";
    setTimeout(loadSummary, 5000); return;
  }
  el.innerHTML = `On the X4: <b>${s.frames} frame${s.frames === 1 ? "" : "s"}</b>, ${mb(s.bytes)} · ${mb(s.download)} to download from scratch`;
  if (S.cur && !$("#dash-pane").hidden) renderScreens(dash(S.cur));
}
function renderScreens(d) {
  if (!d) return;
  const per = (S.summary?.dashboards || []).find(x => x.id === d.id);
  const n = per ? per.screens : (S.preview?.id === d.id ? S.pages : 0) || 1;
  const ahead = per?.ahead ? ` · ${per.ahead} drawn ahead` : "";
  const why = !per?.ahead ? "" : (d.widgets || []).includes("weather")
    ? `<div class="help">Drawn ahead: the forecast every two hours until after the next sync, swapped in by the X4 without WiFi.</div>`
    : `<div class="help">Drawn ahead: these screens for after midnight, swapped in by the X4 without WiFi.</div>`;
  $("#pane-screens").innerHTML = `<span class="screens">${n} screen${n === 1 ? "" : "s"}${ahead}${per ? ` · ${mb(per.bytes)} on the X4` : " · not on the X4 yet"}</span>${why}`;
}

// ------------------------------------------------------------------ X4 + preview
function layoutX4() {
  const o = S.settings?.device?.orientation || "landscape";
  $("#x4").className = "x4" + (o.startsWith("portrait") ? " portrait" : "") + (o.includes("flipped") ? " flipped" : "");
  $$("[data-front]").forEach(b => {
    const i = +b.dataset.front, id = S.status?.slots?.[i];
    b.title = `Button ${i + 1}: ` + (id ? dashName(id) : "nothing");
  });
}
// The mockup's front buttons only change what the preview shows, like pressing them on the
// X4; the Button 1-4 tabs above the settings change both.
$$("[data-front]").forEach(b => b.onclick = () => {
  const id = S.status?.slots?.[+b.dataset.front];
  $$("[data-front]").forEach(x => x.classList.toggle("cur", x === b));
  if (id) setPreview({ id }); else setPreview(null, +b.dataset.front);
});
function previewScale(w, h) {
  const portrait = h > w, narrow = window.innerWidth <= 1100;
  const maxW = narrow ? window.innerWidth - 120 : window.innerWidth * 0.62 - 140;
  return portrait ? Math.min(1, (window.innerHeight - 250) / 800, maxW / 480) : Math.min(1, maxW / 800, (window.innerHeight - 230) / 480);
}
// p: what to preview (null: an empty screen); slot: the front button that shows it, when empty
function setPreview(p, slot, page = 0) {
  S.preview = p; S.page = page;
  $$("[data-front]").forEach(x => x.classList.toggle("cur", p ? S.status?.slots?.[+x.dataset.front] === p.id : +x.dataset.front === slot));
  if (p) { refreshPreview(); return; }
  // an empty screen, at the panel's shape for the current orientation
  const portrait = (S.settings?.device?.orientation || "landscape").startsWith("portrait");
  const [w, h] = portrait ? [480, 800] : [800, 480];
  const cv = document.createElement("canvas"); cv.width = w; cv.height = h;
  const g = cv.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, w, h);
  g.fillStyle = "#9a978f"; g.font = "22px system-ui, sans-serif"; g.textAlign = "center"; g.fillText("Nothing on this button", w / 2, h / 2);
  const img = $("#preview"); img.src = cv.toDataURL(); img.style.width = w * previewScale(w, h) + "px";
  $("#boxes").innerHTML = ""; $("#preview-title").textContent = "Empty button"; $("#side-legend").textContent = ""; $("#pv-screen").textContent = "";
}
// Only the newest request draws: quick clicks used to swap the picture while the browser was
// still decoding the one before ("Invalid image request").
async function refreshPreview() {
  const p = S.preview; if (!p) return;
  const gen = S.pvGen = (S.pvGen || 0) + 1;
  const scr = $("#screen"); scr.classList.add("loading");
  try {
    const dirty = !p.text && S.cur === p.id && $("#ed-yaml").value && $("#ed-yaml").value !== S.saved;
    const q = `page=${S.page}` + (S.pvBW ? "&bw=1" : "") + (S.pvSide ? "&side=1" : "");
    const r = p.text || dirty ? await api(`/api/preview.png?${q}`, { method: "POST", body: p.text || $("#ed-yaml").value })
                              : await api(`/api/preview/${p.id}.png?${q}`);
    const fresh = new Image();
    fresh.src = URL.createObjectURL(await r.blob()); await fresh.decode();
    if (gen !== S.pvGen) return;  // a newer one is on its way
    const img = $("#preview");
    if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
    img.src = fresh.src;
    const scale = previewScale(fresh.naturalWidth, fresh.naturalHeight);
    img.style.width = fresh.naturalWidth * scale + "px"; img.classList.toggle("native", scale >= 1);
    $("#preview-title").textContent = p.text ? (p.draft ? `${p.name} (unsaved)` : `Template: ${p.name}`) : (dashName(p.id) || "") + (dirty ? " (unsaved)" : "");
    S.side = (r.headers.get("X-Side") || "").split(","); if (!S.side.some(Boolean)) S.side = [];
    S.sideHelp = decodeURIComponent(r.headers.get("X-Side-Help") || "");
    const pages = +(r.headers.get("X-Page-Count") || 0), at = +(r.headers.get("X-Page") || 0);
    S.pages = pages;
    $("#pv-screen").textContent = (pages || 1) > 1 ? `Screen ${at + 1} of ${pages}` : "One screen";
    $("#side-legend").textContent = S.side.length ? `side buttons: ${actionLabel(S.side[0])} · ${actionLabel(S.side[1])}` : "";
    const boxes = (r.headers.get("X-Boxes") || "").split(";").filter(Boolean).map(t => { const [type, x, y, w, h] = t.split(","); return { type, x: +x, y: +y, w: +w, h: +h }; });
    const el = $("#boxes"); el.innerHTML = "";
    if ($("#show-boxes").checked) boxes.forEach((b, i) => {
      const d = document.createElement("div"); d.className = "box";
      Object.assign(d.style, { left: b.x * scale + "px", top: b.y * scale + "px", width: b.w * scale + "px", height: b.h * scale + "px" });
      d.textContent = b.type; d.onclick = () => jumpToWidget(i); el.appendChild(d);
    });
    $("#preview-msg").innerHTML = "";
  } catch (e) { if (gen === S.pvGen) $("#preview-msg").innerHTML = `<div class="msg bad">Preview: ${esc(e.message)}</div>`; }
  finally { if (gen === S.pvGen) scr.classList.remove("loading"); }
}
function sidePress(which) {
  const a = S.side[which];
  // the preview only steps through; hiding happens on the X4 or in the grid below
  if (a === "previous") S.page = Math.max(0, S.page - 1); else if (["next", "hide", "review"].includes(a)) S.page++;
  else if (a === "random" && S.pages > 1) { let k; do k = Math.floor(Math.random() * S.pages); while (k === S.page); S.page = k; } else return;
  refreshPreview();
}
$("#side-l").onclick = () => sidePress(0);
$("#side-r").onclick = () => sidePress(1);
$("#show-boxes").onchange = refreshPreview;
try { S.pvSide = localStorage.getItem("inkdash-pv-side") === "1"; } catch (e) {}
$("#pv-side").setAttribute("aria-pressed", S.pvSide ? "true" : "false");
$("#pv-side").onclick = () => { S.pvSide = !S.pvSide; $("#pv-side").setAttribute("aria-pressed", S.pvSide ? "true" : "false");
  try { localStorage.setItem("inkdash-pv-side", S.pvSide ? "1" : "0"); } catch (e) {} refreshPreview(); };
// preview in 4 grays (asleep, timed wakes) or as the quick black-and-white frame shown while browsing
try { S.pvBW = localStorage.getItem("inkdash-pv") === "bw"; } catch (e) {}
function showPvMode() { $$("[data-pv]").forEach(b => b.classList.toggle("on", (b.dataset.pv === "bw") === !!S.pvBW)); }
$$("[data-pv]").forEach(b => b.onclick = () => { S.pvBW = b.dataset.pv === "bw"; try { localStorage.setItem("inkdash-pv", b.dataset.pv); } catch (e) {} showPvMode(); refreshPreview(); });
showPvMode();
// the widget areas belong to the layout editor: closing it takes them off the preview
$("#yaml-details").addEventListener("toggle", () => { if (!$("#yaml-details").open && $("#show-boxes").checked) { $("#show-boxes").checked = false; refreshPreview(); } });
window.addEventListener("resize", () => { clearTimeout(S.rt); S.rt = setTimeout(refreshPreview, 300); });

