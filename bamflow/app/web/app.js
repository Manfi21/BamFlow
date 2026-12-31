const $ = id => document.getElementById(id);
const FROM_3MF = "";
const OPTIONS = ["bed_leveling", "flow_cali", "vibration_cali", "layer_inspect", "timelapse"], MAIN_OPTIONS = ["bed_leveling", "timelapse"];
const TABS = { print: "print", pipeline: "pipeline-page", filament: "filament", presets: "presets", files: "files", account: "account", log: "log" };
let meta = {}, model = null, trays = [], mapping = [], plate = 1, previewId = 0;

// --- helpers ---

async function api(path, opts = {}) {
  if (opts.json !== undefined) {
    opts = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(opts.json) };
  }
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.error || `HTTP ${r.status}`), { confirm: data.confirm });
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
  for (const v of values) select.add(typeof v === "string" ? new Option(v.replace(/^own:/, "★ "), v) : new Option(v.label, v.value));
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
  if (name === "files") loadFiles();
  if (name === "account") { loadSwitches().catch(switchError); loadNotify().catch(notifyError); }
  if (name === "presets") { loadOwn().catch(ownError); loadDefaults().catch(defError); }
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
  $("cloud-status").textContent = c.own ? t("Logged in as {email}", c)
    : c.logged_in ? t("Logged in as {email} through the Bambu Lab integration", c)
    : c.expired ? t("The Bambu login has expired. Please log in again.")
    : t("Not logged in. Needed for synced presets, MakerWorld downloads and the filament library.");
  show("cloud-login-box", !c.own);
  $("cloud-login-box").open = !c.logged_in && !c.pending;
  show("cloud-code", !!c.pending);
  $("code-label").textContent = t(c.pending === "tfa" ? "Authenticator code" : "Code from e-mail");
  show("logout-btn", c.own);
  $("mw-fav").disabled = !c.logged_in;
  loadFilaments();
  fill($("printer"), meta.printers.map(p => ({ value: p.serial, label: p.name })), meta.settings.printer);
  fill($("bed"), meta.bed_types, "", t("Default"));
  fill($("machine"), await api("api/presets?type=machine"), meta.settings.machine);
  if (!meta.settings.machine) selectMachine();
  if (!$("files").hidden) loadFiles();
  if (!$("account").hidden) { loadSwitches().catch(switchError); loadNotify().catch(notifyError); }
  if (!$("presets").hidden) loadDefaults().catch(defError);
  await loadPresets();
}

// The machine preset is inside the collapsed settings, so it follows the printer.
function printerModel(serial) {
  const type = meta.printers.find(p => p.serial === serial)?.device_type || "";
  return `Bambu Lab ${{ X1C: "X1 Carbon", A1MINI: "A1 mini" }[type] || type}`;
}
function selectMachine() {
  const name = `${printerModel($("printer").value)} 0.4 nozzle`;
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
  await Promise.all([loadMapping(), loadTweaks()]);
}
function summarize() {
  const label = id => $(id).selectedOptions[0]?.text || "";
  $("summary").textContent = [label("machine"), `${label("process")}${model?.kind === "3mf" && !$("process").value ? `: ${model.process}` : ""}`,
    `${t("Bed type")}: ${label("bed")}`].join(" · ");
}
function filamentRefs() { return [...document.querySelectorAll(".fil")].map(s => s.value); }

$("machine").onchange = () => { loadPresets().catch(showError); showPreview(); };
$("process").onchange = () => { summarize(); loadTweaks().catch(showError); };
$("bed").onchange = summarize;
$("printer").onchange = () => { selectMachine(); loadPresets().catch(showError); showPreview(); };
$("ams-btn").onclick = () => { trayCache = {}; loadMapping(); poll(); };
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
  const report = percent => {
    $("model-info").innerHTML = `${esc(t(status))} ${percent ? `${percent} %` : ""}<progress max="100" ${percent ? `value="${percent}"` : ""}></progress>`;
  };
  report(0);
  try { showModel(await request(report)); } catch (err) { showError(err); $("model-info").textContent = ""; }
}
function showModel(info) {
  model = info;
  $("model-info").innerHTML = `<b>${esc(info.file)}</b>` + (info.kind === "3mf"
    ? ` <span class="muted">${esc(info.machine)} · ${t("{n} plate(s)", { n: info.plates })}</span> ${info.filaments.map(f => swatch(f.color)).join(" ")}` : "");
  $("copies").value = 1;
  jobTweaks.set({});
  const plates = info.model_plates || info.plate_names.map((_, i) => i + 1);  // stored files can miss the model of a plate
  $("plates").rendered = null;
  render($("plates"), info.plates < 2 ? "" : info.plate_names.map((name, i) => !plates.includes(i + 1) ? "" : `<label class="chip">
    <input type="radio" name="plate" value="${i + 1}" ${i + 1 === plates[0] ? "checked" : ""}>` +
    (info.plate_images[i] ? `<img alt="" src="api/files/${info.file_id}/image?plate=${i + 1}">` : "") +
    `<b>${t("Plate")} ${i + 1}</b>${esc(name)}</label>`).join(""));
  show("steps", true);
  selectPlate(plates[0]);
  loadPresets().catch(showError);
}
const bedText = bed => bed ? ` · ${t("Print bed {size} mm", { size: `${bed[2] - bed[0]} × ${bed[3] - bed[1]}` })}` : "";
let preview = null;  // 3D content of the chosen plate
async function showPreview() {
  if (!preview) return;
  const content = preview, machine = $("machine").value;
  const [viewer, { bed }] = await Promise.all([import("./viewer.js"), api(`api/bed?machine=${encodeURIComponent(machine)}`).catch(() => ({}))]);
  if (content !== preview || machine !== $("machine").value) return;
  // Without a project (STL) the slicer puts the model in the middle.
  const size = viewer.show($("viewer"), content, { bed, from: model.bed, plates: true, label: t("Front") });
  $("viewer-status").textContent = `${size.join(" × ")} mm${bedText(bed)} · ${t("Drag to rotate, scroll or pinch to zoom.")}`;
}
async function selectPlate(n) {
  plate = n;
  preview = null;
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
    preview = content;
    await showPreview();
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
  loadModel("Uploading…", report => new Promise((resolve, reject) => {  // fetch() has no upload progress
    if (file.size > 512 * 1024 * 1024) return reject(new Error("file too large: at most 512 MB"));  // MAX_FILE in files.py
    const r = new XMLHttpRequest();
    r.open("POST", "api/upload");
    r.responseType = "json";
    r.upload.onprogress = e => { if (e.lengthComputable) report(Math.round(e.loaded * 100 / e.total)); };
    r.onload = () => r.status === 200 ? resolve(r.response) : reject(new Error(r.response?.error || `HTTP ${r.status}`));
    r.onerror = () => reject(new Error("upload failed"));
    r.send(body);
  }));
}
$("file").onchange = e => { uploadFile(e.target.files[0]); e.target.value = ""; };
$("drop").ondragover = e => { e.preventDefault(); $("drop").classList.add("over"); };
$("drop").ondragleave = () => $("drop").classList.remove("over");
$("drop").ondrop = e => { e.preventDefault(); $("drop").classList.remove("over"); uploadFile(e.dataTransfer.files[0]); };
$("mw-url-form").onsubmit = e => {
  e.preventDefault();
  loadModel("Downloading from MakerWorld…", async report => {
    const id = String(Math.random()).slice(2);
    let busy = true;
    const timer = setInterval(() => api(`api/makerworld/progress/${id}`).then(p => busy && report(p.percent)).catch(() => {}), 700);
    try { return await api("api/makerworld", { json: { url: $("mw-url").value, progress_id: id } }); }
    finally { busy = false; clearInterval(timer); }
  });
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
function trayInfo(tray) {
  return `<span class="spool" ${color(tray.color)}></span><b>${esc(tray.empty ? t("empty") : tray.type)}</b>` +
    `<span class="muted">${esc(trayLabel(tray))}${tray.remain == null ? "" : ` · ${tray.remain} %`}</span>`;
}
function trayLabel(tray) { return tray.slot === "external" ? t("External") : tray.label; }
function renderMapping(filaments) {
  $("mapping").innerHTML = filaments.map((f, i) => `<div class="map-row" role="radiogroup" aria-labelledby="map-${i}">
    <div id="map-${i}">${swatch(f.color)} <b>${t("Filament {n}", { n: i + 1 })}</b> ${esc(f.type)}</div><div class="trays">` +
    trays.map((tray, k) => `<label class="chip" title="${esc(tray.name)}"><input type="radio" name="map-${i}" data-i="${i}" value="${k}"
      ${mapping[i] === tray.slot ? "checked" : ""} ${tray.empty ? "disabled" : ""}>${trayInfo(tray)}</label>`).join("") +
    `</div></div>`).join("") + (trays.length ? "" : `<p class="warn">${t("No AMS trays found.")}</p>`);
  $("mapping").onchange = e => { mapping[+e.target.dataset.i] = trays[+e.target.value].slot; warnMapping(filaments); };
  warnMapping(filaments);
}
// Different colors on one tray are printed in a single color; another material is asked again at the start.
function warnMapping(filaments) {
  const users = new Map();
  filaments.forEach((f, i) => { if (mapping[i] != null) users.set(mapping[i], [...users.get(mapping[i]) || [], i]); });
  $("mapping-warning").textContent = [...users]
    .filter(([, ids]) => new Set(ids.map(i => (filaments[i].color || "").toUpperCase())).size > 1)
    .map(([slot, ids]) => t("⚠ Filaments {ids} have different colors but use the same tray ({tray}): printed in one color.",
      { ids: ids.map(i => i + 1).join(", "), tray: trayLabel(trays.find(tray => tray.slot === slot)) }))
    .concat(filaments.flatMap((f, i) => {
      const tray = trays.find(tray => tray.slot === mapping[i]);
      return tray?.type && f.type && tray.type.toUpperCase() !== f.type.toUpperCase()
        ? t("⚠ Filament {n} is {type}, but {tray} holds {other}.", { n: i + 1, type: f.type, tray: trayLabel(tray), other: tray.type }) : [];
    }))
    .concat(trays.length && filaments.some((f, i) => mapping[i] == null) ? t("Choose a tray.") : []).join(" ");
}

// --- adjustments ---

const TWEAKS = {
  enable_support: "Supports", support_type: "Support type", support_threshold_angle: "Overhang angle for supports (°)",
  support_on_build_plate_only: "Supports only from the build plate", wall_loops: "Wall lines", sparse_infill_density: "Infill (%)",
  sparse_infill_pattern: "Infill pattern", layer_height: "Layer height (mm)", top_shell_layers: "Top layers",
  bottom_shell_layers: "Bottom layers", brim_type: "Brim", brim_width: "Brim width (mm)", raft_layers: "Raft layers",
  seam_position: "Seam", ironing_type: "Ironing", fuzzy_skin: "Fuzzy skin", spiral_mode: "Vase mode", print_sequence: "Print sequence" };
const TWEAKS_VISIBLE = 7;  // the others are collapsed
const TWEAK_SWITCHES = ["enable_support", "support_on_build_plate_only", "spiral_mode"];
const tweakName = (key, v) => t(TWEAK_SWITCHES.includes(key) ? { 0: "Off", 1: "On" }[v] || v : v);
// Fields for the settings in #<id> and #<id>-more; query() returns the parameters of api/tweaks, or null for nothing to show.
function tweakForm(id, query) {
  let values = {}, spec = {}, request = 0;
  const fields = () => [...document.querySelectorAll(`[data-tweaks="${id}"]`)];
  const value = key => values[key] ?? spec[key].value;
  function used(key) {
    if (value("spiral_mode") === "1" && ["enable_support", "wall_loops", "sparse_infill_density", "sparse_infill_pattern", "top_shell_layers"].includes(key)) return false;
    if (key.startsWith("support_")) return used("enable_support") && value("enable_support") === "1";
    return key !== "brim_width" || value("brim_type") === "outer_only";
  }
  function update() {
    fields().forEach(e => {
      e.parentElement.classList.toggle("hidden", !used(e.dataset.tweak));
      e.parentElement.classList.toggle("changed", e.dataset.tweak in values);
    });
    show(`${id}-reset`, Object.keys(values).length);
    $(`${id}-hint`).textContent = value("spiral_mode") === "1" ? t("Vase mode prints one wall without infill, top layers and supports.") : "";
  }
  async function load() {
    const q = query(), current = ++request;
    if (!q) return;
    const result = await api(`api/tweaks?${new URLSearchParams(q)}`);
    if (current !== request) return;
    spec = result;
    const field = key => {
      const { value, rule } = spec[key], attributes = `id="${id}-${key}" data-tweaks="${id}" data-tweak="${key}"`;
      return `<div><label for="${id}-${key}">${t(TWEAKS[key])}</label>` + (typeof rule[0] === "string"
        ? `<select ${attributes}><option value="">${esc(t("Preset: {value}", { value: tweakName(key, value) }))}</option>` +
          rule.map(v => `<option value="${esc(v)}">${esc(tweakName(key, v))}</option>`).join("") + `</select>`
        : `<input type="number" ${attributes} min="${rule[0]}" max="${rule[1]}" step="${rule[2]}" placeholder="${esc(value)}">`) + `</div>`;
    };
    const keys = Object.keys(TWEAKS);
    $(id).innerHTML = keys.slice(0, TWEAKS_VISIBLE).map(field).join("");
    $(`${id}-more`).innerHTML = keys.slice(TWEAKS_VISIBLE).map(field).join("");
    fields().forEach(e => {
      e.value = values[e.dataset.tweak] ?? "";
      e.onchange = () => {
        if (e.value === "") delete values[e.dataset.tweak]; else values[e.dataset.tweak] = e.value;
        update();
      };
    });
    update();
  }
  $(`${id}-reset`).onclick = () => { values = {}; load().catch(showError); };
  return {
    load,
    set(changes) { values = { ...changes }; },
    used: () => Object.fromEntries(Object.entries(values).filter(([key]) => used(key))),
    valid() {  // shows the first wrong value
      const invalid = fields().find(e => used(e.dataset.tweak) && !e.checkValidity());
      if (invalid?.closest("details")) invalid.closest("details").open = true;
      invalid?.reportValidity();
      return !invalid;
    },
  };
}
const jobTweaks = tweakForm("tweaks", () => model && { file_id: model.file_id, machine: $("machine").value, process: $("process").value });
const loadTweaks = jobTweaks.load;

// --- defaults and own presets ---

const defError = err => showError(err, "def-error");
async function loadDefaults(machine = meta.settings?.machine || $("machine").value, chosen = meta.settings || {}) {
  if (!meta.printers) return;  // loadMeta calls again
  fill($("def-printer"), meta.printers.map(p => ({ value: p.serial, label: p.name })), chosen.printer);
  fill($("def-machine"), [...$("machine").options].map(o => o.value), machine);
  const lists = await Promise.all(["process", "filament"].map(type => api(`api/presets?${new URLSearchParams({ type, machine: $("def-machine").value })}`)));
  fill($("def-process"), lists[0], chosen.process, t("No default"));
  fill($("def-filament"), lists[1], chosen.filament, t("No default"));
}
const defChosen = () => Object.fromEntries(["printer", "machine", "process", "filament"].map(k => [k, $(`def-${k}`).value]));
$("def-machine").onchange = () => loadDefaults($("def-machine").value, defChosen()).catch(defError);
$("def-form").onsubmit = async e => {
  e.preventDefault();
  defError("");
  try {
    meta.settings = await api("api/settings", { json: defChosen() });
    if (!model) {  // choices for a loaded model stay
      $("printer").value = meta.settings.printer;
      $("machine").value = meta.settings.machine;
      await loadPresets();
    }
    $("def-save").textContent = t("Saved.");
    setTimeout(() => { $("def-save").textContent = t("Save as defaults"); }, 2000);
  } catch (err) { defError(err); }
};

let ownPresets = [], ownOld = "";
const ownTweaks = tweakForm("own-tweaks", () => $("own-base").value && { machine: $("own-machine").value, process: $("own-base").value });
async function loadOwn() {
  ownPresets = await api("api/own-presets");
  $("own-list").innerHTML = ownPresets.map((p, i) => `<div class="item"><div><b>${esc(p.name)}</b><div class="muted">${esc(t("Based on {base}", { base: p.base }))}</div>
    ${facts(...Object.entries(p.changes).map(([k, v]) => `${esc(t(TWEAKS[k]))}: ${esc(tweakName(k, v))}`))}</div>
    <span class="buttons"><button class="secondary" data-edit="${i}">${t("Edit")}</button><button class="secondary" data-delete="${i}">${t("Delete")}</button></span></div>`).join("")
    || `<p class="muted">${t("No own presets yet.")}</p>`;
}
async function loadBases(selected) {
  const list = await api(`api/presets?type=process&machine=${encodeURIComponent($("own-machine").value)}`);
  const bases = list.filter(p => !p.startsWith("own:"));
  fill($("own-base"), bases, [selected, $("process").value, meta.settings.process, bases.find(b => b.startsWith("0.20mm Standard"))].find(b => bases.includes(b)));
  await ownTweaks.load();
}
async function editOwn(preset) {
  showError("", "own-error");
  ownOld = preset?.name || "";
  $("own-title").textContent = t(preset ? "Edit preset" : "New preset");
  $("own-name").value = ownOld;
  fill($("own-machine"), [...$("machine").options].map(o => o.value), preset?.machine || $("machine").value);
  ownTweaks.set(preset?.changes || {});
  show("own-edit", true);
  $("own-edit").scrollIntoView({ block: "nearest" });
  $("own-name").focus();
  await loadBases(preset?.base);
}
// The choice in the print tab: same selection with the new list.
async function ownChanged(renamed) {
  await loadOwn();
  meta.settings = (await api("api/meta")).settings;
  await loadDefaults();
  const selected = $("process").value === `own:${ownOld}` && ownOld ? renamed : $("process").value;
  fill($("process"), await api(`api/presets?type=process&machine=${encodeURIComponent($("machine").value)}`), selected, model?.kind === "3mf" ? t("From 3MF") : undefined);
  summarize();
  await loadTweaks();
}
const ownError = err => showError(err, "own-error");
$("own-new").onclick = () => editOwn().catch(ownError);
$("own-cancel").onclick = () => show("own-edit", false);
$("own-machine").onchange = () => loadBases($("own-base").value).catch(ownError);
$("own-base").onchange = () => ownTweaks.load().catch(ownError);
$("own-list").onclick = async e => {
  const { edit, delete: remove } = e.target.dataset, preset = ownPresets[edit ?? remove];
  if (!preset) return;
  try {
    if (edit) return await editOwn(preset);
    if (!confirm(t("Delete the preset {name}?", preset))) return;
    await api(`api/own-presets?${new URLSearchParams({ name: preset.name })}`, { method: "DELETE" });
    show("own-edit", false);
    ownOld = preset.name;
    await ownChanged(meta.settings.process);
  } catch (err) { ownError(err); }
};
$("own-form").onsubmit = async e => {
  e.preventDefault();
  showError("", "own-error");
  if (!ownTweaks.valid()) return;
  const name = $("own-name").value.trim();
  try {
    await api("api/own-presets", { json: { old: ownOld, name, machine: $("own-machine").value, base: $("own-base").value, tweaks: ownTweaks.used() } });
    show("own-edit", false);
    await ownChanged(`own:${name}`);
  } catch (err) { ownError(err); }
};

// --- slice jobs ---

document.querySelectorAll("[data-submit]").forEach(button => button.onclick = async () => {
  showError("");
  if (!jobTweaks.valid()) return;
  button.disabled = true;
  try {
    await api("api/jobs", { json: {
      file_id: model.file_id, printer: $("printer").value, machine: $("machine").value, process: $("process").value,
      filaments: filamentRefs(), bed_type: $("bed").value, plate, copies: +$("copies").value, print: button.dataset.submit, mapping,
      tweaks: jobTweaks.used(),
      options: Object.fromEntries(OPTIONS.map(k => [k, $(`opt-${k}`).checked])),
    } });
    openTab("pipeline");
  } catch (err) { showError(err); }
  button.disabled = false;
});

function thumb(src) { return `<img class="thumb" alt="" src="${src}" onerror="this.style.visibility='hidden'">`; }
function facts(...parts) { return `<div class="facts muted">${parts.filter(Boolean).map(p => `<span>${p}</span>`).join("")}</div>`; }

// The newest job failed or has warnings: shown on every tab until closed.
let alertClosed = +localStorage.getItem("alertClosed") || 0, newestJob = 0, jobTimer = 0;  // creation times
function closeAlert() {
  alertClosed = newestJob;
  localStorage.setItem("alertClosed", alertClosed);
  show("job-alert", false);
}
function alertJob(j) {
  const failed = j?.state === "error", visible = !!j && j.created > alertClosed && (failed || !!j.warnings?.length);
  newestJob = j?.created || 0;
  show("job-alert", visible);
  if (!visible) return;
  $("job-alert").classList.toggle("failed", failed);
  $("job-alert-title").textContent = `${t(failed ? "Job failed" : "Warning")}: ${j.file}`;
  $("job-alert-text").textContent = failed ? tr(j.message) : j.warnings.map(tr).join(" ");
  $("job-alert-log").dataset.log = j.id;
}
$("job-alert-close").onclick = closeAlert;

async function loadJobs() {
  const jobs = await api("api/jobs");
  alertJob(jobs[0]);
  show("jobs-clear", jobs.some(j => ["done", "error"].includes(j.state)));
  clearTimeout(jobTimer);  // faster than the general poll while slicing
  if (jobs.some(j => !["done", "error"].includes(j.state))) jobTimer = setTimeout(() => loadJobs().catch(() => {}), 700);
  render($("jobs"), jobs.map(j => {
    const r = j.report, busy = !["done", "error"].includes(j.state);
    return `<div class="item">${thumb(j.output ? `api/jobs/${j.id}/image` : `api/files/${esc(j.file_id)}/image?plate=${j.plate}`)}<div><b>${esc(j.file)}</b>
      <span class="state">${t(j.state)}</span>` + (busy ? `<progress max="100" value="${j.progress}"></progress><div>${j.progress} %${j.step ? ` · ${esc(t(j.step))}` : ""}</div>` : "") +
      `<div class="${j.state === "error" ? "err" : "muted"}">${esc(tr(j.message))}</div>` +
      (j.warnings || []).map(w => `<div class="warn">⚠ ${esc(tr(w))}</div>`).join("") +
      (r ? facts(t("{n} plate(s)", { n: r.plates.length }), t("{n} object(s)", { n: r.plates.reduce((n, p) => n + p.objects, 0) }),
        fmtTime(r.prediction_s), `${r.weight_g} g`) : "") +
      `<div class="links">` + (r && j.output ? `<a href="#pipeline" data-gcode="${esc(JSON.stringify({ title: j.file,
        plates: r.plates.filter((p, i, all) => all.findIndex(o => o.plate === p.plate) === i)
          .map(p => ({ plate: p.plate, filaments: p.filaments, url: `api/jobs/${j.id}/gcode?plate=${p.plate}` })) }))}">${t("G-code in 3D")}</a>` : "") +
      (j.output ? `<a href="api/jobs/${j.id}/download">${t("Download")}</a>` : "") +
      (busy ? "" : `<a href="#log" data-log="${j.id}">${t("Slicer log")}</a>`) + `</div></div>` +
      `<span class="buttons">` + (j.output && !busy ? `<button class="secondary" data-requeue="${j.id}" data-printer="${esc(j.printer)}">${t("Add to pipeline")}</button>` : "") +
      (busy ? "" : `<button class="secondary" data-delete-job="${j.id}">${t("Delete")}</button>`) + `</span></div>`;
  }).join("") || `<p class="muted">${t("No jobs yet.")}</p>`);
}

// --- printers and pipeline ---

let trayCache = {};
async function printerTrays(serial) {
  const cached = trayCache[serial];
  if (cached && Date.now() - cached.time < 30000) return cached.trays;
  const list = await api(`api/printers/${serial}/trays`).catch(() => cached?.trays || []);
  trayCache[serial] = { time: Date.now(), trays: list };
  return list;
}
function isActive(s) { return ["prepare", "running", "pause", "slicing"].includes(s.print_status); }
function progress(s) {
  return `<progress max="100" value="${+s.print_progress || 0}"></progress>` + facts(`${Math.round(s.print_progress || 0)} %`,
    s.remaining_s != null && t("{time} left", { time: fmtTime(s.remaining_s) }),
    +s.total_layers && t("Layer {a} / {b}", { a: s.current_layer ?? 0, b: s.total_layers }));
}
function printerHead(q, s) {
  return `<div class="head"><h2>${esc(q.name)}</h2><span class="state">${t(s.power?.on === false ? "switched off" : s.print_status || "unknown")}</span></div>` +
    (s.print_status === "offline" ? "" : facts(s.nozzle_temp && t("Nozzle {t} °C", { t: Math.round(s.nozzle_temp) }), s.bed_temp && t("Bed {t} °C", { t: Math.round(s.bed_temp) }))) +
    (s.locked ? `<p class="warn">⚠ ${esc(tr(`${q.name} blocks print starts: turn on LAN-only and developer mode on the printer`))}</p>` : "");
}
function ams(list) {
  return list.length ? `<div class="ams">${list.map(tray =>
    `<div class="tray ${tray.active ? "active" : ""} ${tray.empty ? "empty" : ""}" title="${esc(tray.name)}">${trayInfo(tray)}</div>`).join("")}</div>` : "";
}

// --- printer card ---

const svg = body => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${body}</svg>`;
const ICONS = {
  light: svg(`<path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0 0 12 3z"/>`),
  lamp: svg(`<path d="M12 2v5M5 15a7 7 0 0 1 14 0zM9.5 18a2.5 2.5 0 0 0 5 0"/>`),
  timer: svg(`<circle cx="12" cy="13.5" r="7.5"/><path d="M12 9.5v4l2.5 2M9.5 2.5h5"/>`),
  power: svg(`<path d="M12 3v9M7 6.5a8 8 0 1 0 10 0"/>`),
  camera: svg(`<rect x="3" y="7" width="12" height="10" rx="2"/><path d="m15 11 6-3v8l-6-3"/>`),
  move: svg(`<path d="M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3M18 9l3 3-3 3"/>`),
  download: svg(`<path d="M12 4v11m-5-5 5 5 5-5M5 20h14"/>`),
  file: svg(`<path d="M14 3H6v18h12V7zM14 3v4h4"/>`),
  info: svg(`<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.01"/>`),
  nozzle: svg(`<path d="M7 3h10v7H7zM8 10l2.5 6h3L16 10M12 19v2"/>`),
  bed: svg(`<path d="M3 18h18M5 14h14M8 10c-1.5-2 1.5-3 0-5M12 10c-1.5-2 1.5-3 0-5M16 10c-1.5-2 1.5-3 0-5"/>`),
  fan: svg(`<circle cx="12" cy="12" r="1.8"/><path d="M12 10.2C9 7 10 3 13 3s3 4-1 7.2M13.8 12c3.2-3 7.2-2 7.2 1s-4 3-7.2-1M12 13.8c3 3.2 2 7.2-1 7.2s-3-4 1-7.2M10.2 12C7 15 3 14 3 11s4-3 7.2 1"/>`),
  pause: svg(`<path d="M9 5v14M15 5v14"/>`), resume: svg(`<path d="M7 4.5v15l12-7.5z"/>`), stop: svg(`<rect x="6" y="6" width="12" height="12" rx="1.5"/>`),
};
const STATE_KIND = { running: "run", prepare: "run", slicing: "run", init: "run", pause: "warn", failed: "err", offline: "off", unknown: "off" };
// Adjustable tiles: value and target in the status, limits as in ha-bambulab.
const TILES = {
  nozzle_temp: { label: "Nozzle", icon: "nozzle", value: "nozzle_temp", target: "target_nozzle_temp", unit: "°C", max: 320, step: 1, presets: [0, 220, 250] },
  bed_temp: { label: "Bed", icon: "bed", value: "bed_temp", target: "target_bed_temp", unit: "°C", max: 120, step: 1, presets: [0, 55, 80] },
  cooling_fan: { label: "Part cooling fan", icon: "fan", value: "cooling_fan_speed", unit: "%", max: 100, step: 10, presets: [0, 50, 100] },
  aux_fan: { label: "Auxiliary fan", icon: "fan", value: "aux_fan_speed", unit: "%", max: 100, step: 10, presets: [0, 50, 100] },
  chamber_fan: { label: "Chamber fan", icon: "fan", value: "chamber_fan_speed", unit: "%", max: 100, step: 10, presets: [0, 50, 100] },
};
let liveStatus = {}, liveNames = {};

function readable(value) { return value == null ? null : esc(t(String(value).replaceAll("_", " "))); }
function clock(time) {
  const d = new Date(time);
  if (!time || isNaN(d)) return "";
  const day = d.toDateString() === new Date().toDateString() ? {} : { weekday: "short" };
  return d.toLocaleString(LANG, { ...day, hour: "2-digit", minute: "2-digit" });
}
function cardHead(q, s) {
  const state = s.print_status || "unknown", off = s.print_status === "offline";
  const toggle = (name, on, label) => `<button class="round ${name === "light" ? "yellow" : ""}" data-toggle="${name}" aria-pressed="${!!on}" aria-label="${t(label)}" title="${t(label)}">${ICONS[name]}</button>`;
  // Entities from the settings tab; without a state the entity is missing or offline.
  const extra = (e, icon, data, color = "") => { const label = esc(e.on == null ? t("{name} is not available", { name: e.name }) : e.name);
    return `<button class="round ${color}" ${data} aria-pressed="${!!e.on}" ${e.on == null ? "disabled" : ""} aria-label="${label}" title="${label}">${ICONS[icon]}</button>`; };
  return `<h2>${esc(q.name)}</h2><span class="state" data-kind="${STATE_KIND[state] || "ok"}">${t(off && s.power?.on === false ? "switched off" : state)}</span>${s.auto_off ? `<span class="state">${t("switches off after the print")}</span>` : ""}<span class="pc-tools">` +
    (s.lights || []).map((l, i) => extra(l, "lamp", `data-lamp="${i}"`, "yellow")).join("") + (off ? "" : toggle("light", s.light_on, "Light") + toggle("camera", s.camera_on, "Camera") +
    `<button class="round" data-move aria-label="${t("Move axes")}" title="${t("Move axes")}">${ICONS.move}</button>`) +
    `<button class="round" data-info aria-label="${t("Printer details")}" title="${t("Printer details")}">${ICONS.info}</button>` +
    (s.power?.on ? `<button class="round red" data-auto-off aria-pressed="${!!s.auto_off}" aria-label="${t("Switch off after the print")}" title="${t("Switch off after the print, as soon as the nozzle is below 100 °C")}">${ICONS.timer}</button>` : "") +
    (s.power ? extra(s.power, "power", "data-power", "red") : "") + `</span>`;
}
// Home Assistant keeps the last values of an offline printer: they are not shown.
function cardOff(s) {
  const off = s.power?.on === false;
  return `${ICONS.power}<div><b>${t(off ? "Printer is switched off" : "Printer is off or not reachable")}</b>` +
    (s.power?.on ? `<span class="muted">${t("The plug is on. After switching on, the printer needs about a minute.")}</span>` : "") + `</div>` +
    (off ? `<button data-power>${t("Switch on")}</button>` : "");
}
function cardAlerts(q, s) {
  if (s.print_status === "offline") return "";
  return [s.locked && tr(`${q.name} blocks print starts: turn on LAN-only and developer mode on the printer`),
    s.print_error === "on" && t("Print error"), s.hms === "on" && t("Printer reports errors")]
    .filter(Boolean).map(text => `<p class="pc-alert">⚠ ${esc(text)}</p>`).join("");
}
function cardJob(q, s) {
  const name = q.current?.name || s.subtask_name || "";
  const cover = name ? `<img alt="" src="api/printers/${q.serial}/image?job=${encodeURIComponent(name)}" onerror="this.remove()">` : "";
  if (!isActive(s)) {
    const text = { finish: "Print finished", failed: "Print failed", offline: "Printer is offline", idle: "Ready to print" }[s.print_status] || "No print running";
    return `<div class="pc-title">${cover}<div><b>${t(text)}</b><span class="muted">${esc(name)}</span></div></div>`;
  }
  const p = Math.round(+s.print_progress || 0), stage = ["printing", "idle", "offline"].includes(s.stage) ? null : s.stage;
  const paused = s.print_status === "pause", end = clock(s.end_time);
  const fact = (label, value) => value ? `<div><span class="muted">${t(label)}</span><b>${value}</b></div>` : "";
  return `<div class="pc-title">${cover}<div><b>${esc(name)}</b><span class="muted">${readable(stage) || ""}</span></div><strong>${p}<small> %</small></strong></div>
    <progress max="100" value="${p}" aria-label="${t("Progress")}"></progress>
    <div class="pc-facts">${fact("Time left", s.remaining_s != null && fmtTime(s.remaining_s))}${fact("Done at", end)}${
      fact("Layer", +s.total_layers && `${esc(s.current_layer ?? 0)} / ${esc(s.total_layers)}`)}</div>
    <div class="pc-actions"><button data-control="${paused ? "resume" : "pause"}">${ICONS[paused ? "resume" : "pause"]}${t(paused ? "Resume" : "Pause")}</button>
      <button class="danger" data-control="stop">${ICONS.stop}${t("Stop")}</button></div>
    ${s.objects?.length > 1 ? `<div class="pc-actions"><button class="secondary" data-skip>${t("Skip objects")}</button></div>` : ""}`;
}
function cardTiles(s, unit) {
  const tiles = Object.entries(TILES).filter(([, tile]) => tile.unit === unit && s[tile.value] != null).map(([key, tile]) => {
    const target = Math.round(+s[tile.target] || 0);
    return `<button class="tile ${target || (!tile.target && +s[tile.value]) ? "on" : ""}" data-tile="${key}">${ICONS[tile.icon]}<span class="muted">${t(tile.label)}</span>` +
      `<b>${Math.round(s[tile.value])}<small>${tile.target && s[tile.target] != null ? ` / ${target}` : ""} ${tile.unit}</small></b></button>`;
  }).join("");
  return tiles && `<div class="pc-tiles">${tiles}</div>`;
}
function cardSpeed(s) {
  // HA offers the speed only during a print; the profile sensor always has a value.
  const options = s.speed_options || [], speed = s.speed || s.speed_profile;
  return options.length > 1 ? `<div class="segments" role="group" aria-label="${t("Speed")}">${options.map(o =>
    `<button data-speed="${esc(o)}" aria-pressed="${o === speed}" ${s.speed ? "" : "disabled"}>${readable(o)}</button>`).join("")}</div>` : "";
}
// Front of a spool: the winding has the filament color and shrinks with the level (full if it is unknown).
function spool(tray) {
  const c = !tray.empty && /^#[0-9a-f]{6}/i.test(tray.color) ? tray.color.slice(0, 7) : "", size = 12 + 9 * (tray.remain ?? 100) / 100;
  const holes = [0, 60, 120, 180, 240, 300].map(a => `<circle class="hole" cx="24" cy="16.2" r="1.5" transform="rotate(${a} 24 24)"/>`).join("");
  return `<svg class="reel" viewBox="0 0 48 48" aria-hidden="true"><circle class="flange" cx="24" cy="24" r="23"/>` +
    (c ? `<circle cx="24" cy="24" r="${size}" fill="${c}"/>` + [14, 16, 18, 20].filter(n => n < size).map(n => `<circle class="wind" cx="24" cy="24" r="${n}"/>`).join("") +
      `<path class="shine" d="M24 24 9 9A21 21 0 0 1 24 3zM24 24l15 15a21 21 0 0 1-15 6z"/>` : "") +
    `<circle class="hub" cx="24" cy="24" r="11"/>${holes}<circle class="hole" cx="24" cy="24" r="4.5"/></svg>`;
}
function cardAms(s) {
  const units = new Map();
  for (const tray of s.trays) {
    const unit = tray.slot === "external" ? t("External") : tray.label.split(" / ")[0];
    units.set(unit, [...units.get(unit) || [], tray]);
  }
  return [...units].map(([unit, list]) => {
    const climate = (s.ams || []).find(a => a.label === unit) || {};
    return `<div class="unit" style="--n:${list.length}"><div class="unit-head"><b>${esc(unit)}</b><span class="muted">${
      [climate.humidity != null && `${t("Humidity")} ${Math.round(climate.humidity)} %`, climate.temperature != null && `${Math.round(climate.temperature)} °C`].filter(Boolean).join(" · ")}</span></div>
      <div class="slots">${list.map((tray, i) => {
        const level = tray.remain == null || tray.empty ? "" : `<span class="level" title="${tray.remain} %"><i style="width:${tray.remain}%"></i></span>`;
        return `<button class="slot ${tray.active ? "active" : ""} ${tray.empty ? "empty" : ""}" title="${esc(tray.name)}" data-slot="${esc(tray.slot)}">` +
          `${tray.slot === "external" ? "" : `<em>${i + 1}</em>`}${spool(tray)}<b>${esc(tray.empty ? t("empty") : tray.type || "?")}</b>` +
          `<span class="muted">${esc(tray.empty ? "" : tray.name)}</span>${level}</button>`;
      }).join("")}</div></div>`;
  }).join("");
}
// The frame stays in place and only changed parts are drawn again: the camera does not flicker.
function renderPrinters(queues, live) {
  liveStatus = Object.fromEntries(queues.map((q, n) => [q.serial, live[n]]));
  liveNames = Object.fromEntries(queues.map(q => [q.serial, q.name]));
  render($("printers"), queues.map(q => `<section class="pcard" data-serial="${esc(q.serial)}"><div class="pc-head"></div><div class="pc-alerts"></div><div class="pc-off"></div>
    <div class="pc-view"><img alt="${t("Camera")}" hidden><span class="muted">${t("No picture")}</span><em>LIVE</em></div>
    <div class="pc-side"><div class="pc-job"></div><div class="pc-climate"></div></div><div class="pc-fans"></div><div class="pc-ams"></div></section>`).join("") ||
    `<section>${t("No printer found in the Bambu Lab integration.")}</section>`);
  queues.forEach((q, n) => {
    const s = live[n], card = $("printers").children[n], part = name => card.querySelector(`.pc-${name}`);
    render(part("head"), cardHead(q, s));
    render(part("alerts"), cardAlerts(q, s));
    const off = s.print_status === "offline";
    card.classList.toggle("off", off);
    render(part("off"), off ? cardOff(s) : "");
    render(part("job"), cardJob(q, s));
    card.classList.toggle("active", isActive(s));  // the fans fill the space below the picture then
    render(part("climate"), cardTiles(s, "°C") + cardSpeed(s));
    render(part("fans"), cardTiles(s, "%"));
    render(part("ams"), cardAms(s));
    if (!off && !$("print").hidden && !document.hidden) loadPicture(part("view"), q, s);
  });
}
function loadPicture(view, q, s) {
  const source = s.camera_on ? "live" : `cover ${s.subtask_name || ""}`;
  if (view.loading || (!s.camera_on && view.source === source)) return;
  view.loading = true;
  const load = live => {
    const next = new Image(), done = ok => {
      if (!ok && live) return load(false);  // the camera sends nothing: cover image
      view.loading = false;
      view.source = source;
      view.classList.toggle("live", ok && live);
      const img = view.querySelector("img");
      img.hidden = !ok;
      if (ok) img.src = next.src;
    };
    next.onload = () => done(true);
    next.onerror = () => done(false);
    next.src = `api/printers/${q.serial}/image?${live ? "live=1&" : ""}t=${Date.now()}`;
  };
  load(!!s.camera_on);
}

// A refusal the user can overrule is asked again.
async function printerAction(serial, action, value) {
  const buttons = [...document.querySelectorAll(`.pcard[data-serial="${serial}"] button:enabled, #sheet-body button:enabled`)];
  const error = $("sheet").open ? "sheet-error" : "printer-error";
  buttons.forEach(b => { b.disabled = true; });
  try {
    const path = `api/printers/${serial}/control`;
    await api(path, { json: { action, value } }).catch(err => {
      if (!err.confirm) throw err;
      if (confirm(`${tr(err.message)}\n\n${t("Switch off anyway?")}`)) return api(path, { json: { action, value, confirmed: true } });
    });
    showError("", error);
  } catch (err) { showError(err, error); }
  buttons.forEach(b => { b.disabled = false; });
  poll();
}
$("printers").onclick = e => {
  const button = e.target.closest("button"), d = button?.dataset;
  if (!d) return;
  const serial = button.closest(".pcard").dataset.serial;
  if (d.toggle) printerAction(serial, `${d.toggle}_${button.getAttribute("aria-pressed") === "true" ? "off" : "on"}`);
  else if ("autoOff" in d) printerAction(serial, "auto_off", !liveStatus[serial].auto_off);
  else if ("power" in d) {
    const on = liveStatus[serial].power.on, name = liveNames[serial];
    if (!on || confirm(t("Really switch off {name}?", { name }))) printerAction(serial, on ? "power_off" : "power_on");
  } else if (d.lamp) { const lamp = liveStatus[serial].lights[d.lamp]; printerAction(serial, "extra_light", { entity: lamp.entity, on: !lamp.on }); }
  else if (d.speed) printerAction(serial, "speed", d.speed);
  else if (d.control) { if (d.control !== "stop" || confirm(t("Stop this print? It cannot be resumed."))) printerAction(serial, d.control); }
  else if (d.tile) openTile(serial, d.tile);
  else if (d.slot) openTray(serial, d.slot);
  else if ("move" in d) openMove(serial);
  else if ("skip" in d) openSkip(serial);
  else if ("info" in d) openDetails(serial);
};
function openSheet(title, body) {
  $("sheet-title").textContent = title;
  $("sheet-body").innerHTML = body;
  $("sheet-body").onclick = null;
  showError("", "sheet-error");
  $("sheet").showModal();
}
function openTile(serial, key) {
  const tile = TILES[key], s = liveStatus[serial], value = Math.round(+s[tile.target || tile.value] || 0);
  openSheet(t(tile.label), `<form id="tile-form"><p class="muted">${t("Now")}: ${Math.round(s[tile.value])} ${tile.unit}</p>
    <div class="set-value"><input id="tile-value" type="number" min="0" max="${tile.max}" step="${tile.step}" value="${value}" required aria-label="${t("Target")}"> ${tile.unit}</div>
    <input id="tile-range" type="range" min="0" max="${tile.max}" step="${tile.step}" value="${value}" aria-label="${t("Target")}">
    <div class="segments">${tile.presets.map(p => `<button type="button" data-preset="${p}">${p ? `${p} ${tile.unit}` : t("Off")}</button>`).join("")}</div>
    <button class="wide">${t("Apply")}</button></form>`);
  const set = v => { $("tile-value").value = $("tile-range").value = v; };
  $("tile-range").oninput = e => set(e.target.value);
  $("tile-value").oninput = e => { $("tile-range").value = e.target.value; };
  $("tile-form").onclick = e => { if (e.target.dataset.preset) set(e.target.dataset.preset); };
  $("tile-form").onsubmit = e => {
    e.preventDefault();
    $("sheet").close();
    printerAction(serial, key, +$("tile-value").value);
  };
}
const isFree = s => ["idle", "finish", "failed"].includes(s.print_status);
function openTray(serial, slot) {
  const s = liveStatus[serial], tray = s.trays.find(x => String(x.slot) === slot), external = slot === "external";
  const free = isFree(s), change = free || s.print_status === "pause";
  const button = (action, label, on, style = "secondary") => `<button type="button" class="${style}" data-do="${action}" ${on ? "" : "disabled"}>${t(label)}</button>`;
  openSheet(trayLabel(tray), `<div class="tray-info">${spool(tray)}<div><b>${esc(tray.empty ? t("empty") : tray.type || "?")}</b>
      <span class="muted">${esc(tray.name)}</span>${tray.remain == null ? "" : `<span class="muted">${tray.remain} %</span>`}</div></div>
    <div class="pc-actions">${button("load", "Load", change && (external || !tray.empty), "")}${button("unload", "Unload", change)}
      ${external ? button("load_done", "Filament is loaded", true) + button("load_retry", "Try loading again", true) : button("rfid", "Read RFID", free && !tray.empty)}</div>
    <form id="tray-form"><h3>${t("Set filament")}</h3><div class="tray-set"><select id="tray-vendor" aria-label="${t("Manufacturer")}"></select>
      <select id="tray-type" aria-label="${t("Filament")}"></select>
      <input id="tray-color" type="color" value="${/^#[0-9a-f]{6}/i.test(tray.color) ? tray.color.slice(0, 7).toLowerCase() : "#ffffff"}" aria-label="${t("Color")}">
      <button class="secondary" ${free ? "" : "disabled"}>${t("Apply")}</button></div></form>
    ${free ? "" : `<p class="muted">${t("Some functions are locked while a print is running.")}</p>`}`);
  const send = async (action, value) => { await printerAction(serial, action, { slot: tray.slot, ...value }); trayCache = {}; if (!$("sheet-error").textContent) $("sheet").close(); };
  $("sheet-body").onclick = e => { const action = e.target.closest("[data-do]")?.dataset.do; if (action) send(action); };
  const vendors = $("tray-vendor"), types = $("tray-type");
  api(`api/filament-types?${new URLSearchParams({ machine: `${printerModel(serial)} 0.4 nozzle` })}`).then(list => {
    // Unknown id, e.g. an own preset: the generic filament of the same type.
    const now = list.find(f => f.id === tray.filament_id) || list.find(f => f.vendor === "Generic" && f.type === (tray.type || "PLA")) || list[0];
    const fillTypes = () => fill(types, list.filter(f => f.vendor === vendors.value).map(f => ({ value: f.id, label: f.name })), now.id);
    fill(vendors, [...new Set(list.map(f => f.vendor))].sort((a, b) => a.localeCompare(b)), now.vendor);
    fillTypes();
    vendors.onchange = fillTypes;
  }).catch(err => showError(err, "sheet-error"));
  $("tray-form").onsubmit = e => { e.preventDefault(); if (types.value) send("filament", { id: types.value, color: $("tray-color").value }); };
}
function openMove(serial) {
  const s = liveStatus[serial], free = isFree(s), off = free ? "" : "disabled", offE = free || s.print_status === "pause" ? "" : "disabled";
  const move = (area, axis, sign, label, sym) => `<button class="secondary" style="grid-area:${area}" data-axis="${axis}" data-sign="${sign}" ${off} aria-label="${label}">${sym}</button>`;
  openSheet(t("Move axes"), `<div class="segments" id="move-step" role="group" aria-label="${t("Step")}">${[1, 10, 50].map(n =>
      `<button data-step="${n}" aria-pressed="${n === 10}">${n} mm</button>`).join("")}</div>
    <div class="jog">${move("yp", "Y", 1, "Y +", "▲")}${move("xm", "X", -1, "X −", "◀")}<button style="grid-area:home" data-home ${off}>${t("Home")}</button>
      ${move("xp", "X", 1, "X +", "▶")}${move("ym", "Y", -1, "Y −", "▼")}${move("zp", "Z", -1, t("Z up"), "Z ▲")}${move("zm", "Z", 1, t("Z down"), "Z ▼")}</div>
    <h3>${t("Extruder")}</h3><div class="pc-actions"><button class="secondary" data-extrude ${offE}>${t("Extrude")} 10 mm</button>
      <button class="secondary" data-retract ${offE}>${t("Retract")} 10 mm</button></div>
    <p class="muted">${t(free ? "Home the axes first. Extruding needs a hot nozzle (170 °C)." : "Some functions are locked while a print is running.")}</p>`);
  let step = 10;
  $("sheet-body").onclick = e => {
    const d = e.target.closest("button")?.dataset;
    if (!d) return;
    if (d.step) {
      step = +d.step;
      $("move-step").querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b.dataset.step === d.step));
    } else if ("home" in d) printerAction(serial, "home");
    else if (d.axis) printerAction(serial, "move", { axis: d.axis, distance: step * d.sign });
    else printerAction(serial, "extrude", { retract: "retract" in d });
  };
}
function openSkip(serial) {
  openSheet(t("Skip objects"), `<form id="skip-form"><p class="muted">${t("Chosen objects are not printed any further. This cannot be undone.")}</p>
    <div class="objects">${liveStatus[serial].objects.map(o => `<label><input type="checkbox" value="${esc(o.id)}" ${o.skipped ? "checked disabled" : ""}> ${esc(o.name)}</label>`).join("")}</div>
    <button class="danger">${t("Skip")}</button></form>`);
  $("skip-form").onsubmit = async e => {
    e.preventDefault();
    const objects = [...$("skip-form").querySelectorAll("input:checked:enabled")].map(i => i.value);
    if (!objects.length) return;
    await printerAction(serial, "skip", { objects });
    if (!$("sheet-error").textContent) $("sheet").close();
  };
}
function openDetails(serial) {
  const s = liveStatus[serial], unit = (value, u) => value == null ? null : `${esc(value)} ${u}`;
  const group = (title, rows) => {
    const shown = rows.filter(([, value]) => value);
    return shown.length ? `<h3>${t(title)}</h3><dl>${shown.map(([label, value]) => `<div><dt>${t(label)}</dt><dd>${value}</dd></div>`).join("")}</dl>` : "";
  };
  openSheet(t("Printer details"), group("Equipment", [["Nozzle diameter", unit(s.nozzle_diameter, "mm")], ["Nozzle type", readable(s.nozzle_type)],
    ["Bed type", readable(s.print_bed_type)], ["SD card", readable(s.sdcard_status)], ["Heatbreak fan", unit(s.heatbreak_fan_speed, "%")],
    ["Total usage", s.total_usage_hours == null ? null : `${Math.round(s.total_usage_hours)} h`]]) +
    group("Last print", [["File", s.gcode_file && esc(s.gcode_file)], ["Weight", unit(s.print_weight, "g")], ["Print length", unit(s.print_length, "m")]]) +
    group("Network", [["IP address", s.ip_address && esc(s.ip_address)], ["Wi-Fi signal", unit(s.wifi_signal, "dBm")], ["Serial number", esc(serial)]]) +
    `<button class="secondary wide" data-refresh>${t("Refresh printer data")}</button>`);
  $("sheet-body").onclick = e => { if ("refresh" in e.target.dataset) printerAction(serial, "refresh"); };
}
$("sheet-close").onclick = () => $("sheet").close();
$("sheet").onclick = e => { if (e.target === $("sheet")) $("sheet").close(); };

async function loadPipeline() {
  const queues = await api("api/pipeline");
  const waiting = queues.reduce((n, q) => n + q.items.length, 0);
  $("badge").textContent = waiting;
  show("badge", waiting);
  if ($("pipeline-page").hidden && $("print").hidden) return;
  const live = await Promise.all(queues.map(async q => {
    const [status, list] = await Promise.all([api(`api/printers/${q.serial}/status`).catch(() => ({})), printerTrays(q.serial)]);
    // The plug knows it at once, the Bambu Lab integration only after a while.
    return { ...status, ...(status.power?.on === false && { print_status: "offline" }), trays: list };
  }));
  const none = `<section>${t("No printer found in the Bambu Lab integration.")}</section>`;
  renderPrinters(queues, live);
  const item = (q, i, action) => `<div class="item">${i.image ? thumb(`api/pipeline/${q.serial}/${i.id}/image`) : ""}<div><b>${esc(i.name)}</b>` +
    facts(t("plate {n}", { n: i.plate }), t("{n} object(s)", { n: i.objects }), fmtTime(i.prediction_s), `${i.weight_g} g`) +
    `<a href="#pipeline" data-gcode="${esc(JSON.stringify({ title: i.name, plates: [{ plate: i.plate, filaments: i.filaments || [],
      url: `api/pipeline/${q.serial}/${i.id}/gcode` }] }))}">${t("G-code in 3D")}</a></div>${action}</div>`;
  render($("pipeline"), queues.map((q, n) => {
    const s = live[n], active = isActive(s);
    return `<section>${printerHead(q, s)}` +
      (q.current || active ? `<div class="now">` + (q.current ? item(q, q.current, `<span class="state">${t(q.current.state)}${
        q.current.state === "uploading" && q.current.progress != null ? ` ${q.current.progress} %` : ""}</span>` +
        (q.current.state === "uploading" ? "" : `<button class="secondary" data-remove="${q.serial}/${q.current.id}" data-current>${t("Remove")}</button>`))
        : `<b>${esc(s.subtask_name || "")}</b>`) + (active ? progress(s) : "") + `</div>` : "") + ams(s.trays) +
      (q.error ? `<p class="err">${t("halted")}: ${esc(tr(q.error))}</p>` : "") +
      (!q.current && q.items.length ? `<button class="release" data-release="${q.serial}" ${active ? "disabled" : ""}>` +
        `${t(q.error ? "Plate is empty: resume with next" : "Plate is empty: print next")}</button>` : "") +
      (q.items.map(i => item(q, i, `<button class="secondary" data-remove="${q.serial}/${i.id}">${t("Remove")}</button>`)).join("") ||
        `<p class="muted">${t("Nothing is waiting.")}</p>`) +
      (q.items.length ? `<button class="secondary" data-clear="${q.serial}">${t("Clear pipeline")}</button>` : "") + `</section>`;
  }).join("") || none);
}

// --- G-code preview ---

let gcodeRequest = 0, gcodeView = null, gcode = null;
document.addEventListener("click", e => {
  const link = e.target.closest?.("[data-gcode]");
  if (!link) return;
  e.preventDefault();
  gcode = JSON.parse(link.dataset.gcode);
  $("gcode-title").textContent = gcode.title;
  fill($("gcode-plate"), gcode.plates.map((p, i) => ({ value: String(i), label: String(p.plate) })), "0");
  show("gcode-plate-box", gcode.plates.length > 1);
  $("gcode").showModal();
  loadGcode();
});
async function loadGcode() {
  const id = ++gcodeRequest, p = gcode.plates[+$("gcode-plate").value], slider = $("gcode-layer");
  slider.disabled = true;
  gcodeView = null;
  $("gcode-legend").innerHTML = "";
  $("gcode-status").textContent = t("Loading G-code…");
  try {
    const viewer = await import("./viewer.js");
    viewer.clear($("gcode-view"));
    $("gcode-view").replaceChildren();
    const g = await viewer.loadGcode(p.url);
    if (id !== gcodeRequest) return;
    const colors = [];
    p.filaments.forEach(f => { colors[f.id - 1] = f.color; });
    gcodeView = viewer.showGcode($("gcode-view"), g, colors, t("Front"));
    slider.max = g.layers.length;  // before value, which is clamped to max
    slider.value = g.layers.length;
    slider.disabled = false;
    slider.oninput = () => {
      gcodeView.setLayer(+slider.value);
      $("gcode-status").textContent = `${t("Layer {a} / {b}", { a: slider.value, b: g.layers.length })} · ${g.layers[slider.value - 1].z} mm${bedText(g.bed)}` +
        (g.truncated ? ` · ${t("G-code too large, upper layers are missing.")}` : "");
    };
    slider.oninput();
    colorGcode();
  } catch (err) {
    if (id === gcodeRequest) $("gcode-status").textContent = t("3D preview not available: {error}", { error: tr(err.message) });
  }
}
function colorGcode() {
  const byFilament = $("gcode-color").value === "filament";
  gcodeView?.setColor(byFilament);
  $("gcode-legend").innerHTML = byFilament || !gcodeView ? "" : gcodeView.legend.map(l => `<span>${swatch(l.color)} ${esc(t(l.name))}</span>`).join("");
}
$("gcode-plate").onchange = loadGcode;
$("gcode-color").onchange = colorGcode;
$("gcode-close").onclick = () => $("gcode").close();
$("gcode").onclose = async () => {
  gcodeRequest++;
  gcodeView = null;
  (await import("./viewer.js")).clear($("gcode-view"));  // frees the memory
};

$("jobs").onclick = $("job-alert-log").onclick = async e => {
  const id = e.target.dataset.log;
  if (!id) return;
  e.preventDefault();
  openTab("log");
  await loadLog().catch(() => {});
  $("log-source").value = id;
  $("log-source").onchange();
};
$("pipeline-page").onclick = async e => {
  const button = e.target.closest("button"), d = button?.dataset;
  const request = d?.release ? [`api/pipeline/${d.release}/release`, { json: {} }]
    : d?.remove ? [`api/pipeline/${d.remove}`, { method: "DELETE" }]
    : d?.clear ? [`api/pipeline/${d.clear}`, { method: "DELETE" }]
    : d?.deleteJob ? [`api/jobs/${d.deleteJob}`, { method: "DELETE" }]
    : d && "deleteJobs" in d ? ["api/jobs", { method: "DELETE" }]
    // The tray mapping belongs to the printer of the job.
    : d?.requeue ? [`api/jobs/${d.requeue}/print`, { json: { printer: d.printer || $("printer").value } }] : null;
  if (!request) return;
  const question = d.clear ? "Remove all prints from the pipeline? The printer is not stopped."
    : "current" in d ? "Remove this print from the pipeline? The printer is not stopped."
    : "deleteJobs" in d ? "Delete all finished slice jobs with their files?" : "";
  if (question && !confirm(t(question))) return;
  if (d.deleteJob || "deleteJobs" in d) closeAlert();
  showError("", "pipeline-error");
  button.disabled = true;
  try {
    await api(...request).catch(err => {
      if (!err.confirm) throw err;
      if (confirm(`${tr(err.message)}\n\n${t("Start anyway?")}`)) return api(request[0], { json: { confirmed: true } });
    });
  } catch (err) { showError(err, "pipeline-error"); }
  button.disabled = false;
  poll();
};

function poll() {
  loadPipeline().catch(() => {});
  loadJobs().catch(() => {});
  if (!$("log").hidden) loadLog().catch(err => showError(err, "log-error"));
}

// --- log ---

async function loadLog() {
  const data = await api("api/log"), source = $("log-source"), selected = source.value;
  const options = data.slicer.map(s => ({ value: s.id, label: `BambuStudio: ${s.file} (${new Date(s.time * 1000).toLocaleString()})` }));
  if (source.options.length !== options.length + 1 || source.options[1]?.value !== options[0]?.value) fill(source, options, selected, "BamFlow");
  const id = source.value;
  $("log-level").disabled = !!id;
  $("log-download").href = id ? `api/log/slicer/${id}?download` : "api/log?download";
  if (id) {
    const r = await fetch(`api/log/slicer/${id}`);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    render($("log-lines"), `<div>${esc(await r.text())}</div>`);
  } else {
    const problems = $("log-level").value;
    render($("log-lines"), data.entries.filter(e => !problems || e.level !== "INFO").map(e =>
      `<div class="${{ WARNING: "warn", ERROR: "err", CRITICAL: "err" }[e.level] || ""}"><time>${new Date(e.time.replace(/(\d\d)$/, ":$1")).toLocaleString()}</time> ` +
      `${e.level === "INFO" ? "" : `<b>${t(e.level)}</b> `}${esc(tr(e.text))}</div>`).join("") || `<p class="muted">${t("No messages.")}</p>`);
  }
  showError("", "log-error");
}
$("log-source").onchange = $("log-level").onchange = () => loadLog().catch(err => showError(err, "log-error"));

// --- filament library ---

async function loadFilaments() {
  $("spools").innerHTML = "";
  if (!meta.cloud.logged_in) { $("spool-status").textContent = t("Needs the Bambu login (tab Settings)."); return; }
  try {
    const spools = await api("api/filaments");
    $("spool-status").textContent = t("{n} spool(s) in the Bambu account", { n: spools.length });
    $("spools").innerHTML = spools.map(s => `<div class="spool-card"><span class="spool big" ${color(s.color)}></span><div>
      <b>${esc(s.name)}</b> <span class="muted">${esc(s.vendor)} · ${esc(s.type)}</span>
      <progress max="${s.total_g || 1}" value="${s.net_g}"></progress>${t("{net} of {total} g left", { net: s.net_g, total: s.total_g })}
      <div class="muted">${esc(s.note)}</div></div></div>`).join("");
  } catch (err) {
    $("spool-status").textContent = tr(err.message);
    if ((await api("api/meta").catch(() => meta)).cloud.expired) await loadMeta();  // offers the login
  }
}
$("spool-btn").onclick = loadFilaments;

// --- stored files ---

function fmtSize(bytes) { return bytes < 1e6 ? `${Math.ceil(bytes / 1e3)} KB` : `${(bytes / 1e6).toLocaleString(LANG, { maximumFractionDigits: 1 })} MB`; }
function fileName(name) { return name.replace(/(\.gcode)?\.3mf$|\.gcode$/i, ""); }
let storedFiles = {};
async function openFile(serial, source, file) {
  openSheet(fileName(file.name), `<p class="muted">${t(source === "printer" ? "Loading from the printer…" : "Loading…")}</p><progress></progress>`);
  const body = $("sheet-body"), bar = body.querySelector("progress"), gone = () => !bar.isConnected || !$("sheet").open;
  try {
    const info = await api(`api/printers/${serial}/files/open`, { json: { source, path: file.path, size: file.size } });
    if (gone()) return;
    const slice = () => { $("sheet").close(); showError(""); openTab("print"); $("printer").value = serial; selectMachine(); showModel(info); $("model-info").scrollIntoView(); };
    if (!info.sliced.length) {
      if (!info.model_plates.length) throw new Error("the file has neither G-code nor a model");
      return slice();
    }
    const { trays, suggestion } = await api(`api/mapping?${new URLSearchParams({ file_id: info.file_id, printer: serial })}`);
    if (gone()) return;
    showFile(serial, info, trays, suggestion, slice);
  } catch (err) { if (!gone()) { body.innerHTML = ""; showError(err, "sheet-error"); } }
}
function showFile(serial, info, trays, map, slice) {
  const other = info.printer_model && info.printer_model !== printerModel(serial);
  const used = [...new Map(info.sliced.flatMap(p => p.filaments).map(f => [f.id, f])).values()].sort((a, b) => a.id - b.id);
  const options = keys => keys.map(k => `<label><input type="checkbox" name="${k}" ${$(`opt-${k}`).checked ? "checked" : ""}>
      ${esc($(`opt-${k}`).parentElement.textContent.trim())}</label>`).join("");
  $("sheet-body").innerHTML = `<form id="file-form">
    ${info.sliced.map((p, i) => `<label class="file-plate"><img alt="" src="api/files/${info.file_id}/image?plate=${p.plate}" onerror="this.remove()">
      <span>${info.sliced.length > 1 ? `<input type="checkbox" name="plate" value="${p.plate}" ${i ? "" : "checked"}> <b>${t("Plate")} ${p.plate}</b>` : ""}
      ${facts(fmtTime(p.prediction_s), `${p.weight_g} g`, t("{n} object(s)", { n: p.objects }))}<span class="muted">${esc(info.machine)}</span></span></label>`).join("")}
    ${other ? `<p class="warn">${t("⚠ Sliced for {model}, not for this printer.", { model: esc(info.printer_model) })}</p>` : ""}
    ${used.map(f => `<div role="radiogroup" aria-label="${t("Filament {n}", { n: f.id })}">${swatch(f.color)} <b>${t("Filament {n}", { n: f.id })}</b> ${esc(f.type)}
      <div class="trays">${trays.map((tray, k) => `<label class="chip" title="${esc(tray.name)}"><input type="radio" name="tray-${f.id}" value="${k}"
        ${map[f.id - 1] === tray.slot ? "checked" : ""} ${tray.empty ? "disabled" : ""}>${trayInfo(tray)}</label>`).join("")}</div><p class="warn" id="tray-warn-${f.id}"></p></div>`).join("")}
    <div class="checks">${options(MAIN_OPTIONS)}</div>
    <details><summary>${t("More print options")}</summary><div class="checks">${options(OPTIONS.filter(k => !MAIN_OPTIONS.includes(k)))}</div></details>
    <button data-mode="queue">${t("Add to pipeline")}</button>
    <button data-mode="now" class="secondary">${t("Print now (plate is empty)")}</button>
    ${info.model_plates.length ? `<button type="button" class="secondary" data-slice>${t("Slice again with other settings")}</button>`
      : `<p class="muted">${t("Contains only G-code, so it cannot be sliced again.")}</p>`}</form>`;
  const form = $("file-form"), chosen = f => trays[form.querySelector(`[name="tray-${f.id}"]:checked`)?.value];
  form.onchange = () => used.forEach(f => {
    const tray = chosen(f);
    $(`tray-warn-${f.id}`).textContent = tray?.type && f.type && tray.type.toUpperCase() !== f.type.toUpperCase()
      ? t("⚠ Filament {n} is {type}, but {tray} holds {other}.", { n: f.id, type: f.type, tray: trayLabel(tray), other: tray.type }) : "";
  });
  form.onchange();
  form.querySelector("[data-slice]")?.addEventListener("click", slice);
  form.onsubmit = async e => {
    e.preventDefault();
    if (other && !confirm(`${t("⚠ Sliced for {model}, not for this printer.", { model: info.printer_model })}\n\n${t("Start anyway?")}`)) return;
    const mapping = [];
    for (let i = 0; i < Math.max(0, ...used.map(f => f.id)); i++) mapping[i] = null;
    used.forEach(f => { mapping[f.id - 1] = chosen(f)?.slot ?? null; });
    const buttons = form.querySelectorAll("button");
    showError("", "sheet-error");
    buttons.forEach(b => { b.disabled = true; });
    try {
      await api(`api/files/${info.file_id}/print`, { json: {
        printer: serial, print: e.submitter.dataset.mode, mapping,
        plates: info.sliced.length > 1 ? [...form.querySelectorAll("[name=plate]:checked")].map(p => +p.value) : [info.sliced[0].plate],
        options: Object.fromEntries(OPTIONS.map(k => [k, form.elements[k].checked])),
      } });
      $("sheet").close();
      openTab("pipeline");
    } catch (err) { showError(err, "sheet-error"); }
    buttons.forEach(b => { b.disabled = false; });
  };
}
$("file-lists").onclick = e => {
  const key = e.target.closest("[data-file]")?.dataset.file;
  if (key) openFile(...storedFiles[key]);
};
function loadFiles() {
  storedFiles = {};
  const lists = (meta.printers || []).flatMap(p => [["printer", "On the printer (SD card)"], ["cache", "In Home Assistant"]].map(([source, title]) => ({ p, source, title })));
  $("file-lists").innerHTML = lists.map(l => `<section><details ${localStorage.getItem(`filesClosed-${l.p.serial}-${l.source}`) ? "" : "open"}><summary class="head"><h2>${meta.printers.length > 1 ? `${esc(l.p.name)}: ` : ""}${t(l.title)}</h2>
    <span class="muted"></span></summary><div class="files muted">${t("Loading…")}</div></details></section>`).join("");
  lists.forEach(async ({ p, source }, n) => {
    const section = $("file-lists").children[n], body = section.querySelector(".files"), key = `filesClosed-${p.serial}-${source}`;
    section.querySelector("details").ontoggle = e => e.target.open ? localStorage.removeItem(key) : localStorage.setItem(key, 1);
    try {
      const files = await api(`api/printers/${p.serial}/files?source=${source}`);
      section.querySelector(".head span").textContent = files.length ? `${t("{n} file(s)", { n: files.length })} · ${fmtSize(files.reduce((sum, f) => sum + f.size, 0))}` : "";
      body.classList.toggle("muted", !files.length);
      files.forEach((f, i) => { storedFiles[`${n}-${i}`] = [p.serial, source, f]; });
      body.innerHTML = files.map((f, i) => `<div class="item">${f.image ? thumb(`api/printers/${p.serial}/files/image?path=${encodeURIComponent(f.image)}`)
        : `<span class="thumb file-icon">${/\.(avi|mp4)$/i.test(f.name) ? ICONS.camera : ICONS.file}</span>`}<div><b>${esc(fileName(f.name))}</b>` +
        facts(/\.(avi|mp4)$/i.test(f.name) ? t("Timelapse") : /\.gcode$/i.test(f.name) ? "G-code" : t("Print file"), fmtSize(f.size), new Date(f.modified * 1000).toLocaleDateString(LANG)) + `</div>${/\.3mf$/i.test(f.name) ? `<button class="secondary" data-file="${n}-${i}">${t("Print")}</button>` : ""}
          <a class="round" download href="api/printers/${p.serial}/files/download?${esc(new URLSearchParams({ source, path: f.path, size: f.size }))}" aria-label="${t("Download")}: ${esc(f.name)}" title="${t("Download")}">${ICONS.download}</a></div>`).join("") || t("No files.");
    } catch (err) { body.className = "files err"; body.textContent = tr(err.message); }
  });
}
$("files-btn").onclick = loadFiles;

// --- entity fields ---

// Text fields with completion, as in Home Assistant. items: [{id, name}]; save(values) stores the new choice.
function entityFields(box, { items, values, multi, label, accept, likely = () => false, save }) {
  const root = document.createElement("div"), rows = () => multi ? [...values, ""] : [values[0] || ""];
  const nameOf = id => items.find(i => i.id === id)?.name || "";
  box.replaceChildren(root);
  function draw() {
    root.innerHTML = rows().map((v, i) => `<div class="entity"><input type="text" data-i="${i}" value="${esc(v)}" placeholder="${t("Type a name or an entity")}" aria-label="${esc(label)}"
      role="combobox" aria-expanded="false" autocomplete="off" autocapitalize="off" spellcheck="false">` +
      (v ? `<button type="button" class="secondary" data-clear-entity="${i}" aria-label="${t("Remove")}" title="${t("Remove")}">✕</button><span class="muted">${esc(nameOf(v))}</span>` : "") + `<div class="matches"></div></div>`).join("");
  }
  async function commit(i, value) {
    const next = rows();
    next[i] = value;
    const unique = [...new Set(next.filter(Boolean))];
    if (unique.join() !== values.join() && await save(unique)) values = unique;
    draw();
  }
  const matchesOf = input => input.parentElement.querySelector(".matches");
  function close(input) { matchesOf(input).innerHTML = ""; input.setAttribute("aria-expanded", false); }
  function open(input) {
    const own = rows()[input.dataset.i], text = input.value === own ? "" : input.value.toLowerCase();  // unchanged: show all
    const words = text.split(/\s+/).filter(Boolean), found = items.filter(i => (i.id === own || !values.includes(i.id)) && words.every(w => `${i.name} ${i.id}`.toLowerCase().includes(w)))
      .sort((a, b) => likely(b) - likely(a));
    matchesOf(input).innerHTML = found.slice(0, 8).map((i, n) => `<button type="button" tabindex="-1" data-choose="${esc(i.id)}" class="${n ? "" : "first"}"><b>${esc(i.name)}</b><span class="muted">${esc(i.id)}</span></button>`).join("") +
      (found.length > 8 ? `<p class="muted">${t("{n} more, type to narrow down", { n: found.length - 8 })}</p>` : found.length ? "" : `<p class="muted">${t("Nothing found.")}</p>`);
    input.setAttribute("aria-expanded", true);
  }
  root.addEventListener("focusin", e => { if (e.target.dataset.i) { e.target.select(); open(e.target); } });
  root.addEventListener("input", e => open(e.target));
  root.addEventListener("focusout", e => {
    const input = e.target, i = input.dataset.i;
    if (!i || !input.isConnected) return;
    const text = input.value.trim(), old = rows()[i];
    close(input);
    if (text !== old && (!text || accept.test(text))) commit(i, text); else input.value = old;  // incomplete text is dropped
  });
  root.addEventListener("mousedown", e => { if (e.target.closest(".matches")) e.preventDefault(); });  // the field keeps the focus
  root.addEventListener("click", e => {
    const d = e.target.closest("button")?.dataset;
    if (d?.choose) commit(e.target.closest(".entity").querySelector("input").dataset.i, d.choose);
    else if (d?.clearEntity) commit(d.clearEntity, "");
  });
  root.addEventListener("keydown", e => {
    const input = e.target;
    if (!input.dataset.i) return;
    const list = [...matchesOf(input).querySelectorAll("button")], at = list.findIndex(b => b.classList.contains("first"));
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!list.length) return;
      list[at]?.classList.remove("first");
      list[(at + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length].classList.add("first");
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (!input.value.trim() || !list.length) input.blur(); else commit(input.dataset.i, list[at].dataset.choose);
    } else if (e.key === "Escape") { input.value = rows()[input.dataset.i]; input.blur(); }
  });
  draw();
}

// --- power plug and lights ---

const switchError = err => showError(err, "switch-error");
let switches = { plugs: {}, lights: [] };
async function saveSwitches(change) {
  switchError("");
  try { switches = await api("api/switches", { json: { ...switches, ...change } }); poll(); return true; } catch (err) { switchError(err); return false; }
}
async function loadSwitches() {
  if (!meta.printers) return;  // loadMeta calls again
  switchError("");
  const [saved, found] = await Promise.all([api("api/switches"), api("api/entities").catch(err => { switchError(err); return []; })]);  // typing works without the list
  switches = saved;
  const items = found.map(e => ({ id: e.entity, name: e.name }));
  $("switch-list").innerHTML = meta.printers.map(p => `<h3>${t("Power plug")}: ${esc(p.name)}</h3><div></div>`).join("") + `<h3>${t("Additional lights")}</h3><div></div>`;
  const boxes = $("switch-list").querySelectorAll(":scope > div");
  meta.printers.forEach((p, n) => entityFields(boxes[n], { items: items.filter(i => !i.id.startsWith("light.")), values: [switches.plugs[p.serial]].filter(Boolean),
    label: `${t("Power plug")}: ${p.name}`, accept: /^(switch|input_boolean)\.[a-z0-9_]+$/, likely: i => /druck|print|3d|bambu/i.test(`${i.name} ${i.id}`),
    save: ([entity]) => saveSwitches({ plugs: { ...switches.plugs, [p.serial]: entity || "" } }) }));
  entityFields(boxes[boxes.length - 1], { items, values: switches.lights, multi: true, label: t("Additional lights"), accept: /^(light|switch|input_boolean)\.[a-z0-9_]+$/,
    likely: i => i.id.startsWith("light."), save: lights => saveSwitches({ lights }) });
}

// --- notifications ---

const notifyError = err => showError(err, "notify-error"), notifyForm = $("notify-form"), KINDS = ["finished", "error", "pause", "start"];
let phones = [];
async function saveNotify(chosen) {
  notifyError("");
  try {
    await api("api/notify", { json: { phones: chosen.map(p => p.replace("notify.", "")), ...Object.fromEntries(KINDS.map(k => [k, notifyForm.elements[k].checked])) } });
    phones = chosen;
    $("notify-test").disabled = !phones.length;
    return true;
  } catch (err) { notifyError(err); return false; }
}
async function loadNotify() {
  const saved = await api("api/notify");
  phones = saved.phones.map(p => `notify.${p}`);
  for (const kind of KINDS) notifyForm.elements[kind].checked = saved[kind];
  $("notify-test").disabled = !phones.length;
  entityFields($("notify-phones"), { items: saved.available.map(p => ({ id: `notify.${p.action}`, name: p.name })), values: phones, multi: true, label: t("Phones"), accept: /^notify\.[a-z0-9_]+$/, save: saveNotify });
}
notifyForm.onsubmit = e => e.preventDefault();
notifyForm.onchange = e => { if (KINDS.includes(e.target.name)) saveNotify(phones); };
$("notify-test").onclick = async e => {
  notifyError("");
  try {
    await api("api/notify/test", { json: {} });
    e.target.textContent = t("Sent.");
    setTimeout(() => { e.target.textContent = t("Send a test message"); }, 2000);
  } catch (err) { notifyError(err); }
};

// --- MakerWorld ---

// The view on the screen: {title, url, offset, sort} for a list, {title} for a model. Earlier ones are kept with their content for "Back".
let mwView = null;
const mwBack = [];
function mwCard(cover, title, detail, onclick, badges = "", kind = "") {
  const b = document.createElement("button");
  b.className = kind;
  b.innerHTML = `<img loading="lazy" referrerpolicy="no-referrer" alt="" src="${esc(cover)}"><br>${badges}<b>${esc(title)}</b><br><span class="muted">${esc(detail)}</span>`;
  b.onclick = onclick;
  $("mw-results").append(b);
}
function mwOpen(view) {
  if (mwView) mwBack.push({ view: mwView, q: $("mw-q").value, status: $("mw-status").textContent, about: [...$("mw-about").childNodes],
    results: [...$("mw-results").childNodes], more: !$("mw-more").classList.contains("hidden"), scroll: $("mw").scrollTop });
  mwShow(view, { q: view.q ?? $("mw-q").value, status: "", about: [], results: [], more: false, scroll: 0 });
}
function mwShow(view, s) {
  mwView = view;
  $("mw-q").value = s.q;
  $("mw-title").textContent = view.title;
  $("mw-status").textContent = s.status;
  $("mw-about").replaceChildren(...s.about);
  $("mw-results").replaceChildren(...s.results);
  $("mw-sort").value = view.sort || "";
  show("mw-sort", view.sort != null);
  show("mw-back", mwBack.length);
  show("mw-more", s.more);
  $("mw").scrollTop = s.scroll;
}
async function mwLoad(view) {
  const sort = view.sort;
  $("mw-status").textContent = t("Loading…");
  $("mw-more").disabled = true;
  try {
    const r = await api(`${view.url}offset=${view.offset}${sort ? `&sort=${sort}` : ""}`);
    if (view !== mwView || sort !== view.sort) return;  // another view was opened meanwhile
    r.hits.forEach(h => h.uid
      ? mwCard(h.avatar, h.name, [`@${h.handle}`, t("{n} models", { n: h.models.toLocaleString() }), t("{n} followers", { n: h.followers.toLocaleString() })].join(" · "), () => mwUploads(h.uid, h.name), "", "mw-user")
      : mwCard(h.cover, h.title, `${h.creator} · ${t("{n} downloads", { n: h.downloads.toLocaleString() })}`, () => mwModel(h)));
    view.offset += r.hits.length;
    $("mw-status").textContent = !r.total ? t("Nothing found.") : t(view.users ? "{n} users" : "{n} models", { n: r.total.toLocaleString() }) +
      (meta.cloud.logged_in ? "" : ` · ${t("downloading needs the Bambu login")}`);
    show("mw-more", r.hits.length && view.offset < r.total);
  } catch (err) { if (view === mwView) $("mw-status").textContent = tr(err.message); }
  finally { $("mw-more").disabled = false; }
}
function mwList(view) { mwOpen({ offset: 0, ...view }); mwLoad(mwView); }
function mwSearch(q) {
  const user = q.startsWith("@"), text = user ? q.slice(1).trim() : q;
  if (!text.replace("#", "").trim()) return;
  mwList(user ? { q, title: t("Users: {name}", { name: text }), url: `api/makerworld/users?${new URLSearchParams({ q: text })}&`, users: true }
    : { q, title: q, url: `api/makerworld/search?${new URLSearchParams({ q })}&`, sort: "" });
}
function mwUploads(uid, name) { mwList({ title: t("Models by {name}", { name }), url: `api/makerworld/users/${uid}?`, sort: "" }); }
async function mwModel(hit) {
  const view = { title: hit.title };
  mwOpen(view);
  $("mw-status").textContent = t("Loading print profiles…");
  try {
    const m = await api(`api/makerworld/design/${hit.id}`);
    if (view !== mwView) return;
    $("mw-status").textContent = t("Choose a print profile");
    $("mw-about").innerHTML = (m.uid ? `<button class="secondary" data-uid="${esc(m.uid)}">${esc(t("All models by {name}", { name: m.creator }))}</button>` : "") +
      (m.tags.length ? `<div class="mw-tags">${m.tags.map(tag => `<button class="state" data-tag="${esc(tag)}">#${esc(tag)}</button>`).join("")}</div>` : "");
    $("mw-about").querySelectorAll("button").forEach(b => { b.onclick = () => b.dataset.uid ? mwUploads(b.dataset.uid, m.creator) : mwSearch(`#${b.dataset.tag}`); });
    m.profiles.forEach((p, i) => mwCard(p.cover, p.title, [t("{n} prints", { n: p.prints.toLocaleString() }),
      p.rating != null && `★ ${p.rating.toLocaleString()} (${p.ratings.toLocaleString()})`, fmtTime(p.prediction_s), `${p.weight_g} g`,
      t("{n} filament(s)", { n: p.materials })].filter(Boolean).join(" · "), () => {
      $("mw-url").value = `https://makerworld.com/en/models/${hit.id}#profileId-${p.profile_id}`;
      $("mw").close();
      $("mw-url-form").requestSubmit();
    }, `<span class="badges"><span class="state ${p.by_author ? "author" : ""}">${esc(p.by_author ? t("By the model author") : t("By {name}", { name: p.creator }))}</span>` +
      (!i && p.prints ? `<span class="state">${t("Most printed")}</span>` : "") + `</span>`));
  } catch (err) { if (view === mwView) $("mw-status").textContent = tr(err.message); }
}
$("mw-search-btn").onclick = () => $("mw").showModal();
$("mw-close").onclick = () => $("mw").close();
$("mw-form").onsubmit = e => { e.preventDefault(); mwSearch($("mw-q").value.trim()); };
$("mw-fav").onclick = () => mwList({ q: "", title: t("My favorites"), url: "api/makerworld/favorites?" });
$("mw-more").onclick = () => mwLoad(mwView);
$("mw-back").onclick = () => { const last = mwBack.pop(); mwShow(last.view, last); };
$("mw-sort").onchange = e => { Object.assign(mwView, { sort: e.target.value, offset: 0 }); $("mw-results").innerHTML = ""; mwLoad(mwView); };

openTab(location.hash.slice(1));
// Home Assistant can still be starting: try again until the printers are there.
function start(failed) {
  loadMeta().then(() => { if (failed) { showError(""); poll(); } }).catch(err => { showError(err); setTimeout(() => start(true), 5000); });
}
start(false);
setInterval(() => { if (!document.hidden) poll(); }, 3000);
