// inkdash web UI: The library tabs: art, highlight lists and photo lists.
// Plain scripts sharing one global scope, loaded in this order by index.html:
// core.js, dashboards.js, library.js, setup.js, boot.js.

// ------------------------------------------------------------------ art: one pool, collections point into it
// the whole screen: art and photos fill it edge to edge, as on the X4
const portraitX4 = () => (S.settings?.device?.orientation || "landscape").startsWith("portrait");
const artW = () => portraitX4() ? 480 : 800, artH = () => portraitX4() ? 800 : 480;
async function loadArtLib() { S.art = await json("/api/art"); }
async function openArt() { await loadArtLib(); if (S.artCol === undefined) S.artCol = ""; renderArt(); }
function artInView() {
  const q = ($("#art-q").value || "").trim().toLowerCase(), arts = S.art.artworks;
  const ids = S.artCol ? (S.art.collections[S.artCol]?.items || []) : Object.keys(arts);
  return ids.filter(id => arts[id] && (!q || `${arts[id].title || ""} ${arts[id].artist || ""} ${arts[id].file}`.toLowerCase().includes(q)));
}
const artTitle = a => a.title || a.file.split("/").pop().replace(/\.[^.]+$/, "").replace(/[-_]/g, " ");
function renderArt() {
  const cols = S.art.collections, arts = S.art.artworks;
  $("#col-chips").innerHTML = `<button class="chip-btn ${S.artCol === "" ? "on" : ""}" data-col="">All <span class="muted">${Object.keys(arts).length}</span></button>`
    + Object.entries(cols).map(([id, c]) => `<button class="chip-btn ${S.artCol === id ? "on" : ""}" data-col="${esc(id)}">${esc(c.name || id)} <span class="muted">${(c.items || []).length}</span></button>`).join("")
    + `<button class="chip-btn add" id="col-new">+ New collection</button>`;
  $$("[data-col]").forEach(b => b.onclick = () => { S.artCol = b.dataset.col; S.artSel = null; renderArt(); });
  $("#col-new").onclick = async () => {
    const name = await askText("New collection", ""); if (!name) return;
    let id = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "collection";
    while (cols[id]) id += "-2";
    cols[id] = { name, items: [] }; await saveCols(); S.artCol = id; renderArt();
  };
  $("#col-actions").hidden = !S.artCol;
  const sel = S.artSel;
  $("#art-select").textContent = sel ? "Done" : "Select";
  $("#art-bulk").hidden = !sel; $("#art-selcount").textContent = sel ? `${sel.size} selected` : "";
  if (sel) $("#art-bulk").innerHTML = `<option value="">With the selected…</option>` + Object.entries(cols).map(([id, c]) => `<option value="add:${esc(id)}">Add to ${esc(c.name || id)}</option>`).join("")
    + (S.artCol ? `<option value="out">Take out of ${esc(cols[S.artCol]?.name || S.artCol)}</option>` : "") + `<option value="delete">Delete</option>`;
  $("#art-hint").textContent = S.artCol ? "Drag to reorder. The X4 plays them in a fixed shuffle unless the dashboard says sequential." : "";
  const ids = artInView();
  $("#art-grid").innerHTML = ids.map((id, i) => {
    const a = arts[id], inCols = Object.entries(cols).filter(([, c]) => (c.items || []).includes(id)).map(([, c]) => c.name);
    return `<div class="card artitem ${sel?.has(id) ? "picked" : ""}" data-aid="${esc(id)}" draggable="${!!S.artCol && !sel}">
      <img data-ath="${esc(id)}" alt="" loading="lazy">
      <div class="art-cap"><b>${esc(short(artTitle(a), 48))}</b>${a.artist ? `<br><span class="muted">${esc(short(a.artist, 40))}</span>` : ""}</div>
      <div class="art-tags">${inCols.map(n => `<span class="tag">${esc(n)}</span>`).join("")}</div></div>`;
  }).join("") || `<p class="muted">Nothing here yet: upload a picture or paste a link above.</p>`;
  ids.forEach(id => artThumb(id, $(`[data-ath="${CSS.escape(id)}"]`)));
  $$("[data-aid]").forEach(el => {
    el.onclick = () => {
      if (S.artSel) {  // just the outline and the count: no redraw, no reloading pictures
        const id = el.dataset.aid; S.artSel.has(id) ? S.artSel.delete(id) : S.artSel.add(id);
        el.classList.toggle("picked", S.artSel.has(id)); $("#art-selcount").textContent = `${S.artSel.size} selected`; return;
      }
      openArtEditor(el.dataset.aid);
    };
    el.ondragstart = e => { S.drag = el.dataset.aid; e.dataTransfer.effectAllowed = "move"; };
    el.ondragover = e => { if (S.drag) e.preventDefault(); };
    el.ondrop = async e => {
      e.preventDefault(); const items = cols[S.artCol]?.items; if (!items || !S.drag || S.drag === el.dataset.aid) return;
      items.splice(items.indexOf(S.drag), 1); items.splice(items.indexOf(el.dataset.aid), 0, S.drag); S.drag = null;
      await saveCols(); renderArt();
    };
  });
}
async function saveCols() { S.art.collections = (await send("PUT", "/api/art/collections", { collections: S.art.collections })).collections; }
// Thumbnails are kept until the artwork changes, so redrawing the grid doesn't reload them.
const thumbs = new Map();
async function artThumb(id, img) {
  if (!img) return;
  const key = id + "|" + JSON.stringify(S.art.artworks[id] || {}) + "|" + JSON.stringify(S.settings?.device?.gray_levels || "");
  if (thumbs.has(key)) { img.src = thumbs.get(key); return; }
  try { const r = await api(`/api/art/render.png?w=${artW()}&h=${artH()}&scale=0.5`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id }) });
        const url = URL.createObjectURL(await r.blob()); thumbs.set(key, url); img.src = url; }
  catch (e) { const d = document.createElement("div"); d.className = "err"; d.textContent = e.message; img.replaceWith(d); }
}
$("#art-q").oninput = () => renderArt();
$("#art-select").onclick = () => { S.artSel = S.artSel ? null : new Set(); renderArt(); };
$("#art-bulk").onchange = async () => {
  const v = $("#art-bulk").value, ids = [...(S.artSel || [])]; if (!v || !ids.length) return;
  if (v === "delete") {
    deleteArtworks(ids);
  } else if (v === "out") {
    const c = S.art.collections[S.artCol]; c.items = c.items.filter(x => !ids.includes(x)); await saveCols();
  } else {
    const c = S.art.collections[v.slice(4)]; c.items = [...c.items, ...ids.filter(x => !c.items.includes(x))]; await saveCols();
  }
  S.artSel = null; renderArt();
};
$("#col-rename").onclick = async () => { const c = S.art.collections[S.artCol]; if (!c) return; const n = await askText("Rename collection", c.name || S.artCol); if (!n) return; c.name = n; await saveCols(); renderArt(); };
$("#col-delete").onclick = async () => {
  const c = S.art.collections[S.artCol]; if (!c) return;
  const before = structuredClone(S.art.collections), was = S.artCol;
  delete S.art.collections[S.artCol]; S.artCol = ""; await saveCols(); renderArt();
  undoable(`Deleted the collection “${c.name || was}” (its artworks stay)`, async () => {
    S.art.collections = before; await saveCols(); S.artCol = was; renderArt(); });
};
// adding: one picture opens in the editor; several go straight in
async function added(ids) {
  await loadArtLib(); renderArt();
  if (ids.length === 1) openArtEditor(ids[0]);
}
$("#art-upload").onchange = async () => {
  const files = [...$("#art-upload").files]; $("#art-upload").value = ""; if (!files.length) return;
  const ids = [];
  for (const f of files) {
    const fd = new FormData(); fd.append("file", f);
    try { ids.push((await json(`/api/art/upload?collection=${encodeURIComponent(S.artCol || "")}`, { method: "POST", body: fd })).id); }
    catch (e) { tell(`Couldn't add ${f.name}`, e.message); }
  }
  if (ids.length) added(ids);
};
$("#art-link-go").onclick = async () => {
  const url = $("#art-link").value.trim(); if (!url) return;
  const b = $("#art-link-go"); b.disabled = true; b.textContent = "Downloading…";
  try { const r = await send("POST", "/api/art/fetch", { url, collection: S.artCol || "" }); $("#art-link").value = ""; added([r.id]); }
  catch (e) { tell("Couldn't download that picture", e.message); }
  b.disabled = false; b.textContent = "Add";
};
$("#art-csv-open").onclick = () => $("#csv-win").classList.add("open");
$("#csv-close").onclick = () => $("#csv-win").classList.remove("open");
$("#csv-example").onclick = e => {
  e.preventDefault();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob(["title,artist,year,location,image\n"
    + '"Impression, Sunrise",Claude Monet,1872,"Musée Marmottan Monet, Paris",https://example.org/sunrise.jpg\n'
    + "Wheat Field with Cypresses,Vincent van Gogh,1889,The Met,https://example.org/cypresses.jpg\n"], { type: "text/csv" }));
  a.download = "inkdash-art-example.csv"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};
$("#art-csv").onchange = async () => {
  const f = $("#art-csv").files[0]; $("#art-csv").value = ""; if (!f) return;
  $("#csv-win").classList.remove("open");
  const fd = new FormData(); fd.append("file", f);
  toast("Downloading the pictures…");
  try {
    const r = await json(`/api/art/import?collection=${encodeURIComponent(S.artCol || "")}`, { method: "POST", body: fd });
    await loadArtLib(); renderArt();
    tell(`${r.added} artwork${r.added === 1 ? "" : "s"} added`, (r.skipped ? `${r.skipped} already in your art. ` : "")
      + (r.no_link ? `${r.no_link} without a picture link. ` : "")
      + (r.failed.length ? `Couldn't download: ` + r.failed.map(x => `${x.title} (${x.error})`).join("; ") : ""));
  } catch (e) { tell("Couldn't import that CSV", e.message); }
};
$("#art-link").addEventListener("keydown", e => { if (e.key === "Enter") $("#art-link-go").click(); });

// ---- the artwork editor: label first, then the picture; ‹ › save and move on
const SLIDERS = [["brightness", 0.5, 1.6, 0.01], ["contrast", 0.5, 2.0, 0.01], ["gamma", 0.4, 2.2, 0.01], ["sharpness", 0, 3, 0.05]];
const TONE_DEFAULTS = { brightness: 1.05, contrast: 1.1, gamma: 1.0, sharpness: 1.2, filter: "none", autocontrast: true };
$("#ae-sliders").innerHTML = SLIDERS.map(([k, mn, mx, st]) => `<div class="slider"><span>${k[0].toUpperCase() + k.slice(1)}</span><input type="range" min="${mn}" max="${mx}" step="${st}" data-adj="${k}"><span class="muted" data-val="${k}"></span></div>`).join("");
function setTones(adj) {
  SLIDERS.forEach(([k]) => { $(`[data-adj=${k}]`).value = adj[k]; $(`[data-val=${k}]`).textContent = (+adj[k]).toFixed(2); });
  $("#ae-filter").value = adj.filter; $("#ae-auto").checked = adj.autocontrast !== false;
}
function editorMode(kind) {
  $$("#modal [data-art-only]").forEach(el => el.hidden = kind !== "art");
  $$("#modal [data-photo-only]").forEach(el => el.hidden = kind !== "photo");
  $("#ae-d-l").textContent = kind === "photo" ? "When" : "Year";
}
function openArtEditor(id) {
  const a = S.art.artworks[id]; if (!a) return;
  const it = JSON.parse(JSON.stringify(a)); it.id = id;
  S.edit = { kind: "art", id, item: it, list: artInView() }; editorMode("art");
  setTones(Object.assign({}, TONE_DEFAULTS, it.adjust || {}));
  $("#ae-dither").value = it.dither || "floyd"; $("#ae-fit").value = it.fit || "contain"; $("#ae-caption").value = it.caption || "auto";
  $("#ae-t").value = it.title || ""; $("#ae-a").value = it.artist || ""; $("#ae-d").value = it.year || ""; $("#ae-m").value = it.place || "";
  $("#ae-t").placeholder = artTitle(a);
  $("#ae-title").textContent = artTitle(a);
  const pos = S.edit.list.indexOf(id);
  $("#ae-pos").textContent = pos >= 0 ? `${pos + 1} of ${S.edit.list.length}` : "";
  $("#ae-cols").innerHTML = Object.entries(S.art.collections).map(([cid, c]) => `<label><input type="checkbox" data-aecol="${esc(cid)}" ${(c.items || []).includes(id) ? "checked" : ""}> ${esc(c.name || cid)}</label>`).join("") || `<span class="muted">No collections yet.</span>`;
  $("#ae-src").removeAttribute("src"); $("#ae-preview").removeAttribute("src");
  $("#ae-status").textContent = "loading…";
  $("#ae-src").src = `/api/art/source.jpg?id=${encodeURIComponent(id)}`;
  S.cropOn = false; setCropMode(false); $("#ae-src").onload = drawCrop;
  $("#modal").classList.add("open");
  aePreview(true);
}
function aeCollect() {
  const it = S.edit.item;
  it.adjust = { filter: $("#ae-filter").value, autocontrast: $("#ae-auto").checked };
  SLIDERS.forEach(([k]) => { it.adjust[k] = +$(`[data-adj=${k}]`).value; $(`[data-val=${k}]`).textContent = it.adjust[k].toFixed(2); });
  it.dither = $("#ae-dither").value; it.fit = $("#ae-fit").value; it.caption = $("#ae-caption").value;
  const fields = S.edit.kind === "photo" ? [["title", "#ae-t"], ["date", "#ae-d"]] : [["title", "#ae-t"], ["artist", "#ae-a"], ["year", "#ae-d"], ["place", "#ae-m"]];
  for (const [k, sel] of fields) { const v = $(sel).value.trim(); if (v) it[k] = v; else delete it[k]; }
  return it;
}
let aeTimer = null, aeSeq = 0;
function aePreview(now) {
  clearTimeout(aeTimer);
  const seq = ++aeSeq, edit = S.edit;
  aeTimer = setTimeout(async () => {
    $("#ae-status").textContent = "rendering…";
    try { const r = edit.kind === "photo"
            ? await api(`/api/photos/render.png?w=${artW()}&h=${artH()}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ list: S.plist, asset: edit.id, item: aeCollect() }) })
            : await api(`/api/art/render.png?w=${artW()}&h=${artH()}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ artwork: aeCollect() }) });
          const url = URL.createObjectURL(await r.blob());
          if (seq !== aeSeq || edit !== S.edit) return;
          $("#ae-preview").src = url; $("#ae-status").textContent = ""; }
    catch (e) { if (seq === aeSeq) $("#ae-status").textContent = e.message; }
  }, now === true ? 0 : 350);
}
$$("#modal select, #modal input:not([data-aecol])").forEach(el => el.addEventListener("input", () => aePreview()));
async function aeSave() {
  if (S.edit.kind === "photo") {
    const it = aeCollect(), body = Object.fromEntries(Object.entries(it).filter(([k]) => k !== "id"));
    const r = await send("PUT", "/api/photos/item", { list: S.plist, asset: S.edit.id, item: body, hidden: $("#ae-leave-out").checked });
    const p = (S.photoItems || []).find(x => x.id === S.edit.id); if (p) { p.item = r.item; p.hidden = $("#ae-leave-out").checked; }
    if (r.list) S.photos.lists[S.plist] = r.list;
    return;
  }
  const it = aeCollect(), id = S.edit.id;
  const body = Object.fromEntries(Object.entries(it).filter(([k]) => !["id", "file"].includes(k)));
  S.art.artworks[id] = (await send("PUT", `/api/art/artworks/${encodeURIComponent(id)}`, body)).artwork;
  let changed = false;
  $$("[data-aecol]").forEach(cb => {
    const c = S.art.collections[cb.dataset.aecol], has = c.items.includes(id);
    if (cb.checked && !has) { c.items.push(id); changed = true; }
    if (!cb.checked && has) { c.items = c.items.filter(x => x !== id); changed = true; }
  });
  if (changed) await saveCols();
}
async function aeStep(d) {
  const list = S.edit.list, i = list.indexOf(S.edit.id);
  await aeSave();
  const next = list[(i + d + list.length) % list.length];
  if (S.edit.kind === "photo") { if (next) openPhotoEditor(next); return; }
  if (next) openArtEditor(next);
  renderArt();
}
$("#ae-prev").onclick = () => aeStep(-1);
$("#ae-next").onclick = () => aeStep(1);
document.addEventListener("keydown", e => {
  if (!$("#modal").classList.contains("open") || /INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "")) return;
  if (e.key === "ArrowLeft") aeStep(-1); if (e.key === "ArrowRight") aeStep(1); if (e.key === "Escape") $("#modal").classList.remove("open");
});
$("#ae-cancel").onclick = () => { $("#modal").classList.remove("open"); if (S.edit?.kind === "photo") loadPhotos(); };
$("#ae-save").onclick = async () => { await aeSave(); $("#modal").classList.remove("open"); if (S.edit.kind === "photo") loadPhotos(); else renderArt(); };
$("#ae-delete").onclick = () => { $("#modal").classList.remove("open"); deleteArtworks([S.edit.id]); };
// gone from the grid at once; deleted on the server (pictures too) when the undo time is up
function deleteArtworks(ids) {
  const keep = structuredClone(S.art);
  for (const id of ids) { delete S.art.artworks[id]; Object.values(S.art.collections).forEach(c => c.items = (c.items || []).filter(x => x !== id)); }
  S.artSel = null; renderArt();
  undoable(ids.length === 1 ? `Deleted “${artTitle(keep.artworks[ids[0]])}”` : `Deleted ${ids.length} artworks`,
    () => { S.art = keep; renderArt(); },
    async () => { for (const id of ids) await api(`/api/art/artworks/${encodeURIComponent(id)}`, { method: "DELETE", keepalive: true });
                  if ($("#art").classList.contains("active")) { await loadArtLib(); renderArt(); } });
}
$("#ae-tone-reset").onclick = () => { setTones(TONE_DEFAULTS); aePreview(); };
$("#ae-rot-l").onclick = () => { S.edit.item.rotate = ((S.edit.item.rotate || 0) + 270) % 360; aePreview(); };
$("#ae-rot-r").onclick = () => { S.edit.item.rotate = ((S.edit.item.rotate || 0) + 90) % 360; aePreview(); };
$("#ae-crop-reset").onclick = () => { delete S.edit.item.crop; setCropMode(false); aePreview(); };
// the crop box shows only while cropping, so the picture is plain the rest of the time
function setCropMode(on) {
  S.cropOn = on; $("#ae-crop").classList.toggle("primary", on); $("#ae-crop").textContent = on ? "Done" : "Crop";
  $("#ae-crop-hint").textContent = on ? "drag the corners" : ""; drawCrop();
}
$("#ae-crop").onclick = () => setCropMode(!S.cropOn);
$("#ae-fitx4").onclick = () => {
  // the largest box of the X4's shape (as held) centred on the picture
  const img = $("#ae-src"), portrait = (S.settings?.device?.orientation || "landscape").startsWith("portrait");
  const want = artW() / artH(), have = img.naturalWidth / img.naturalHeight;
  let w = 1, h = 1; if (have > want) w = want / have; else h = have / want;
  S.edit.item.crop = [(1 - w) / 2, (1 - h) / 2, (1 + w) / 2, (1 + h) / 2].map(v => +v.toFixed(4)); setCropMode(true); aePreview();
};
// While cropping, only the box's corners and inside take the pointer, so a finger anywhere
// else on the picture still scrolls the page.
function drawCrop() {
  const box = $("#crop-box"), img = $("#ae-src"), c = S.edit?.item.crop || [0, 0, 1, 1];
  box.hidden = $("#crop-shade").hidden = !S.cropOn;
  const W = img.clientWidth, H = img.clientHeight;
  Object.assign(box.style, { left: c[0] * W + "px", top: c[1] * H + "px", width: (c[2] - c[0]) * W + "px", height: (c[3] - c[1]) * H + "px" });
  // shade only what's cut away, inside the picture
  $("#crop-shade").style.clipPath = `polygon(evenodd, 0 0, ${W}px 0, ${W}px ${H}px, 0 ${H}px, 0 0, ${c[0] * W}px ${c[1] * H}px, ${c[0] * W}px ${c[3] * H}px, ${c[2] * W}px ${c[3] * H}px, ${c[2] * W}px ${c[1] * H}px, ${c[0] * W}px ${c[1] * H}px)`;
  Object.assign($("#crop-shade").style, { width: W + "px", height: H + "px" });
}
(() => {
  const box = $("#crop-box"); let drag = null;
  const pt = e => { const r = $("#ae-src").getBoundingClientRect(); return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height]; };
  const clamp = v => Math.min(1, Math.max(0, v));
  box.addEventListener("pointerdown", e => {
    e.preventDefault(); e.stopPropagation();
    drag = { h: e.target.dataset.h || "move", start: pt(e), crop: [...(S.edit.item.crop || [0, 0, 1, 1])] };
    box.setPointerCapture(e.pointerId);
  });
  box.addEventListener("pointermove", e => {
    if (!drag) return;
    const [x, y] = pt(e), [dx, dy] = [x - drag.start[0], y - drag.start[1]], c = [...drag.crop], min = 0.05;
    if (drag.h === "move") {
      const w = c[2] - c[0], h = c[3] - c[1];
      c[0] = clamp(Math.min(c[0] + dx, 1 - w)); c[1] = clamp(Math.min(c[1] + dy, 1 - h)); c[2] = c[0] + w; c[3] = c[1] + h;
    } else {
      if (drag.h.includes("w")) c[0] = clamp(Math.min(c[0] + dx, c[2] - min));
      if (drag.h.includes("e")) c[2] = clamp(Math.max(c[2] + dx, c[0] + min));
      if (drag.h.includes("n")) c[1] = clamp(Math.min(c[1] + dy, c[3] - min));
      if (drag.h.includes("s")) c[3] = clamp(Math.max(c[3] + dy, c[1] + min));
    }
    S.edit.item.crop = c.map(v => +v.toFixed(4)); drawCrop();
  });
  box.addEventListener("pointerup", () => {
    if (!drag) return; drag = null;
    const c = S.edit.item.crop; if (c && c[0] <= 0.001 && c[1] <= 0.001 && c[2] >= 0.999 && c[3] >= 0.999) delete S.edit.item.crop;
    aePreview();
  });
  window.addEventListener("resize", () => { if ($("#modal").classList.contains("open")) drawCrop(); });
})();

// ------------------------------------------------------------------ highlights: lists of rules
const KINDS = [["books", "Books"], ["articles", "Articles"], ["tweets", "Tweets"], ["podcasts", "Podcasts"], ["supplementals", "Supplementals"]];
async function openHighlights() {
  const r = await json("/api/highlight-lists");
  S.lists = r.lists; S.hlBooks = r.books; S.hlTags = r.tags;
  if (!S.list || !S.lists[S.list]) S.list = Object.keys(S.lists)[0] || null;
  renderLists();
}
function renderLists() {
  $("#list-chips").innerHTML = Object.entries(S.lists).map(([id, l]) => `<button class="chip-btn ${id === S.list ? "on" : ""}" data-list="${esc(id)}">${esc(l.name || id)}</button>`).join("")
    + `<button class="chip-btn add" id="list-new">+ New list</button>`;
  $$("[data-list]").forEach(b => b.onclick = () => { S.list = b.dataset.list; renderLists(); });
  $("#list-new").onclick = async () => {
    const name = await askText("New highlight list", ""); if (!name) return;
    let id = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "list";
    while (S.lists[id]) id += "-2";
    S.lists[id] = { name, source: "favorites", min_words: 6 }; S.list = id; renderLists();
  };
  const l = S.list ? S.lists[S.list] : null;
  $("#list-delete").hidden = !l || Object.keys(S.lists).length < 2;
  if (!l) { $("#list-form").innerHTML = ""; $("#hl-grid").innerHTML = ""; return; }
  const bookOpts = S.hlBooks.map(b => `<option value="${esc(b.title)}">${esc(b.author)}</option>`).join("");
  const chips = (k) => (l[k] || []).map((v, i) => `<span class="tag">${esc(v)}<button data-rm="${k}:${i}" title="Remove">✕</button></span>`).join("");
  $("#list-form").innerHTML = `
    <div class="grid2">
      <div class="field"><label class="f">Name</label><input type="text" data-l="name" value="${esc(l.name || "")}"></div>
      <div class="field"><label class="f">From</label><select data-l="source"><option value="favorites" ${l.source !== "all" ? "selected" : ""}>Favourites</option><option value="all" ${l.source === "all" ? "selected" : ""}>All highlights</option></select></div>
    </div>
    <div class="field"><label class="f">Kinds <span class="muted">none ticked: all</span></label><div class="wchips">${KINDS.map(([k, n]) => `<label><input type="checkbox" data-kind="${k}" ${(l.categories || []).includes(k) ? "checked" : ""}> ${n}</label>`).join("")}</div></div>
    <div class="grid2">
      <div class="field"><label class="f">Shortest</label><div class="inline"><input type="number" min="0" data-l="min_words" value="${esc(l.min_words ?? 6)}"><span class="muted" style="flex:0">words</span></div></div>
      <div class="field"><label class="f">Longest <span class="muted">0: any</span></label><div class="inline"><input type="number" min="0" data-l="max_words" value="${esc(l.max_words ?? 0)}"><span class="muted" style="flex:0">words</span></div></div>
    </div>
    <datalist id="dl-books">${bookOpts}</datalist><datalist id="dl-authors">${[...new Set(S.hlBooks.map(b => b.author).filter(Boolean))].map(a => `<option value="${esc(a)}">`).join("")}</datalist>
    <datalist id="dl-tags">${S.hlTags.map(t => `<option value="${esc(t)}">`).join("")}</datalist>
    ${[["books", "Only these books", "dl-books"], ["exclude_books", "Never these books", "dl-books"], ["authors", "Only these authors", "dl-authors"], ["tags", "Only highlights tagged in Readwise", "dl-tags"]].map(([k, label, dl]) =>
      `<div class="field"><label class="f">${label}</label><div class="tags-in">${chips(k)}<input type="text" list="${dl}" data-add="${k}" placeholder="Add…"></div></div>`).join("")}`;
  $$("#list-form [data-l]").forEach(i => i.oninput = () => { const k = i.dataset.l; l[k] = i.type === "number" ? +i.value : i.value; listChanged(); });
  $$("#list-form [data-kind]").forEach(i => i.onchange = () => { l.categories = $$("#list-form [data-kind]").filter(c => c.checked).map(c => c.dataset.kind); listChanged(); });
  $$("#list-form [data-add]").forEach(i => i.onchange = () => { const k = i.dataset.add, v = i.value.trim(); if (!v) return; l[k] = [...(l[k] || []), v]; renderLists(); listChanged(); });
  $$("#list-form [data-rm]").forEach(b => b.onclick = () => { const [k, n] = b.dataset.rm.split(":"); l[k].splice(+n, 1); renderLists(); listChanged(); });
  loadHighlights();
}
function listChanged() { $("#list-msg").innerHTML = `<span class="chip">unsaved</span>`; clearTimeout(S.lt); S.lt = setTimeout(loadHighlights, 600); }
$("#list-save").onclick = async () => {
  try { S.lists = (await send("PUT", "/api/highlight-lists", { lists: S.lists })).lists; flash($("#list-msg"), "saved"); renderLists(); setTimeout(loadSummary, 4000); }
  catch (e) { flash($("#list-msg"), e.message, "bad"); }
};
$("#list-delete").onclick = async () => {
  const before = structuredClone(S.lists), was = S.list, name = S.lists[S.list].name || S.list;
  delete S.lists[S.list]; S.list = null; $("#list-save").click();
  undoable(`Deleted the list “${name}”`, async () => { S.lists = before; S.list = was; $("#list-save").click(); });
};
// Which group a grid shows: one at a time, each with its count, so the hidden ones never
// mix in with what plays.
function viewSwitch(box, views, cur, onPick) {
  box.innerHTML = views.map(([k, name, n]) => `<button data-view="${k}" class="${k === cur ? "on" : ""}" ${n || k === cur || k === views[0][0] ? "" : "disabled"}>${name} <b>${n}</b></button>`).join("");
  box.querySelectorAll("[data-view]").forEach(b => b.onclick = () => onPick(b.dataset.view));
}
async function loadHighlights() {
  const l = S.lists?.[S.list]; if (!l) return;
  const grid = $("#hl-grid"), want = S.list;
  grid.innerHTML = `<p class="muted">Loading…</p>`;
  let r;
  try { r = await send("POST", "/api/highlights", l); } catch (e) { grid.innerHTML = `<div class="msg bad">${esc(e.message)}</div>`; return; }
  if (S.list !== want) return;
  S.hlR = r; renderHighlights();
}
// Searching looks through all three groups (text, book, author), each match marked with its group.
function renderHighlights() {
  const r = S.hlR, grid = $("#hl-grid"); if (!r) return;
  const q = $("#hl-q").value.trim().toLowerCase();
  const groups = { play: r.items.filter(h => !h.left_out && !h.hidden), hidden: r.items.filter(h => !h.left_out && h.hidden), out: r.items.filter(h => h.left_out) };
  if (!groups[S.hlView] || (S.hlView !== "play" && !groups[S.hlView].length)) S.hlView = "play";
  viewSwitch($("#hl-view"), [["play", "Shown", groups.play.length], ["hidden", "Hidden", groups.hidden.length], ["out", "Filtered", groups.out.length]],
    S.hlView, v => { S.hlView = v; renderHighlights(); });
  const hit = h => [h.text, h.title, h.author].some(x => (x || "").toLowerCase().includes(q));
  const items = q ? r.items.filter(hit) : groups[S.hlView];
  $("#hl-view").hidden = !!q;
  $("#hl-count").textContent = q ? `${items.length} found` : "Highlights";
  grid.innerHTML = items.slice(0, 300).map(h => h.left_out
    ? `<div class="hl out"><q>${esc(h.text) || "<i>(nothing to read)</i>"}</q><div class="help">${esc(short([h.title, h.author].filter(Boolean).join(" · "), 70))}</div>
      <div><span class="tag warn">${esc(h.left_out)}</span></div></div>`
    : `<div class="hl ${h.hidden ? "hidden" : ""}" data-hl="${esc(h.id)}">
      <q>${esc(h.text)}</q><div class="help">${esc(short([h.title, h.author].filter(Boolean).join(" · "), 70))}</div>
      <div class="help">${h.words} words${h.category ? " · " + esc(h.category) : ""}${h.hidden ? ' · <span class="tag">hidden</span>' : ""}</div></div>`).join("")
    + (items.length > 300 ? `<p class="muted">…and ${items.length - 300} more.</p>` : "")
    || `<p class="muted">${q ? "No highlight has that." : S.hlView === "play" ? "Nothing matches these rules." : "None."}</p>`;
  if (!q && S.hlView === "hidden") grid.insertAdjacentHTML("afterbegin", `<p class="help" style="grid-column:1/-1">Click one to bring it back.</p>`);
  $$("[data-hl]").forEach(el => el.onclick = async () => {
    const hidden = !el.classList.contains("hidden");
    el.classList.toggle("hidden", hidden); el.classList.add("going");
    await send("PUT", `/api/highlights/${encodeURIComponent(el.dataset.hl)}`, { hidden });
    clearTimeout(S.hlt); S.hlt = setTimeout(() => { loadHighlights(); setTimeout(loadSummary, 4000); }, 900);
  });
}

$("#hl-q").oninput = () => { clearTimeout(S.hlqT); S.hlqT = setTimeout(renderHighlights, 150); };

$("#restore-file").onchange = async () => {
  const f = $("#restore-file").files[0]; $("#restore-file").value = ""; if (!f) return;
  if (!(await ask(`Restore “${f.name}”?`, { body: "It replaces your settings, dashboards, lists and art with the backup's (the current files are kept in /config/data/backups). Keys and tokens stay as they are.", ok: "Restore" }))) return;
  const fd = new FormData(); fd.append("file", f);
  try { const r = await json("/api/restore", { method: "POST", body: fd });
        await tell("Restored", `${r.dashboards} dashboards, ${r.files} files, ${r.pictures} pictures.`); location.reload(); }
  catch (e) { tell("Couldn't restore that backup", e.message); }
};

// ------------------------------------------------------------------ photos: lists of Immich albums
const DAY = "on-this-day";
async function openPhotos() {
  $("#pl-grid").innerHTML = `<p class="muted">Loading…</p>`;
  const r = await json("/api/photos");
  S.photos = r;
  if (r.error) {
    $("#pl-chips").innerHTML = ""; $("#pl-form").innerHTML = `<div class="msg bad">${esc(r.error)}</div><p class="help"><a href="#" id="pl-conn">Connections</a></p>`;
    $("#pl-conn").onclick = e => { e.preventDefault(); openTab("conn"); };
    $("#pl-grid").innerHTML = ""; $("#pl-count").textContent = ""; $("#pl-save").hidden = $("#pl-delete").hidden = true; return;
  }
  $("#pl-save").hidden = false;
  renderPhotoLists();
}
function renderPhotoLists() {
  const lists = S.photos.lists, albums = S.photos.albums || [];
  // the album lists you make, then On this day, which is always there
  const chip = ([id, l]) => `<button class="chip-btn ${id === S.plist ? "on" : ""}" data-pl="${esc(id)}">${esc(l.name || id)}</button>`;
  $("#pl-chips").innerHTML = Object.entries(lists).filter(([id]) => id !== DAY).map(chip).join("")
    + `<button class="chip-btn add" id="pl-new">+ New list</button><span class="sep"></span>` + chip([DAY, lists[DAY]]);
  $$("[data-pl]").forEach(b => b.onclick = () => { S.plist = b.dataset.pl; renderPhotoLists(); });
  $("#pl-new").onclick = async () => {
    const name = await askText("New photo list", ""); if (!name) return;
    let id = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "photos";
    while (lists[id]) id += "-2";
    lists[id] = { name, albums: [], order: "shuffle", defaults: { fit: "contain", caption: "auto", dither: "floyd" } }; S.plist = id; renderPhotoLists(); plChanged();
  };
  if (!lists[S.plist]) S.plist = Object.keys(lists)[0];
  const l = lists[S.plist], day = S.plist === DAY;
  $("#pl-delete").hidden = day; $("#pl-save").textContent = day ? "Save" : "Save list";
  const df = l.defaults = l.defaults || {};
  const sel = (k, opts, v) => `<select data-d="${k}">${opts.map(([o, n]) => `<option value="${o}" ${o === v ? "selected" : ""}>${n}</option>`).join("")}</select>`;
  $("#pl-form").innerHTML = (day ? `<p class="help">Photos taken today in earlier years, from your whole library. A day without any shows the days around it.</p>` : `
    <div class="grid2">
      <div class="field"><label class="f">Name</label><input type="text" data-p="name" value="${esc(l.name || "")}"></div>
      <div class="field"><label class="f">Order</label><select data-p="order">${[["shuffle", "Shuffled"], ["newest", "Newest first"], ["oldest", "Oldest first"]].map(([v, n]) => `<option value="${v}" ${l.order === v ? "selected" : ""}>${n}</option>`).join("")}</select></div>
    </div>
    <div class="field"><label class="f">Albums</label><div class="row" style="flex-wrap:wrap">${(l.albums || []).map(id => {
        const a = albums.find(x => x.id === id);
        return `<span class="chip">${esc(a ? a.name : "an album no longer in Immich")}${a ? ` <span class="muted">${a.count}</span>` : ""}</span>`; }).join("") || `<span class="muted">None yet.</span>`}
      <button class="small" id="pl-albums">${(l.albums || []).length ? "Change albums…" : "Choose albums…"}</button></div></div>`) + `
    <div class="field"><label class="f">Every photo, unless you change it</label><div class="grid4">
      <label class="sub">Fit${sel("fit", [["contain", "Whole photo"], ["cover", "Fill the screen"]], df.fit || "contain")}</label>
      <label class="sub">Label${sel("caption", [["auto", "Beside, or below"], ["side", "Beside"], ["below", "Below"], ["none", "None"]], df.caption || "auto")}</label>
      <label class="sub">Dithering${sel("dither", [["floyd", "Smooth"], ["atkinson", "Crisp"], ["ordered", "Print-like"], ["none", "Flat tones"]], df.dither || "floyd")}</label>
      <label class="sub">Colour filter${sel("filter", [["none", "None"], ["red", "Red"], ["orange", "Orange"], ["yellow", "Yellow"], ["green", "Green"], ["blue", "Blue"]], df.adjust?.filter || "none")}</label></div></div>`;
  $$("#pl-form [data-p]").forEach(i => i.onchange = () => { const k = i.dataset.p; l[k] = i.value.trim(); plChanged(); });
  $$("#pl-form [data-d]").forEach(i => i.onchange = () => { const k = i.dataset.d;
    if (k === "filter") df.adjust = { ...(df.adjust || { autocontrast: true }), filter: i.value }; else df[k] = i.value; plChanged(); });
  if (!day) $("#pl-albums").onclick = () => openAlbums(l);
  loadPhotos();
}
function plChanged() { $("#pl-msg").innerHTML = `<span class="chip">unsaved</span>`; clearTimeout(S.plt); S.plt = setTimeout(loadPhotos, 500); }
$("#pl-save").onclick = async () => {
  try { S.photos.lists = (await send("PUT", "/api/photos/lists", { lists: S.photos.lists })).lists; flash($("#pl-msg"), "saved"); S.templates = null; renderPhotoLists(); setTimeout(loadSummary, 4000); }
  catch (e) { flash($("#pl-msg"), e.message, "bad"); }
};
$("#pl-delete").onclick = async () => {
  const before = structuredClone(S.photos.lists), was = S.plist, name = S.photos.lists[S.plist].name || S.plist;
  delete S.photos.lists[S.plist]; S.plist = null; $("#pl-save").click();
  undoable(`Deleted the list “${name}”`, async () => { S.photos.lists = before; S.plist = was; $("#pl-save").click(); });
};
function openPhotoEditor(id) {
  const p = (S.photoItems || []).find(x => x.id === id); if (!p) return;
  const it = JSON.parse(JSON.stringify(p.item)); it.id = id;
  S.edit = { kind: "photo", id, item: it, list: S.photoView || [] }; editorMode("photo");
  setTones(Object.assign({}, TONE_DEFAULTS, it.adjust || {}));
  $("#ae-dither").value = it.dither || "floyd"; $("#ae-fit").value = it.fit || "contain"; $("#ae-caption").value = it.caption || "auto";
  $("#ae-t").value = it.title || ""; $("#ae-d").value = it.date || "";
  $("#ae-t").placeholder = p.label.title || ""; $("#ae-d").placeholder = p.label.date || p.taken || "";
  $("#ae-title").textContent = p.label.title || p.taken || "Photo";
  const pos = S.edit.list.indexOf(id); $("#ae-pos").textContent = pos >= 0 ? `${pos + 1} of ${S.edit.list.length}` : "";
  $("#ae-leave-out").checked = !!p.hidden;
  $("#ae-src").removeAttribute("src"); $("#ae-preview").removeAttribute("src"); $("#ae-status").textContent = "loading…";
  $("#ae-src").src = `/api/photos/source/${id}.jpg`;
  S.cropOn = false; setCropMode(false); $("#ae-src").onload = drawCrop;
  $("#modal").classList.add("open");
  aePreview(true);
}
// Albums are chosen in a window and only change when you confirm it.
function openAlbums(l) {
  const albums = S.photos.albums || [], pick = new Set(l.albums || []);
  $("#aw-title").textContent = `Albums for “${l.name || S.plist}”`;
  $("#aw-cards").innerHTML = albums.map(a => `<label class="card album-card ${pick.has(a.id) ? "picked" : ""}" data-aw="${esc(a.id)}">
      ${a.cover ? `<img loading="lazy" src="/api/photos/thumb/${esc(a.cover)}.jpg" alt="">` : `<div class="thumb blank"></div>`}
      <div class="row"><input type="checkbox" ${pick.has(a.id) ? "checked" : ""}><b class="grow">${esc(a.name)}</b><span class="muted">${a.count}</span></div></label>`).join("")
    || `<p class="muted">No albums in Immich.</p>`;
  $$("[data-aw] input").forEach(c => c.onchange = () => { const id = c.closest("[data-aw]").dataset.aw;
    c.checked ? pick.add(id) : pick.delete(id); c.closest("[data-aw]").classList.toggle("picked", c.checked); });
  $("#aw-ok").onclick = () => { l.albums = albums.map(a => a.id).filter(id => pick.has(id)).concat((l.albums || []).filter(id => !albums.some(a => a.id === id) && pick.has(id)));
    $("#albums-win").classList.remove("open"); renderPhotoLists(); plChanged(); };
  $("#albums-win").classList.add("open");
}
$("#aw-close").onclick = () => $("#albums-win").classList.remove("open");
async function loadPhotos() {
  const l = S.photos?.lists?.[S.plist]; if (!l) return;
  const grid = $("#pl-grid"), want = S.plist;
  if (S.plist !== DAY && !(l.albums || []).length) { grid.innerHTML = `<p class="muted">Choose albums above.</p>`; $("#pl-count").textContent = ""; return; }
  grid.innerHTML = `<p class="muted">Loading…</p>`;
  let r;
  try { r = await send("POST", "/api/photos/assets", l); } catch (e) { grid.innerHTML = `<div class="msg bad">${esc(e.message)}</div>`; return; }
  if (S.plist !== want) return;
  const out = r.items.filter(x => x.hidden);
  if (S.plView === "out" && !out.length) S.plView = "play";
  viewSwitch($("#pl-view"), [["play", "Shown", r.count], ["out", "Hidden", out.length]], S.plView || "play", v => { S.plView = v; loadPhotos(); });
  const items = S.plView === "out" ? out : r.items.filter(x => !x.hidden);
  S.photoItems = r.items; S.photoView = items.map(x => x.id);
  const pr = r.progress, waiting = r.items.filter(x => !x.stored).length;
  $("#pl-count").textContent = "Photos"
    + (waiting ? ` · ${pr.running ? `downloading to the server (${pr.done} of ${pr.total})` : `${waiting} not on the server yet`}` : "");
  // while photos come down to the server only the count moves; the grid stays as it is
  if (waiting && !S.plPoll) S.plPoll = setInterval(async () => {
    if (!$("#photos").classList.contains("active")) { clearInterval(S.plPoll); S.plPoll = null; return; }
    let pr; try { pr = await json("/api/photos/progress"); } catch (e) { return; }
    $("#pl-count").textContent = "Photos" + (pr.running ? ` · downloading to the server (${pr.done} of ${pr.total})` : "");
    if (!pr.running) { clearInterval(S.plPoll); S.plPoll = null; }
  }, 4000);
  // each picture's address has the list's settings and that photo's own, not the whole list
  const rules = id => encodeURIComponent(JSON.stringify({ albums: l.albums, source: l.source, defaults: l.defaults, photos: l.photos?.[id] ? { [id]: l.photos[id] } : {} }));
  grid.innerHTML = items.slice(0, 200).map(x => `<div class="card artitem ${x.hidden ? "hidden" : ""}" data-photo="${esc(x.id)}">
      <img loading="lazy" src="/api/photos/render/${esc(x.id)}.png?rules=${rules(x.id)}&scale=0.4" alt="">
      <div class="art-cap">${esc([x.label.title, x.label.date].filter(Boolean).join(" · ") || x.taken)}</div>
      <div class="art-tags">${x.changed ? '<span class="tag">edited</span>' : ""}${x.hidden ? '<span class="tag">hidden</span>' : ""}</div></div>`).join("")
    + (items.length > 200 ? `<p class="muted">…and ${items.length - 200} more.</p>` : "") || `<p class="muted">${S.plist === DAY ? "No photos around this day in earlier years." : "No photos in these albums."}</p>`;
  $$("[data-photo]").forEach(el => el.onclick = async () => {
    if (!S.photos.lists[S.plist] || $("#pl-msg").textContent.includes("unsaved")) { toast("Save the list first", "bad"); return; }
    openPhotoEditor(el.dataset.photo);
  });
}

