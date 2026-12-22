// inkdash web UI: The Dashboards tab: the list, the template gallery and a dashboard's settings.
// Plain scripts sharing one global scope, loaded in this order by index.html:
// core.js, dashboards.js, library.js, setup.js, boot.js.

// ------------------------------------------------------------------ dashboards
const visibleDash = () => S.status.dashboards;
const inTheDay = id => partSpans().filter(p => ((S.settings.rotations || {})[p.rotation]?.dashboards || []).includes(id));
const buttonOf = id => (S.status.slots || []).indexOf(id);
async function renderDashboards() {
  await loadStatus();
  if (!S.templates) S.templates = await json("/api/templates");
  if (!S.widgetList) S.widgetList = (await json("/api/widgets")).widgets;
  renderDashList();
  if (S.cur && dash(S.cur)) await openPane(S.cur);
  else { const first = visibleDash()[0]; if (first) await openPane(first.id); }
}
function renderDashList() {
  // on a front button first (in button order), then in the day, then the rest
  const rank = d => buttonOf(d.id) >= 0 ? buttonOf(d.id) : inTheDay(d.id).length ? 10 : 20;
  const all = [...visibleDash()].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  $("#dash-list").innerHTML = all.map(d => {
    const b = buttonOf(d.id), tl = inTheDay(d.id);
    const tags = (b >= 0 ? `<span class="tag">button ${b + 1}</span>` : "")
      + (tl.length ? `<span class="tag">${tl.length === 1 && tl[0].len === 1440 ? "all day" : tl.map(x => esc(partLabel(x))).join(", ")}</span>` : "");
    const err = S.status.dashboard_errors?.[d.id];
    return `<button class="dash-row ${d.id === S.cur ? "cur" : ""}" data-open="${esc(d.id)}">
      <span class="grow">${esc(d.name)}${err ? ' <span class="tag bad">error</span>' : ""}</span>${tags}</button>`;
  }).join("") || `<p class="muted">None yet.</p>`;
  $$("[data-open]").forEach(b => b.onclick = async () => { if (dirtyLayout() && !(await ask("Discard unsaved layout changes?", { ok: "Discard", danger: true }))) return; await openPane(b.dataset.open); });
}
function dirtyLayout() { return S.cur && S.saved && $("#ed-yaml").value !== S.saved; }
async function newDashboard(body) {
  const r = await send("POST", "/api/dashboards", body);
  S.settings = await json("/api/settings"); await loadStatus(); S.templates = await json("/api/templates");
  showTab("dashboards"); S.cur = null; S.saved = "";
  renderDashList(); await openPane(r.id);
  if (body.blank) $("#yaml-details").open = true;
}
// ---- the template gallery: every kind of dashboard, previewed with your own data
$("#new-dash").onclick = openGallery;
async function openGallery() {
  S.templates = await json("/api/templates"); S.galPick = null; $("#gal-add").disabled = true;
  const why = t => t.needs?.length ? `Connect ${t.needs.some(x => x.startsWith("immich")) ? "Immich" : "Readwise"} on the Connections tab first` : t.broken || "";
  const cards = [...S.templates.map(t => ({ ...t, off: why(t) })),
    { id: "", name: "Blank layout", description: "Draw your own from any widgets, in YAML.", color: "slate", off: "" }];
  $("#gal-cards").innerHTML = cards.map(t => `<div class="card gal-card k-${esc(t.color)} ${t.off ? "off" : ""}" data-gal="${esc(t.id)}">
      ${!t.id ? `<div class="thumb blank">+</div>` : t.off ? `<div class="thumb blank" style="font-size:13px;padding:10px">${esc(t.off)}</div>` : `<img class="thumb" data-tthumb="${esc(t.id)}" alt="">`}
      <h3 style="margin-top:8px">${esc(t.name)}</h3><div class="help">${esc(t.description)}</div></div>`).join("");
  S.templates.filter(t => !why(t)).forEach(t => thumbTemplate(t, $(`[data-tthumb="${t.id}"]`)));
  $$("[data-gal]:not(.off)").forEach(el => el.onclick = () => {
    $$("[data-gal]").forEach(x => x.classList.toggle("on", x === el));
    S.galPick = el.dataset.gal; $("#gal-add").disabled = false;
    const t = S.templates.find(x => x.id === S.galPick);
    if (t && S.galText?.[t.id]) setPreview({ id: t.id, text: S.galText[t.id], name: t.name });
  });
  $("#gallery").classList.add("open");
}
$("#gal-close").onclick = () => { $("#gallery").classList.remove("open"); if (S.cur) setPreview({ id: S.cur }); };
$("#gal-add").onclick = () => {
  $("#gallery").classList.remove("open");
  const t = S.templates.find(x => x.id === S.galPick);
  newDashboard(t ? { template: t.id, name: t.name } : { blank: true });
};
async function thumbTemplate(t, im) {
  if (!im) return;
  try {
    const text = await (await api(`/api/templates/${t.id}?resolved=1`)).text();
    (S.galText = S.galText || {})[t.id] = text;
    const r = await api(`/api/preview.png?scale=0.4`, { method: "POST", body: text });
    im.src = URL.createObjectURL(await r.blob());
  } catch (e) { im.alt = e.message; }
}

async function openPane(id) {
  if (!id) return;
  S.cur = id; const d = dash(id);
  renderDashList();
  $("#dash-pane").hidden = false;
  $("#pane-title").textContent = d?.name || id;
  $("#pane-origin").textContent = d.kind === "template" ? `${d.template_name} template` : "Your own layout";
  $("#m-name").value = d?.name || "";
  const b = buttonOf(id);
  $("#m-button").innerHTML = `<option value="">None</option>` + [0, 1, 2, 3].map(i => {
    const other = S.status.slots?.[i];
    return `<option value="${i}" ${i === b ? "selected" : ""}>Button ${i + 1}${other && other !== id ? ` (replaces ${esc(short(dashName(other), 18))})` : ""}</option>`;
  }).join("");
  const ws = d.widget_side || [], fixed = !ws.length || ws[1] === "review";
  $("#m-side-row").hidden = fixed;
  if (!fixed) {
    const cur = (d.side?.length ? d.side : ws).join(",");
    const presets = SIDE_PRESETS.filter(([v]) => !v.startsWith("hide") || d.can_hide);
    $("#m-side").innerHTML = presets.map(([v, n]) => `<option value="${v}" ${v === cur ? "selected" : ""}>${n}</option>`).join("")
      + (presets.some(([v]) => v === cur) ? "" : `<option value="${esc(cur)}" selected>${esc(cur.replace(",", " · ") || "Nothing")}</option>`);
  }
  S.saved = await (await api(`/api/dashboards/${id}?resolved=1`)).text();
  $("#ed-yaml").value = S.saved; updateGutter(); $("#ed-msg").innerHTML = "";
  $("#ed-note").hidden = d.kind !== "template";
  $("#ed-note").textContent = "Saving a changed layout makes this dashboard your own: it stops following its template.";
  await renderVars(d);
  renderScreens(d);
  setPreview({ id });
  renderWref();
}

// ---- template variables as a form
async function renderVars(d) {
  const specs = d.variable_specs || {};
  const box = $("#vars");
  if (!Object.keys(specs).length) {
    box.innerHTML = d.template === DAY ? `<div class="help"><a href="#" id="to-day">Fit, label and today's photos</a></div>` : "";
    if (d.template === DAY) $("#to-day").onclick = e => { e.preventDefault(); S.plist = DAY; openTab("photos"); };
    return;
  }
  S.vars = JSON.parse(JSON.stringify(d.variables || {}));
  const types = Object.values(specs).map(s => s.type);
  if (types.includes("collection")) await loadArtLib();
  if (types.includes("highlight_list")) S.lists = (await json("/api/highlight-lists")).lists;
  if (types.includes("photo_list")) S.photos = await json("/api/photos");
  box.innerHTML = Object.entries(specs).map(([k, s]) => `<div class="field var" data-var="${esc(k)}"><label class="f">${esc(s.label || k)}</label>${varInput(k, s)}${s.help ? `<div class="help">${esc(s.help)}</div>` : ""}</div>`).join("");
  bindVars(specs);
}
// a choice that no longer exists says so, so picking any one counts as a change and saves
function pickSelect(k, v, options, what) {
  const gone = !options.some(([id]) => id === v);
  return `<select data-v="${esc(k)}">${gone ? `<option value="" selected disabled>${v ? `“${esc(v)}” is gone: showing the first` : `Choose ${what}`}</option>` : ""}${options.map(([id, l]) => `<option value="${esc(id)}" ${id === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
}
function varInput(k, s) {
  const v = S.vars[k];
  if (s.type === "select") return `<select data-v="${esc(k)}">${(s.options || []).map(([o, l]) => `<option value="${esc(o)}" ${o === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  if (s.type === "collection")
    return pickSelect(k, v, [["all", `All artworks (${Object.keys(S.art.artworks).length})`], ...Object.entries(S.art.collections).map(([id, c]) => [id, `${c.name || id} (${(c.items || []).length})`])], "a collection")
      + `<div class="help"><a href="#" data-goto="art">Edit collections</a></div>`;
  if (s.type === "highlight_list")
    return pickSelect(k, v, Object.entries(S.lists || {}).map(([id, l]) => [id, l.name || id]), "a list")
      + `<div class="help"><a href="#" data-goto="hl">Edit lists</a></div>`;
  if (s.type === "photo_list")
    return pickSelect(k, v, Object.entries(S.photos?.lists || {}).filter(([id]) => id !== DAY).map(([id, l]) => [id, l.name || id]), "a photo list")
      + `<div class="help"><a href="#" data-goto="photos">Edit photo lists</a></div>`;
  if (s.type === "number") return `<div class="inline" style="max-width:260px"><input type="number" min="0" data-v="${esc(k)}" value="${esc(v)}">${s.unit ? `<span class="muted" style="flex:0">${esc(s.unit)}</span>` : ""}</div>`;
  if (s.type === "place") {
    const p = v && typeof v === "object" ? v : {};
    return `<div class="muted" data-place-now="${esc(k)}" style="margin-bottom:6px">${p.name ? `<b>${esc(p.name)}</b>` : "Not set yet"}</div>
      <div class="inline"><input type="search" data-place-q="${esc(k)}" placeholder="Search a town or city"><button class="small" data-place-go="${esc(k)}" style="flex:0">Find</button></div>
      <div class="vlist" data-place-res="${esc(k)}" style="margin-top:6px"></div>`;
  }
  if (s.type === "multi") {
    const on = new Set(Array.isArray(v) ? v : []);
    return `<div class="wchips">${(s.options || []).map(([o, l]) => `<label><input type="checkbox" data-m="${esc(k)}" value="${esc(o)}" ${on.has(o) ? "checked" : ""}> ${esc(l)}</label>`).join("")}</div>`;
  }
  return `<input type="text" data-v="${esc(k)}" value="${esc(v)}">`;
}
function bindVars(specs) {
  $$("#vars [data-var]").forEach(el => {
    const k = el.dataset.var, s = specs[k];
    el.querySelectorAll("[data-v]").forEach(i => i.oninput = () => { S.vars[k] = s.type === "number" ? +i.value : i.value; varsChanged(); });
    const go = el.querySelector("[data-place-go]"), qi = el.querySelector("[data-place-q]");
    if (go) {
      const find = async () => {
        const q = qi.value.trim(); if (!q) return;
        const box = el.querySelector("[data-place-res]");
        const res = await json(`/api/geocode?q=${encodeURIComponent(q)}`);
        box.innerHTML = res.map((r, i) => `<button class="small" data-g="${i}">${esc(r.name)}, ${esc(r.admin || "")} ${esc(r.country || "")}</button>`).join("") || `<span class="muted">Nothing found.</span>`;
        box.querySelectorAll("[data-g]").forEach(b => b.onclick = () => {
          const r = res[+b.dataset.g];
          S.vars[k] = { name: r.name, latitude: r.latitude, longitude: r.longitude };
          el.querySelector("[data-place-now]").innerHTML = `<b>${esc(r.name)}</b>`;
          box.innerHTML = ""; qi.value = ""; varsChanged();
        });
      };
      go.onclick = find;
      qi.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); find(); } };
    }
    el.querySelectorAll("[data-m]").forEach(i => i.onchange = () => {
      S.vars[k] = Array.from(el.querySelectorAll("[data-m]")).filter(c => c.checked).map(c => c.value); varsChanged();
    });
  });
  $$("#vars [data-goto]").forEach(a => a.onclick = e => { e.preventDefault(); openTab(a.dataset.goto); });
}
function varsChanged() {
  $("#m-msg").innerHTML = `<span class="chip">unsaved</span>`; clearTimeout(S.vt);
  S.vt = setTimeout(previewVars, 600);
}
async function previewVars() {
  const d = dash(S.cur); if (!d || d.kind !== "template") return;
  setPreview({ id: S.cur, text: JSON.stringify({ template: d.template, name: d.name, variables: S.vars }), name: d.name, draft: true });
}
// what the two side buttons do, chosen together
const SIDE_PRESETS = [["previous,next", "Previous · Next"], ["previous,random", "Previous · Random"], ["random,next", "Random · Next"],
  ["random,random", "Random · Random"], ["hide,next", "Discard · Next"], ["hide,random", "Discard · Random"], [",", "Nothing"]];
$("#m-button").onchange = $("#m-side").onchange = () => { $("#m-msg").innerHTML = `<span class="chip">unsaved</span>`; };
$("#m-save").onclick = async () => {
  try {
    const body = { name: $("#m-name").value.trim() };
    if (dash(S.cur).kind === "template" && S.vars) body.variables = S.vars;
    if (!$("#m-side-row").hidden) {
      const ws = dash(S.cur).widget_side, v = $("#m-side").value.split(",");
      body.side = v[0] === ws[0] && v[1] === ws[1] ? null : v;
    }
    await send("PATCH", `/api/dashboards/${S.cur}`, body);
    const want = $("#m-button").value === "" ? -1 : +$("#m-button").value, had = buttonOf(S.cur);
    if (want !== had) await setSlots(sl => { if (had >= 0) sl[had] = null; if (want >= 0) sl[want] = S.cur; });
    flash($("#m-msg"), "saved"); await loadStatus(); setTimeout(loadSummary, 4000);
    await openPane(S.cur);
  } catch (e) { flash($("#m-msg"), e.message, "bad"); }
};
$("#pane-dup").onclick = async () => {
  const r = await send("POST", "/api/dashboards", { copy: S.cur });
  await loadStatus(); S.cur = null; S.saved = ""; await openPane(r.id);
};
$("#pane-del").onclick = async () => {
  const id = S.cur, name = dashName(id);
  const text = await (await api(`/api/dashboards/${id}`)).text(), before = await json("/api/settings");
  await json(`/api/dashboards/${id}`, { method: "DELETE" }); S.cur = null; S.saved = "";
  S.settings = await json("/api/settings"); await renderDashboards();
  undoable(`Deleted “${name}”`, async () => {  // the file, and its button and rotations
    await api(`/api/dashboards/${id}`, { method: "PUT", body: text });
    S.settings = (await send("PUT", "/api/settings", before)).settings; await renderDashboards(); await openPane(id);
  });
};
function updateGutter() {
  const n = $("#ed-yaml").value.split("\n").length;
  $("#ed-gutter").textContent = Array.from({ length: n }, (_, i) => i + 1).join("\n");
  $("#ed-dirty").textContent = $("#ed-yaml").value !== S.saved ? "● unsaved" : "";
}
$("#ed-yaml").addEventListener("scroll", () => { $("#ed-gutter").scrollTop = $("#ed-yaml").scrollTop; });
$("#ed-yaml").addEventListener("input", () => { updateGutter(); clearTimeout(S.timer); S.timer = setTimeout(refreshPreview, 700); });
$("#ed-yaml").addEventListener("keydown", e => {
  if (e.key === "Tab") { e.preventDefault(); undoableInsert(e.target, e.target.selectionStart, "  ", e.target.selectionEnd); updateGutter(); }
  if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); saveYaml(); }
});
async function saveYaml() {
  const d = dash(S.cur);
  if (d.kind === "template" && !(await ask(`Make “${d.name}” your own?`, { body: `It keeps this layout and stops following the ${d.template_name} template.`, ok: "Make it mine" }))) return;
  try {
    await api(`/api/dashboards/${S.cur}`, { method: "PUT", body: $("#ed-yaml").value });
    S.saved = $("#ed-yaml").value; updateGutter();
    flash($("#ed-msg"), "saved");
    await loadStatus(); await openPane(S.cur); $("#yaml-details").open = true;
  } catch (e) { $("#ed-msg").innerHTML = `<div class="msg bad">Not saved: ${esc(e.message)}</div>`; }
}
$("#ed-save").onclick = saveYaml;
$("#ed-revert").onclick = () => { $("#ed-yaml").value = S.saved; updateGutter(); refreshPreview(); };
function jumpToWidget(n) {
  if (S.preview?.text && !S.preview.draft) return;
  $("#yaml-details").open = true;
  const ta = $("#ed-yaml"), lines = ta.value.split("\n");
  let count = -1;
  for (let i = 0; i < lines.length; i++) if (/^\s*- type:/.test(lines[i]) && ++count === n) {
    const pos = lines.slice(0, i).join("\n").length + 1;
    ta.focus(); ta.setSelectionRange(pos, pos + lines[i].length); ta.scrollTop = Math.max(0, i * 19.5 - ta.clientHeight / 3); return;
  }
}
// Typing through execCommand keeps the browser's undo history, so Ctrl+Z undoes an insert.
function undoableInsert(ta, start, text, end = start) {
  ta.focus(); ta.setSelectionRange(start, end);
  if (!document.execCommand || !document.execCommand("insertText", false, text)) ta.setRangeText(text, start, end, "end");
}
function renderWref() {
  const ws = S.widgetList || [];
  $("#wref-list").innerHTML = ws.map(w => `<details><summary>${esc(w.title)} <code>${esc(w.name)}</code></summary>
      <p class="help">${esc(w.description)}</p>
      ${Object.keys(w.options || {}).length ? `<table>${Object.entries(w.options).map(([k, o]) => `<tr><td><code>${esc(k)}</code></td><td class="help">${esc(o.help || "")} <span class="muted">default ${esc(short(JSON.stringify(o.default), 40))}</span></td></tr>`).join("")}</table>` : ""}
      <button class="small" data-insert="${esc(w.name)}" style="margin-top:6px">Insert</button></details>`).join("");
  $$("[data-insert]").forEach(b => b.onclick = () => {
    const w = ws.find(x => x.name === b.dataset.insert);
    const opts = Object.entries(w.options || {}).slice(0, 3);
    const snip = `  - type: ${w.name}\n    area: [0, 0, 6, 4]` + (opts.length ? `\n    options:\n` + opts.map(([k, o]) => `      ${k}: ${JSON.stringify(o.default ?? "")}`).join("\n") : "") + "\n";
    const ta = $("#ed-yaml"); $("#yaml-details").open = true;
    ta.focus();
    let pos = ta.selectionStart || ta.value.length;
    let text = snip;
    if (!/^widgets:/m.test(ta.value)) { pos = ta.value.length; text = (ta.value.endsWith("\n") ? "" : "\n") + "widgets:\n" + snip; }
    const lineStart = /^widgets:/m.test(ta.value) ? ta.value.lastIndexOf("\n", pos - 1) + 1 : pos;
    undoableInsert(ta, lineStart, text); updateGutter(); refreshPreview();
  });
}

