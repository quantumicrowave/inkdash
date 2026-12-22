// inkdash web UI: Connections, the next-sync preview, the Device tab, rotations and the day.
// Plain scripts sharing one global scope, loaded in this order by index.html:
// core.js, dashboards.js, library.js, setup.js, boot.js.

// ------------------------------------------------------------------ connections
async function openConnections() {
  const r = await json("/api/secrets");
  const by = Object.fromEntries(r.secrets.map(x => [x.name, x]));
  $$("[data-secret]").forEach(i => {
    const x = by[i.dataset.secret] || {};
    i.value = x.secret ? "" : (x.value || "");
    i.placeholder = x.secret ? (x.set ? `set (${x.preview})` + (x.from_env ? " by environment variable" : "") : "not set") : (i.placeholder || "");
    i.disabled = !!x.from_env;
  });
  $("#device-token").value = r.device_token || "(set by environment variable)"; $("#server-url").value = location.origin;
  showConnections(await json("/api/connections"));
}
function showConnections(c) {
  $$("[data-conn]").forEach(card => {
    const x = c[card.dataset.conn] || {};
    card.querySelector("[data-status]").innerHTML = !x.set ? `<span class="tag">not set</span>` : x.ok ? `<span class="tag good">connected</span>` : `<span class="tag bad">not working</span>`;
    const err = card.querySelector("[data-error]") || card.querySelector("[data-status]");
    if (card.querySelector("[data-error]")) err.textContent = x.set && !x.ok ? x.error : "";
    else if (x.set && !x.ok) err.title = x.error;
  });
}
$$("[data-conn-save]").forEach(btn => btn.onclick = async () => {
  const card = btn.closest("[data-conn]"), body = {};
  card.querySelectorAll("[data-secret]").forEach(i => { if (!i.disabled && (i.value || i.type === "text")) body[i.dataset.secret] = i.value.trim(); });
  btn.disabled = true; btn.textContent = "Checking…";
  try { const r = await send("PUT", "/api/secrets", body); S.templates = null; await openConnections(); showConnections(r.connections || {}); }
  catch (e) { toast(e.message, "bad"); }
  btn.disabled = false; btn.textContent = "Save and check";
});

// what the X4's log says about the wakes the plan asked for between its last two syncs
function wakeText(w) {
  const r = w.restarts || [];
  const a = w.missed ? `missed ${w.missed} of ${w.planned} planned wakes, the first at ${fmtDayTime(new Date(w.first_missed * 1000))}`
    : `all ${w.planned} planned wakes happened`;
  return a + (r.length ? ` · restarted on its own: ${r.map(x => x.replace(/^started: /, "").split(",")[0]).join(", ")}` : "") + ` (checked ${ago(w.at)})`;
}

// ------------------------------------------------------------------ what the next sync changes on the X4
async function loadNextSync() {
  const box = $("#next-sync"); box.innerHTML = `<p class="muted">Working it out…</p>`;
  let r; try { r = await json("/api/next-sync"); } catch (e) { box.innerHTML = `<div class="msg bad">${esc(e.message)}</div>`; return; }
  if (r.building) { box.innerHTML = `<p class="muted">The server is drawing the frames (${r.done} of ${r.total}).</p>`; setTimeout(loadNextSync, 5000); return; }
  const t = x => fmtDayTime(new Date(x)), names = { orientation: "Orientation", hold: "Button hold (min)", firmware: "Firmware offered", syncs: "Sync times" };
  const val = (k, v) => k === "syncs" ? (v || []).map(hmStr).join(", ") : String(v ?? "–");
  const dl = r.dashboards.filter(d => d.new || d.added);
  box.innerHTML = `<p>${r.first ? "The X4 hasn't synced with this server yet: everything is new." : `Next sync <b>${esc(t(r.next_sync))}</b>.`}
      Downloads <b>${r.download.frames}</b> frame${r.download.frames === 1 ? "" : "s"} (${mb(r.download.bytes)}), deletes <b>${r.delete}</b>, keeps ${r.kept}.</p>
    ${dl.length ? `<h4>Downloads</h4><table>${dl.map(d => `<tr><td>${esc(d.name)}</td><td class="muted">${d.added ? "new on the X4 · " : ""}${d.new} frame${d.new === 1 ? "" : "s"}</td></tr>`).join("")}</table>` : ""}
    ${r.removed.length ? `<h4>Leaves the X4</h4><p>${r.removed.map(esc).join(", ")}</p>` : ""}
    ${r.settings.length ? `<h4>Settings</h4><table>${r.settings.map(c => `<tr><td>${names[c.what] || c.what}</td><td class="muted">${esc(val(c.what, c.from))} → <b>${esc(val(c.what, c.to))}</b></td></tr>`).join("")}</table>` : ""}
    ${r.firmware.installs ? `<h4>Firmware</h4><p>Installs ${esc(r.firmware.offered)} (now ${esc(r.firmware.device)}), with at least 30 % battery.</p>` : ""}
    <h4>Until the sync after (${esc(t(r.following))})</h4>${r.plan.length ? `<table>${r.plan.map(p => `<tr><td>${esc(fmtTime(new Date(p.from)))}–${esc(fmtTime(new Date(p.to)))}</td><td><b>${esc(p.rotation)}</b> <span class="muted">${esc(p.dashboards.join(", "))}</span></td></tr>`).join("")}</table>` : `<p class="muted">Nothing planned: the screen stays as it is.</p>`}`;
}
$("#ns-refresh").onclick = loadNextSync;

// ------------------------------------------------------------------ device
function fillSettingsForm() {
  const d = S.settings.device;
  $("#s-orientation").value = d.orientation;
  $("#s-gray").innerHTML = (d.gray_levels || [0, 85, 170, 255]).map((v, i) => `<input type="number" min="0" max="255" value="${v}" data-g="${i}">`).join("");
  $("#s-syncs").value = (d.sync_times || []).map(hmStr).join(", "); $("#s-syncs").placeholder = ["06:00", "12:00", "18:00"].map(hmStr).join(", "); $("#hold").value = d.manual_hold_minutes ?? 5;
  $("#s-fw-auto").checked = !!d.firmware_auto_update; $("#s-fw-repo").value = d.firmware_repo || "";
}
async function openRotations() {
  S.settings = await json("/api/settings"); await loadStatus(); fillSettingsForm();
  renderDay(); renderRotations();
}
async function loadDevice() {
  S.settings = await json("/api/settings"); await loadStatus(); fillSettingsForm();
  loadNextSync();
  const t = S.status.device || {};
  const rows = [["Last sync", t.last_seen ? `${ago(t.last_seen)} (${t.last_seen_local})` : "never"],
    ["Next sync", S.status.next_sync ? fmtDayTime(new Date(S.status.next_sync * 1000)) : "–"],
    ["Battery", t.battery !== undefined ? `${t.battery}%` + (t.mv ? ` · ${t.mv} mV` : "") + batteryLeft(t.battery_history || []) : "–"],
    ["Wakes", t.wake_check ? { html: `<span class="${t.wake_check.missed || (t.wake_check.restarts || []).length ? "bad-text" : ""}">${esc(wakeText(t.wake_check))}</span>` } : "checked after its next sync"],
    ["SD card", t.sd_problem ? { html: `<span class="bad-text">${t.sd_problem === "full" ? "full" : "can't be written to"}: some screens couldn't be saved. Make room on it, or format it in the X4's menu.</span>` } : t.sd_total_mb ? `inkdash uses ${mb(t.sd_used_mb * 1e6)} of ${mb(t.sd_total_mb * 1e6)}` : "–"],
    ["WiFi", t.rssi ? `${t.rssi} dBm` : "–"], ["Firmware", t.fw], ["IP", t.ip]];
  $("#telemetry").innerHTML = rows.map(([k, v]) => `<tr><th>${k}</th><td>${v && v.html ? v.html : esc(v ?? "–")}</td></tr>`).join("");
  drawBattery(t.battery_history || []);
  json("/api/device-log").then(l => {
    const lines = (l.text || "").trim().split("\n").filter(Boolean).reverse();  // newest first
    $("#device-log").textContent = lines.length ? lines.join("\n") : "Nothing yet.";
  }).catch(() => {});
  const fw = S.status.firmware;
  $("#fw-offered").textContent = fw ? `Offered to the X4: ${fw.version} (${Math.round(fw.size / 1024)} KB, ${fw.uploaded})` : "No firmware offered to the X4.";
}
// ---- the day: parts of the day, each playing a rotation (dashboards taking turns)
const hm = t => { const [h, m] = String(t).split(":").map(Number); return h * 60 + m; };
const mhm = m => { m = ((Math.round(m) % 1440) + 1440) % 1440; return String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0"); };
const DEF_MIN = 15;  // a dashboard's minutes on screen per turn, unless set
const ROT_COLORS = ["sky", "terracotta", "sage", "amber", "indigo", "rose", "teal", "slate"];
const rotMin = (r, id) => +(r.minutes || {})[id] || DEF_MIN;
const rotColor = rid => ROT_COLORS[Object.keys(S.settings.rotations || {}).indexOf(rid) % ROT_COLORS.length] || "slate";
const rotName = rid => (S.settings.rotations || {})[rid]?.name || rid;
const dayParts = () => (S.settings.day || []).slice().sort((a, b) => hm(a.at) - hm(b.at));
// the parts with their ends: [{at, rotation, start, len}]
function partSpans() {
  const parts = dayParts();
  return parts.map((p, i) => { const a = hm(p.at), z = hm(parts[(i + 1) % parts.length].at); return { ...p, i, start: a, len: ((z - a + 1440) % 1440) || 1440 }; });
}
// which dashboards a rotation leaves where they are; the Daily Review by default
function rotStay(r) {
  const ds = r.dashboards || [];
  return (Array.isArray(r.stay) ? r.stay : ds.filter(id => dashInfo(id)?.rotates === "daily")).filter(id => ds.includes(id));
}
const dashInfo = id => (S.status.dashboards || []).find(d => d.id === id);
const partLabel = p => `${hmStr(mhm(p.start))}–${hmStr(mhm(p.start + p.len))}`;

function renderDay() {
  const spans = partSpans(), bar = $("#day-bar");
  if (S.selPart == null || S.selPart >= spans.length) S.selPart = 0;
  const pieces = [];
  spans.forEach(p => { if (p.start + p.len <= 1440) pieces.push([p.start, p.len, p]); else { pieces.push([p.start, 1440 - p.start, p]); pieces.push([0, p.start + p.len - 1440, p]); } });
  pieces.sort((a, b) => a[0] - b[0]);
  const syncs = syncList($("#s-syncs").value);
  const now = new Date(), nowM = now.getHours() * 60 + now.getMinutes();
  bar.innerHTML = pieces.map(([a, len, p], k) => `<div class="day-seg ${p.rotation ? "k-" + rotColor(p.rotation) : "none"} ${p.i === S.selPart ? "sel" : ""} ${k === pieces.length - 1 ? "last" : ""}"
      style="left:${a / 14.4}%;width:${len / 14.4}%" data-part="${p.i}" title="${esc(partLabel(p) + " · " + (p.rotation ? rotName(p.rotation) : "nothing"))}">${esc(p.rotation ? rotName(p.rotation) : "nothing")}</div>`).join("")
    + (spans.length > 1 ? spans.map(p => `<div class="day-cut" data-cut="${p.i}" style="left:${p.start / 14.4}%"><span class="t">${esc(hmStr(p.at))}</span></div>`).join("") : "")
    + syncs.map(t => `<div class="day-sync" style="left:${hm(t) / 14.4}%" title="sync ${hmStr(t)}"></div>`).join("")
    + `<div class="day-now" style="left:${nowM / 14.4}%"></div>`
    + (S.dayAt != null ? `<div class="day-at" style="left:${S.dayAt / 14.4}%"></div>` : "");
  $("#day-hours").innerHTML = [0, 6, 12, 18, 24].map(h => `<span style="left:${h / 24 * 100}%">${h === 24 && !clock12() ? "24:00" : clockText(h % 24)}</span>`).join("");
  // a click picks the part, and shows on the X4 what plays at that moment
  $$("[data-part]", bar).forEach(el => el.onclick = async e => {
    S.selPart = +el.dataset.part;
    const r = bar.getBoundingClientRect(), minute = Math.round((e.clientX - r.left) / r.width * 1440);
    S.dayAt = minute; renderDay();
    try {
      const at = await json(`/api/at?minute=${Math.min(1439, Math.max(0, minute))}`);
      if (at.dashboard) { setPreview({ id: at.dashboard }, undefined, at.page); toast(`${hmStr(mhm(minute))}: ${dashName(at.dashboard)}`); }
      else toast(`${hmStr(mhm(minute))}: nothing planned`);
    } catch (err) { toast(err.message, "bad"); }
  });
  $$("[data-cut]", bar).forEach(el => el.onpointerdown = e => dragCut(e, el, +el.dataset.cut));
  const ns = S.status.now_showing || {};
  $("#day-now").textContent = ns.manual ? `now: ${dashName(ns.dashboard)} (picked on the X4)` : ns.planned ? `now: ${dashName(ns.dashboard)}` : "now: nothing planned";
  renderPartEdit();
}
// drag a division between two parts; it can't pass its neighbours (snaps to 5 minutes)
function dragCut(e, el, i) {
  e.preventDefault();
  const spans = partSpans(), n = spans.length, bar = $("#day-bar").getBoundingClientRect();
  const prev = spans[(i - 1 + n) % n].start, next = spans[(i + 1) % n].start;
  const lo = prev + 5, hi = (next <= spans[i].start ? next + 1440 : next) - 5;
  el.classList.add("drag"); el.setPointerCapture(e.pointerId);
  let m = spans[i].start;
  el.onpointermove = ev => {
    let x = (ev.clientX - bar.left) / bar.width * 1440;
    x = Math.round(x / 5) * 5;
    while (x < lo) x += 1440; while (x > hi && x - 1440 >= lo) x -= 1440;
    m = Math.max(lo, Math.min(hi, x));
    el.style.left = ((m % 1440) / 14.4) + "%"; el.querySelector(".t").textContent = hmStr(mhm(m));
  };
  el.onpointerup = el.onpointercancel = () => {
    el.onpointermove = el.onpointerup = el.onpointercancel = null;
    const parts = dayParts(); parts[i].at = mhm(m); S.settings.day = parts; S.selPart = i;
    renderDay(); saveSettingsSoon();
  };
}
function renderPartEdit() {
  const spans = partSpans(), p = spans[S.selPart], box = $("#part-edit");
  if (!p) { box.innerHTML = `<span class="muted">Nothing planned: the X4 only changes when you press a button.</span><button class="small" id="part-first">Plan the day</button>`;
    $("#part-first").onclick = () => { S.settings.day = [{ at: "06:00", rotation: Object.keys(S.settings.rotations || {})[0] || null }]; renderDay(); saveSettingsSoon(); }; return; }
  const rots = Object.entries(S.settings.rotations || {});
  box.innerHTML = `    <label class="inline muted">from <input class="t" id="pe-at" value="${esc(hmStr(p.at))}" ${spans.length < 2 ? "disabled" : ""}></label>
    <span class="muted">to ${esc(hmStr(mhm(p.start + p.len)))}${spans.length < 2 ? " (all day)" : ""}</span>
    <select id="pe-rot">${rots.map(([id, r]) => `<option value="${esc(id)}" ${id === p.rotation ? "selected" : ""}>${esc(r.name || id)}</option>`).join("")}
      <option value="" ${p.rotation ? "" : "selected"}>Nothing (the screen stays as it is)</option><option value="+">New rotation…</option></select>
    <span class="grow"></span><button class="small" id="pe-split">Split</button>${spans.length > 1 ? `<button class="small danger" id="pe-del">Remove</button>` : ""}`;
  $("#pe-at").onchange = () => {
    const m = parseTime($("#pe-at").value); if (!m) { toast("Write a time like " + hmStr("07:30"), "bad"); renderPartEdit(); return; }
    const parts = dayParts(); if (parts.some((x, k) => k !== S.selPart && x.at === m)) { toast("Another part starts then", "bad"); renderPartEdit(); return; }
    parts[S.selPart].at = m; S.settings.day = parts; S.selPart = dayParts().findIndex(x => x.at === m); renderDay(); saveSettingsSoon();
  };
  $("#pe-rot").onchange = () => {
    let v = $("#pe-rot").value;
    if (v === "+") v = newRotation();
    const parts = dayParts(); parts[S.selPart].rotation = v || null; S.settings.day = parts; renderDay(); renderRotations(); saveSettingsSoon();
  };
  $("#pe-split").onclick = () => {
    const parts = dayParts(), mid = mhm(p.start + Math.max(5, Math.round(p.len / 2 / 15) * 15));
    if (parts.some(x => x.at === mid)) return;
    parts.push({ at: mid, rotation: p.rotation || null }); S.settings.day = parts; S.selPart = dayParts().findIndex(x => x.at === mid); renderDay(); saveSettingsSoon();
  };
  if ($("#pe-del")) $("#pe-del").onclick = () => {  // the part before takes its time
    const parts = dayParts(); parts.splice(S.selPart, 1); S.settings.day = parts; S.selPart = Math.max(0, S.selPart - 1); renderDay(); saveSettingsSoon();
  };
}
function newRotation() {
  const rots = S.settings.rotations = S.settings.rotations || {};
  let n = 1; while (rots["rotation-" + n]) n++;
  rots["rotation-" + n] = { name: "Rotation " + n, dashboards: [], minutes: {} };
  return "rotation-" + n;
}
function renderRotations() {
  const rots = S.settings.rotations || {}, all = S.status.dashboards, spans = partSpans();
  $("#rotations").innerHTML = Object.entries(rots).map(([rid, r]) => {
    const used = spans.filter(p => p.rotation === rid);
    const stay = rotStay(r);
    const alone = (r.dashboards || []).length === 1;
    return `<div class="rot k-${rotColor(rid)}" data-rot="${esc(rid)}">
      <input class="rot-name" value="${esc(r.name || rid)}" data-rname aria-label="Name">
      <div class="rot-dashes">${(r.dashboards || []).map((id, j) => {
        const rot = dashInfo(id)?.rotates, stays = stay.includes(id);
        const mode = rot ? `<button class="mode${stays ? "" : " on"}" data-mode="${j}">${stays ? "stays" : "moves on"}</button>` : "";
        const mins = `<input type="number" min="1" max="1440" data-min="${j}" value="${rotMin(r, id)}" aria-label="minutes"><span class="muted">min</span>`;
        // alone it never leaves the screen: its minutes only say how often it moves on
        const timer = !alone ? mins : rot && !stays ? `<span class="muted">next every</span>${mins}` : "";
        return `<span class="chip"><a href="#" data-open-d="${esc(id)}">${esc(dashName(id))}</a>${timer}${mode}<button data-rmd="${j}" aria-label="Remove">✕</button></span>`; }).join("")}
        <select data-addd><option value="">+ dashboard</option>${all.filter(d => !(r.dashboards || []).includes(d.id)).map(d => `<option value="${esc(d.id)}">${esc(d.name)}</option>`).join("")}</select></div>
      <span class="muted rot-when">${used.length ? used.map(p => spans.length < 2 ? "all day" : esc(partLabel(p))).join(", ") : "not in the day"}</span>
      <button class="small danger" data-rdel title="Delete this rotation">✕</button></div>`;
  }).join("") || `<p class="muted">No rotations yet.</p>`;
  $$("[data-rot]").forEach(el => {
    const rid = el.dataset.rot, r = rots[rid];
    r.stay = rotStay(r);
    el.querySelector("[data-rname]").onchange = e => { r.name = e.target.value.trim() || rid; renderDay(); saveSettingsSoon(); };
    el.querySelector("[data-rdel]").onclick = () => {
      const before = { rotations: structuredClone(S.settings.rotations), day: structuredClone(S.settings.day) };
      delete rots[rid]; S.settings.day = dayParts().map(p => p.rotation === rid ? { ...p, rotation: null } : p); renderDay(); renderRotations(); saveSettingsSoon(0);
      undoable(`Deleted “${r.name}”`, () => { Object.assign(S.settings, before); renderDay(); renderRotations(); saveSettingsSoon(0); });
    };
    el.querySelectorAll("[data-min]").forEach(inp => inp.onchange = () => {
      const id = r.dashboards[+inp.dataset.min], v = Math.max(1, Math.min(1440, +inp.value || DEF_MIN));
      r.minutes = r.minutes || {}; if (v === DEF_MIN) delete r.minutes[id]; else r.minutes[id] = v; renderRotations(); saveSettingsSoon();
    });
    el.querySelectorAll("[data-mode]").forEach(b => b.onclick = () => { const id = r.dashboards[+b.dataset.mode];
      r.stay = r.stay.includes(id) ? r.stay.filter(x => x !== id) : [...r.stay, id]; renderRotations(); saveSettingsSoon(); });
    el.querySelectorAll("[data-rmd]").forEach(b => b.onclick = () => { const id = r.dashboards.splice(+b.dataset.rmd, 1)[0];
      r.stay = r.stay.filter(x => x !== id); if (r.minutes) delete r.minutes[id]; renderRotations(); saveSettingsSoon(); });
    el.querySelector("[data-addd]").onchange = e => { const id = e.target.value; if (!id) return;
      r.dashboards = [...(r.dashboards || []), id]; if (dashInfo(id)?.rotates === "daily") r.stay.push(id); renderRotations(); saveSettingsSoon(); };
    el.querySelectorAll("[data-open-d]").forEach(a => a.onclick = async e => { e.preventDefault(); showTab("dashboards"); await openPane(a.dataset.openD); });
  });
}
$("#rot-add").onclick = () => { newRotation(); renderRotations(); renderPartEdit(); saveSettingsSoon(); };
$("#s-syncs").addEventListener("input", () => renderDay());

// Deleting asks nothing: it shows "Undo" for 8 seconds instead. `undo` puts things back;
// `commit`, if given, is the part that can't be undone (deleting files), run once the time is up.
function undoable(text, undo, commit) {
  if (S.undoDone) S.undoDone();  // an earlier one stands
  const bar = $("#undo"); let over = false;
  const finish = run => { if (over) return; over = true; clearTimeout(S.undoT); S.undoDone = null; bar.classList.remove("on"); run?.(); };
  S.undoDone = () => finish(commit);
  bar.innerHTML = `<span>${esc(text)}</span><button>Undo</button>`;
  bar.querySelector("button").onclick = () => finish(undo);
  bar.classList.add("on");
  S.undoT = setTimeout(() => S.undoDone?.(), 8000);
}
window.addEventListener("pagehide", () => S.undoDone?.());

// The Device and Rotations tabs save as you go.
function toast(text, kind) {
  const t = $("#toast"); t.innerHTML = `<span class="chip ${kind || "good"}">${esc(text)}</span>`; t.classList.add("on");
  clearTimeout(S.toastT); S.toastT = setTimeout(() => t.classList.remove("on"), kind === "bad" ? 4000 : 1400);
}
function saveSettingsSoon(ms = 600) { clearTimeout(S.saveT); S.saveT = setTimeout(saveSettings, ms); }
async function saveSettings() {
  const st = structuredClone(S.settings), d = st.device;
  d.orientation = $("#s-orientation").value; d.gray_levels = $$("[data-g]").map(i => +i.value);
  d.sync_times = syncList($("#s-syncs").value, true);
  d.manual_hold_minutes = +$("#hold").value || 0;
  d.firmware_auto_update = $("#s-fw-auto").checked; d.firmware_repo = $("#s-fw-repo").value.trim();
  const orient = S.settings.device.orientation !== d.orientation;
  try {
    S.settings = (await send("PUT", "/api/settings", st)).settings; toast("Saved"); await loadStatus();
    renderDay(); renderRotations(); renderDashList?.(); if (orient) refreshPreview(); setTimeout(loadSummary, 3000);
    if ($("#x4tab").classList.contains("active")) { clearTimeout(S.nsT); S.nsT = setTimeout(loadNextSync, 2500); }
  } catch (e) { toast(e.message, "bad"); }
}
document.addEventListener("change", e => { if (e.target.closest("#x4tab [data-autosave], #s-gray")) saveSettingsSoon(200); });
// Days left at the rate it has been draining since it was last charged (at least half a day of it).
function batteryLeft(h) {
  let start = 0;
  for (let j = 1; j < h.length; j++) if (h[j][1] >= h[j - 1][1] + 15) start = j;  // the last charge (the X4 reads in steps of 10)
  const seg = h.slice(start);
  if (seg.length < 3) return "";
  const days = (seg[seg.length - 1][0] - seg[0][0]) / 86400, drop = seg[0][1] - seg[seg.length - 1][1];
  if (days < 0.5 || drop < 2) return "";
  return ` · about ${Math.round(seg[seg.length - 1][1] / (drop / days))} days left`;
}
function drawBattery(h) {
  if (h.length < 2) { $("#battery-graph").innerHTML = '<div class="help">Battery history appears after a few refreshes.</div>'; return; }
  const W = 420, H = 90, t0 = h[0][0], t1 = h[h.length - 1][0] || t0 + 1;
  const pts = h.map(([t, p]) => `${((t - t0) / (t1 - t0 || 1) * W).toFixed(1)},${(H - p / 100 * H).toFixed(1)}`).join(" ");
  const days = (t1 - t0) / 86400;
  $("#battery-graph").innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="border:1px solid var(--line);border-radius:6px"><polyline fill="none" stroke="currentColor" stroke-width="1.5" points="${pts}"/></svg><div class="help">${days.toFixed(1)} days shown</div>`;
}
$("#new-token").onclick = async () => {
  if (!(await ask("Generate a new device token?", { body: "The X4 will need it: open its menu → WiFi setup.", ok: "Generate" }))) return;
  const t = Array.from(crypto.getRandomValues(new Uint8Array(18)), b => b.toString(16).padStart(2, "0")).join("");
  await send("PUT", "/api/secrets", { device_token: t }); openConnections();
};
$("#fw-check").onclick = async () => {
  $("#fw-latest").textContent = "Checking…";
  const r = await json("/api/firmware/latest");
  if (r.error) { $("#fw-latest").innerHTML = `<div class="msg bad">${esc(r.error)}</div>`; $("#fw-fetch").disabled = true; return; }
  $("#fw-latest").innerHTML = `Latest release: <b>${esc(r.version)}</b> (${esc((r.published || "").slice(0, 10))})` + (r.newer ? "" : " · already offered")
    + (r.held ? `<div class="help">${esc(r.held)} is out too. Update the server first, then it can be offered.</div>` : "");
  $("#fw-fetch").disabled = !r.newer;
};
$("#fw-fetch").onclick = async () => {
  try { const r = await json("/api/firmware/fetch", { method: "POST" }); $("#fw-msg").innerHTML = `<div class="msg good">Firmware ${esc(r.version)} downloaded; the X4 installs it at its next sync.</div>`; }
  catch (e) { $("#fw-msg").innerHTML = `<div class="msg bad">${esc(e.message)}</div>`; }
  loadDevice();
};
$("#fw-upload").onclick = async () => {
  const f = $("#fw-file").files[0]; if (!f) return;
  const fd = new FormData(); fd.append("file", f);
  try { const r = await json("/api/firmware", { method: "POST", body: fd }); $("#fw-msg").innerHTML = `<div class="msg good">Version ${esc(r.version)} offered to the X4.</div>`; }
  catch (e) { $("#fw-msg").innerHTML = `<div class="msg bad">${esc(e.message)}</div>`; }
  loadDevice();
};
$("#fw-delete").onclick = async () => { await json("/api/firmware", { method: "DELETE" }); loadDevice(); };

