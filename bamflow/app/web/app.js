const $ = id => document.getElementById(id);
const FROM_3MF = "";
const OPTIONS = ["bed_leveling", "flow_cali", "vibration_cali", "layer_inspect", "timelapse"];
const TABS = { print: "print", pipeline: "pipeline-page", filament: "filament", account: "account" };
let meta = {}, model = null, trays = [], mapping = [], plate = 1, previewId = 0;

// --- helpers ---

async function api(path, opts = {}) {
  if (opts.json !== undefined) {
    opts = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(opts.json) };
  }
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}
function esc(s) { return String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function show(id, visible) { $(id).classList.toggle("hidden", !visible); }
function showError(err, id = "error") { $(id).textContent = err ? tr(String(err.message || err)) : ""; }
// Unchanged content is kept, so polling does not reset focus or images.
function render(el, html) { if (el.rendered !== html) { el.rendered = html; el.innerHTML = html; } }
function color(c) { return /^#[0-9a-f]{6}/i.test(c || "") ? `style="--c:${c.slice(0, 7)}"` : ""; }
function swatch(c) { return color(c) && `<span class="swatch" ${color(c)}></span>`; }
function fill(select, values, selected, emptyLabel) {
  select.innerHTML = "";
  if (emptyLabel !== undefined) select.add(new Option(emptyLabel, ""));
  for (const v of values) select.add(typeof v === "string" ? new Option(v, v) : new Option(v.label, v.value));
  if (selected !== undefined && [...select.options].some(o => o.value === selected)) select.value = selected;
}
function fmtTime(s) { const m = Math.round(s / 60); return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`; }

// --- tabs ---

function openTab(name) {
  if (!TABS[name]) name = "print";
  for (const [tab, panel] of Object.entries(TABS)) {
    $(`tab-${tab}`).setAttribute("aria-selected", tab === name);
    $(`tab-${tab}`).tabIndex = tab === name ? 0 : -1;
    $(panel).hidden = tab !== name;
  }
  history.replaceState(null, "", `#${name}`);
  poll();
}
Object.keys(TABS).forEach((name, i, all) => {
  $(`tab-${name}`).onclick = () => openTab(name);
  $(`tab-${name}`).onkeydown = e => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!step) return;
    const next = all[(i + step + all.length) % all.length];
    openTab(next);
    $(`tab-${next}`).focus();
  };
});

// --- account and presets ---

async function loadMeta() {
  meta = await api("api/meta");
  $("version").textContent = meta.version;
  const c = meta.cloud;
  $("cloud-status").textContent = c.logged_in ? t("Logged in as {email}", c)
    : t("Not logged in. Needed for synced presets, MakerWorld downloads and the filament library.");
  show("cloud-login", !c.logged_in && !c.pending);
  show("cloud-code", !!c.pending);
  $("code-label").textContent = t(c.pending === "tfa" ? "Authenticator code" : "Code from e-mail");
  show("logout-btn", c.logged_in);
  $("mw-fav").disabled = !c.logged_in;
  loadFilaments();
  fill($("printer"), meta.printers.map(p => ({ value: p.serial, label: p.name })), meta.settings.printer);
  fill($("bed"), meta.bed_types, "", t("Default"));
  fill($("machine"), await api("api/presets?type=machine"), meta.settings.machine);
  if (!meta.settings.machine) selectMachine();
  await loadPresets();
}

// The machine preset is inside the collapsed settings, so it follows the printer.
function selectMachine() {
  const type = meta.printers.find(p => p.serial === $("printer").value)?.device_type || "";
  const name = `Bambu Lab ${{ X1C: "X1 Carbon", A1MINI: "A1 mini" }[type] || type} 0.4 nozzle`;
  if ([...$("machine").options].some(o => o.value === name)) $("machine").value = name;
}

async function loadPresets() {
  const m = encodeURIComponent($("machine").value);
  const is3mf = model?.kind === "3mf";
  const empty = is3mf ? t("From 3MF") : undefined;
  const [processes, filaments] = await Promise.all(["process", "filament"].map(p => api(`api/presets?type=${p}&machine=${m}`)));
  fill($("process"), processes, is3mf ? FROM_3MF : meta.settings.process, empty);
  $("filaments").innerHTML = `<div class="row">${(is3mf ? model.filaments : [{}]).map((f, i) =>
    `<div><label for="fil-${i}">${is3mf ? `${t("Filament {n}", { n: i + 1 })} ${swatch(f.color)} ${esc(f.preset)}` : t("Filament")}</label>` +
    `<select class="fil" id="fil-${i}"></select></div>`).join("")}</div>`;
  // An STL has no filament of its own: the choice must be visible.
  $(is3mf ? "fil-more" : "fil-main").append($("filaments"));
  document.querySelectorAll(".fil").forEach(s => {
    fill(s, filaments, is3mf ? FROM_3MF : meta.settings.filament, empty);
    s.onchange = loadMapping;
  });
  summarize();
  await loadMapping();
}
function summarize() {
  const label = id => $(id).selectedOptions[0]?.text || "";
  $("summary").textContent = [label("machine"), `${label("process")}${model?.kind === "3mf" && !$("process").value ? `: ${model.process}` : ""}`,
    `${t("Bed type")}: ${label("bed")}`].join(" · ");
}
function filamentRefs() { return [...document.querySelectorAll(".fil")].map(s => s.value); }

$("machine").onchange = () => loadPresets().catch(showError);
$("process").onchange = $("bed").onchange = summarize;
$("printer").onchange = () => { selectMachine(); loadPresets().catch(showError); };
$("ams-btn").onclick = () => loadMapping();
$("defaults-btn").onclick = async e => {
  showError("");
  try {
    const body = { printer: $("printer").value, machine: $("machine").value };
    if ($("process").value) body.process = $("process").value;
    if (filamentRefs()[0]) body.filament = filamentRefs()[0];
    meta.settings = await api("api/settings", { json: body });
    e.target.textContent = t("Saved.");
    setTimeout(() => { e.target.textContent = t("Save as defaults"); }, 2000);
  } catch (err) { showError(err); }
};

function accountForm(id, request) {
  $(id).onsubmit = async e => {
    e.preventDefault();
    showError("", "cloud-error");
    try { await request(); await loadMeta(); } catch (err) { showError(err, "cloud-error"); }
  };
}
accountForm("cloud-login", async () => {
  await api("api/cloud/login", { json: { email: $("email").value, password: $("password").value, region: $("region").value } });
  $("password").value = "";
});
accountForm("cloud-code", async () => { await api("api/cloud/code", { json: { code: $("code").value } }); $("code").value = ""; });
$("logout-btn").onclick = async () => { await api("api/cloud/logout", { json: {} }); await loadMeta(); };

// --- model ---

async function loadModel(status, request) {
  showError("");
  $("model-info").textContent = t(status);
  try { showModel(await request()); } catch (err) { showError(err); $("model-info").textContent = ""; }
}
function showModel(info) {
  model = info;
  $("model-info").innerHTML = `<b>${esc(info.file)}</b>` + (info.kind === "3mf"
    ? ` <span class="muted">${esc(info.machine)} · ${t("{n} plate(s)", { n: info.plates })}</span> ${info.filaments.map(f => swatch(f.color)).join(" ")}` : "");
  $("copies").value = 1;
  render($("plates"), info.plates < 2 ? "" : info.plate_names.map((name, i) => `<label class="chip">
    <input type="radio" name="plate" value="${i + 1}" ${i ? "" : "checked"}>` +
    (info.plate_images[i] ? `<img alt="" src="api/files/${info.file_id}/image?plate=${i + 1}">` : "") +
    `<b>${t("Plate")} ${i + 1}</b>${esc(name)}</label>`).join(""));
  show("steps", true);
  selectPlate(1);
  loadPresets().catch(showError);
}
async function selectPlate(n) {
  plate = n;
  const id = ++previewId, file = `api/files/${model.file_id}`, stl = model.kind === "stl";
  show("viewer", true);
  $("viewer-status").textContent = t("Loading 3D preview…");
  if (!stl) {
    const img = new Image();
    img.alt = "";
    img.onerror = () => img.remove();
    img.src = `${file}/image?plate=${n}`;
    $("viewer").replaceChildren(img);
  }
  try {
    const viewer = await import("./viewer.js");
    const content = await viewer.load(stl ? `${file}/stl` : `${file}/mesh?plate=${n}`, stl);
    if (id !== previewId) return;
    const size = viewer.show($("viewer"), content);
    $("viewer-status").textContent = `${size.join(" × ")} mm · ${t("Drag to rotate, scroll or pinch to zoom.")}`;
  } catch (err) {
    if (id !== previewId) return;
    show("viewer", !stl);
    $("viewer-status").textContent = t("3D preview not available: {error}", { error: tr(err.message) });
  }
}
$("plates").onchange = e => selectPlate(+e.target.value);

function uploadFile(file) {
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  loadModel("Uploading…", () => api("api/upload", { method: "POST", body }));
}
$("file").onchange = e => { uploadFile(e.target.files[0]); e.target.value = ""; };
$("drop").ondragover = e => { e.preventDefault(); $("drop").classList.add("over"); };
$("drop").ondragleave = () => $("drop").classList.remove("over");
$("drop").ondrop = e => { e.preventDefault(); $("drop").classList.remove("over"); uploadFile(e.dataTransfer.files[0]); };
$("mw-url-form").onsubmit = e => {
  e.preventDefault();
  loadModel("Downloading from MakerWorld…", () => api("api/makerworld", { json: { url: $("mw-url").value } }));
};

// --- AMS mapping ---

async function loadMapping() {
  if (!model || !$("printer").value) return;
  try {
    const q = new URLSearchParams({ file_id: model.file_id, printer: $("printer").value, filament: filamentRefs()[0] || "" });
    const r = await api(`api/mapping?${q}`);
    trays = r.trays; mapping = r.suggestion;
    renderMapping(r.filaments);
  } catch (err) { $("mapping").textContent = `AMS: ${tr(err.message)}`; $("mapping-warning").textContent = ""; }
}
function trayLabel(tray) { return tray.slot === "external" ? t("External") : tray.label; }
function renderMapping(filaments) {
  $("mapping").innerHTML = filaments.map((f, i) => `<div class="map-row" role="radiogroup" aria-labelledby="map-${i}">
    <div id="map-${i}">${swatch(f.color)} <b>${t("Filament {n}", { n: i + 1 })}</b> ${esc(f.type)}</div><div class="trays">` +
    trays.map((tray, k) => `<label class="chip" title="${esc(tray.name)}"><input type="radio" name="map-${i}" data-i="${i}" value="${k}"
      ${mapping[i] === tray.slot ? "checked" : ""} ${tray.empty ? "disabled" : ""}><span class="spool" ${color(tray.color)}></span>
      <b>${esc(tray.empty ? t("empty") : tray.type)}</b><span class="muted">${esc(trayLabel(tray))}</span></label>`).join("") +
    `</div></div>`).join("") + (trays.length ? "" : `<p class="warn">${t("No AMS trays found.")}</p>`);
  $("mapping").onchange = e => { mapping[+e.target.dataset.i] = trays[+e.target.value].slot; warnMapping(filaments); };
  warnMapping(filaments);
}
// Different colors on one tray are printed in a single color.
function warnMapping(filaments) {
  const users = new Map();
  filaments.forEach((f, i) => { if (mapping[i] != null) users.set(mapping[i], [...users.get(mapping[i]) || [], i]); });
  $("mapping-warning").textContent = [...users]
    .filter(([, ids]) => new Set(ids.map(i => (filaments[i].color || "").toUpperCase())).size > 1)
    .map(([slot, ids]) => t("⚠ Filaments {ids} have different colors but use the same tray ({tray}): printed in one color.",
      { ids: ids.map(i => i + 1).join(", "), tray: trayLabel(trays.find(tray => tray.slot === slot)) }))
    .concat(trays.length && filaments.some((f, i) => mapping[i] == null) ? t("Choose a tray.") : []).join(" ");
}

// --- slice jobs ---

document.querySelectorAll("[data-submit]").forEach(button => button.onclick = async () => {
  showError("");
  button.disabled = true;
  try {
    await api("api/jobs", { json: {
      file_id: model.file_id, printer: $("printer").value, machine: $("machine").value, process: $("process").value,
      filaments: filamentRefs(), bed_type: $("bed").value, plate, copies: +$("copies").value, print: button.dataset.submit, mapping,
      options: Object.fromEntries(OPTIONS.map(k => [k, $(`opt-${k}`).checked])),
    } });
    openTab("pipeline");
  } catch (err) { showError(err); }
  button.disabled = false;
});

function thumb(src) { return `<img class="thumb" alt="" src="${src}" onerror="this.style.visibility='hidden'">`; }
function facts(...parts) { return `<div class="facts muted">${parts.filter(Boolean).map(p => `<span>${p}</span>`).join("")}</div>`; }

async function loadJobs() {
  const jobs = await api("api/jobs");
  render($("jobs"), jobs.map(j => {
    const r = j.report, busy = !["done", "error"].includes(j.state);
    return `<div class="item">${thumb(`api/files/${esc(j.file_id)}/image?plate=${j.plate}`)}<div><b>${esc(j.file)}</b>
      <span class="state">${t(j.state)}</span>` + (busy ? `<progress max="100" value="${j.progress}"></progress>` : "") +
      `<div class="${j.state === "error" ? "err" : "muted"}">${esc(tr(j.message))}</div>` +
      (j.warnings || []).map(w => `<div class="warn">⚠ ${esc(tr(w))}</div>`).join("") +
      (r ? facts(t("{n} plate(s)", { n: r.plates.length }), t("{n} object(s)", { n: r.plates.reduce((n, p) => n + p.objects, 0) }),
        fmtTime(r.prediction_s), `${r.weight_g} g`) : "") +
      (j.output ? `<a href="api/jobs/${j.id}/download">${t("Download")}</a>` : "") + `</div>` +
      (j.output && !busy ? `<button class="secondary" data-requeue="${j.id}">${t("Add to pipeline")}</button>` : "") + `</div>`;
  }).join("") || `<p class="muted">${t("No jobs yet.")}</p>`);
}

// --- pipeline ---

async function loadPipeline() {
  const queues = await api("api/pipeline");
  const waiting = queues.reduce((n, q) => n + q.items.length, 0);
  $("badge").textContent = waiting;
  show("badge", waiting);
  if ($("pipeline-page").hidden) return;
  const live = await Promise.all(queues.map(q => api(`api/printers/${q.serial}/status`).catch(() => ({}))));
  const item = (q, i, action) => `<div class="item">${i.image ? thumb(`api/pipeline/${q.serial}/${i.id}/image`) : ""}<div><b>${esc(i.name)}</b>` +
    facts(t("plate {n}", { n: i.plate }), t("{n} object(s)", { n: i.objects }), fmtTime(i.prediction_s), `${i.weight_g} g`) + `</div>${action}</div>`;
  render($("pipeline"), queues.map((q, n) => {
    const s = live[n], active = ["prepare", "running", "pause", "slicing"].includes(s.print_status);
    return `<section><div class="head"><h2>${esc(q.name)}</h2><span class="state">${t(s.print_status || "unknown")}</span></div>` +
      facts(s.nozzle_temp && t("Nozzle {t} °C", { t: Math.round(s.nozzle_temp) }), s.bed_temp && t("Bed {t} °C", { t: Math.round(s.bed_temp) })) +
      (q.current || active ? `<div class="now">` + (q.current ? item(q, q.current, `<span class="state">${t(q.current.state)}</span>`)
        : `<b>${esc(s.subtask_name || "")}</b>`) +
        (active ? `<progress max="100" value="${+s.print_progress || 0}"></progress>` + facts(`${Math.round(s.print_progress || 0)} %`,
          s.remaining_s != null && t("{time} left", { time: fmtTime(s.remaining_s) }),
          +s.total_layers && t("Layer {a} / {b}", { a: s.current_layer ?? 0, b: s.total_layers })) : "") + `</div>` : "") +
      (q.error ? `<p class="err">${t("halted")}: ${esc(tr(q.error))}</p>` : "") +
      (!q.current && q.items.length ? `<button class="release" data-release="${q.serial}" ${active ? "disabled" : ""}>` +
        `${t(q.error ? "Plate is empty: resume with next" : "Plate is empty: print next")}</button>` : "") +
      (q.items.map(i => item(q, i, `<button class="secondary" data-remove="${q.serial}/${i.id}">${t("Remove")}</button>`)).join("") ||
        `<p class="muted">${t("Nothing is waiting.")}</p>`) + `</section>`;
  }).join("") || `<section>${t("No printer found in the Bambu Lab integration.")}</section>`);
}
$("pipeline-page").onclick = async e => {
  const button = e.target.closest("button"), d = button?.dataset;
  const request = d?.release ? [`api/pipeline/${d.release}/release`, { json: {} }]
    : d?.remove ? [`api/pipeline/${d.remove}`, { method: "DELETE" }]
    : d?.requeue ? [`api/jobs/${d.requeue}/print`, { json: { printer: $("printer").value } }] : null;
  if (!request) return;
  showError("", "pipeline-error");
  button.disabled = true;
  try { await api(...request); } catch (err) { showError(err, "pipeline-error"); }
  button.disabled = false;
  poll();
};

function poll() {
  loadPipeline().catch(() => {});
  if (!$("pipeline-page").hidden) loadJobs().catch(() => {});
}

// --- filament library ---

async function loadFilaments() {
  $("spools").innerHTML = "";
  if (!meta.cloud.logged_in) { $("spool-status").textContent = t("Needs the Bambu login (tab Account)."); return; }
  try {
    const spools = await api("api/filaments");
    $("spool-status").textContent = t("{n} spool(s) in the Bambu account", { n: spools.length });
    $("spools").innerHTML = spools.map(s => `<div class="spool-card"><span class="spool big" ${color(s.color)}></span><div>
      <b>${esc(s.name)}</b> <span class="muted">${esc(s.vendor)} · ${esc(s.type)}</span>
      <progress max="${s.total_g || 1}" value="${s.net_g}"></progress>${t("{net} of {total} g left", { net: s.net_g, total: s.total_g })}
      <div class="muted">${esc(s.note)}</div></div></div>`).join("");
  } catch (err) { $("spool-status").textContent = tr(err.message); }
}
$("spool-btn").onclick = loadFilaments;

// --- MakerWorld ---

let mwOffset = 0, mwFavorites = false;
function mwCard(cover, title, detail, onclick) {
  const b = document.createElement("button");
  b.innerHTML = `<img loading="lazy" referrerpolicy="no-referrer" alt="" src="${esc(cover)}"><br><b>${esc(title)}</b><br><span class="muted">${esc(detail)}</span>`;
  b.onclick = onclick;
  $("mw-results").append(b);
}
async function mwSearch(more) {
  if (!more) { mwOffset = 0; $("mw-results").innerHTML = ""; }
  $("mw-status").textContent = t("Loading…");
  try {
    const r = await api(mwFavorites ? `api/makerworld/favorites?offset=${mwOffset}`
      : `api/makerworld/search?${new URLSearchParams({ q: $("mw-q").value, offset: mwOffset })}`);
    r.hits.forEach(h => mwCard(h.cover, h.title, `${h.creator} · ${t("{n} downloads", { n: h.downloads.toLocaleString() })}`, () => mwProfiles(h)));
    mwOffset += r.hits.length;
    $("mw-status").textContent = t("{n} models", { n: r.total.toLocaleString() }) +
      (meta.cloud.logged_in ? "" : ` · ${t("downloading needs the Bambu login")}`);
    show("mw-more", r.hits.length && mwOffset < r.total);
  } catch (err) { $("mw-status").textContent = tr(err.message); }
}
async function mwProfiles(hit) {
  $("mw-status").textContent = t("Loading print profiles…");
  try {
    const profiles = await api(`api/makerworld/design/${hit.id}`);
    $("mw-results").innerHTML = "";
    show("mw-more", false);
    $("mw-status").textContent = t("{title}: choose a print profile", hit);
    profiles.forEach(p => mwCard(p.cover, p.title, `${fmtTime(p.prediction_s)} · ${p.weight_g} g · ${t("{n} filament(s)", { n: p.materials })}`, () => {
      $("mw-url").value = `https://makerworld.com/en/models/${hit.id}#profileId-${p.profile_id}`;
      $("mw").close();
      $("mw-url-form").requestSubmit();
    }));
  } catch (err) { $("mw-status").textContent = tr(err.message); }
}
$("mw-search-btn").onclick = () => $("mw").showModal();
$("mw-close").onclick = () => $("mw").close();
$("mw-form").onsubmit = e => { e.preventDefault(); mwFavorites = false; mwSearch(false); };
$("mw-fav").onclick = () => { mwFavorites = true; mwSearch(false); };
$("mw-more").onclick = () => mwSearch(true);

openTab(location.hash.slice(1));
loadMeta().catch(showError);
setInterval(poll, 3000);
