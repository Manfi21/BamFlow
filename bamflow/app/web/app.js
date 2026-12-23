const $ = id => document.getElementById(id);
const FROM_3MF = "";
const OPTIONS = ["bed_leveling", "flow_cali", "vibration_cali", "layer_inspect", "timelapse"];
const TABS = { print: "print", pipeline: "pipeline-page", filament: "filament", account: "account", log: "log" };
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
  await Promise.all([loadMapping(), loadTweaks()]);
}
function summarize() {
  const label = id => $(id).selectedOptions[0]?.text || "";
  $("summary").textContent = [label("machine"), `${label("process")}${model?.kind === "3mf" && !$("process").value ? `: ${model.process}` : ""}`,
    `${t("Bed type")}: ${label("bed")}`].join(" · ");
}
function filamentRefs() { return [...document.querySelectorAll(".fil")].map(s => s.value); }

$("machine").onchange = () => loadPresets().catch(showError);
$("process").onchange = () => { summarize(); loadTweaks().catch(showError); };
$("bed").onchange = summarize;
$("printer").onchange = () => { selectMachine(); loadPresets().catch(showError); };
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
  tweaks = {};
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
  loadModel("Uploading…", report => new Promise((resolve, reject) => {  // fetch() has no upload progress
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
let tweaks = {}, tweakSpec = {}, tweakRequest = 0;

const tweakValue = key => tweaks[key] ?? tweakSpec[key].value;
function tweakUsed(key) {
  if (tweakValue("spiral_mode") === "1" && ["enable_support", "wall_loops", "sparse_infill_density", "sparse_infill_pattern", "top_shell_layers"].includes(key)) return false;
  if (key.startsWith("support_")) return tweakUsed("enable_support") && tweakValue("enable_support") === "1";
  return key !== "brim_width" || tweakValue("brim_type") === "outer_only";
}
function usedTweaks() { return Object.fromEntries(Object.entries(tweaks).filter(([key]) => tweakUsed(key))); }
async function loadTweaks() {
  if (!model) return;
  const id = ++tweakRequest;
  const spec = await api(`api/tweaks?${new URLSearchParams({ file_id: model.file_id, machine: $("machine").value, process: $("process").value })}`);
  if (id !== tweakRequest) return;
  tweakSpec = spec;
  const name = (key, v) => t({ 0: "Off", 1: "On" }[typeof spec[key].rule[0] === "string" && v] || v);
  const field = key => {
    const { value, rule } = spec[key], attributes = `id="tweak-${key}" data-tweak="${key}"`;
    return `<div><label for="tweak-${key}">${t(TWEAKS[key])}</label>` + (typeof rule[0] === "string"
      ? `<select ${attributes}><option value="">${esc(t("Preset: {value}", { value: name(key, value) }))}</option>` +
        rule.map(v => `<option value="${esc(v)}">${esc(name(key, v))}</option>`).join("") + `</select>`
      : `<input type="number" ${attributes} min="${rule[0]}" max="${rule[1]}" step="${rule[2]}" placeholder="${esc(value)}">`) + `</div>`;
  };
  const keys = Object.keys(TWEAKS);
  $("tweaks").innerHTML = keys.slice(0, TWEAKS_VISIBLE).map(field).join("");
  $("tweaks-more").innerHTML = keys.slice(TWEAKS_VISIBLE).map(field).join("");
  document.querySelectorAll("[data-tweak]").forEach(e => {
    e.value = tweaks[e.dataset.tweak] ?? "";
    e.onchange = () => {
      if (e.value === "") delete tweaks[e.dataset.tweak]; else tweaks[e.dataset.tweak] = e.value;
      updateTweaks();
    };
  });
  updateTweaks();
}
function updateTweaks() {
  document.querySelectorAll("[data-tweak]").forEach(e => {
    const key = e.dataset.tweak;
    e.parentElement.classList.toggle("hidden", !tweakUsed(key));
    e.parentElement.classList.toggle("changed", key in tweaks);
  });
  show("tweaks-reset", Object.keys(tweaks).length);
  $("tweaks-hint").textContent = tweakValue("spiral_mode") === "1" ? t("Vase mode prints one wall without infill, top layers and supports.") : "";
}
$("tweaks-reset").onclick = () => { tweaks = {}; loadTweaks().catch(showError); };

// --- slice jobs ---

document.querySelectorAll("[data-submit]").forEach(button => button.onclick = async () => {
  showError("");
  const invalid = [...document.querySelectorAll("[data-tweak]")].find(e => tweakUsed(e.dataset.tweak) && !e.checkValidity());
  if (invalid) {
    if (invalid.closest("details")) invalid.closest("details").open = true;
    invalid.reportValidity();
    return;
  }
  button.disabled = true;
  try {
    await api("api/jobs", { json: {
      file_id: model.file_id, printer: $("printer").value, machine: $("machine").value, process: $("process").value,
      filaments: filamentRefs(), bed_type: $("bed").value, plate, copies: +$("copies").value, print: button.dataset.submit, mapping,
      tweaks: usedTweaks(),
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
      `<span class="buttons">` + (j.output && !busy ? `<button class="secondary" data-requeue="${j.id}">${t("Add to pipeline")}</button>` : "") +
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
  return `<div class="head"><h2>${esc(q.name)}</h2><span class="state">${t(s.print_status || "unknown")}</span></div>` +
    facts(s.nozzle_temp && t("Nozzle {t} °C", { t: Math.round(s.nozzle_temp) }), s.bed_temp && t("Bed {t} °C", { t: Math.round(s.bed_temp) })) +
    (s.locked ? `<p class="warn">⚠ ${esc(tr(`${q.name} blocks print starts: turn on LAN-only and developer mode on the printer`))}</p>` : "");
}
function ams(list) {
  return list.length ? `<div class="ams">${list.map(tray =>
    `<div class="tray ${tray.active ? "active" : ""} ${tray.empty ? "empty" : ""}" title="${esc(tray.name)}">${trayInfo(tray)}</div>`).join("")}</div>` : "";
}

async function loadPipeline() {
  const queues = await api("api/pipeline");
  const waiting = queues.reduce((n, q) => n + q.items.length, 0);
  $("badge").textContent = waiting;
  show("badge", waiting);
  if ($("pipeline-page").hidden && $("print").hidden) return;
  const live = await Promise.all(queues.map(async q => {
    const [status, list] = await Promise.all([api(`api/printers/${q.serial}/status`).catch(() => ({})), printerTrays(q.serial)]);
    return { ...status, trays: list };
  }));
  const none = `<section>${t("No printer found in the Bambu Lab integration.")}</section>`;
  render($("printers"), queues.map((q, n) => `<section>${printerHead(q, live[n])}` +
    (isActive(live[n]) ? `<div class="now"><b>${esc(q.current?.name || live[n].subtask_name || "")}</b>${progress(live[n])}</div>` : "") +
    `${ams(live[n].trays)}</section>`).join("") || none);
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
    gcodeView = viewer.showGcode($("gcode-view"), g, colors);
    slider.max = g.layers.length;  // before value, which is clamped to max
    slider.value = g.layers.length;
    slider.disabled = false;
    slider.oninput = () => {
      gcodeView.setLayer(+slider.value);
      $("gcode-status").textContent = `${t("Layer {a} / {b}", { a: slider.value, b: g.layers.length })} · ${g.layers[slider.value - 1].z} mm` +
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
    : d?.requeue ? [`api/jobs/${d.requeue}/print`, { json: { printer: $("printer").value } }] : null;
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
  if (!meta.cloud.logged_in) { $("spool-status").textContent = t("Needs the Bambu login (tab Account)."); return; }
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

// --- MakerWorld ---

let mwOffset = 0, mwFavorites = false;
function mwCard(cover, title, detail, onclick, badges = "") {
  const b = document.createElement("button");
  b.innerHTML = `<img loading="lazy" referrerpolicy="no-referrer" alt="" src="${esc(cover)}"><br>${badges}<b>${esc(title)}</b><br><span class="muted">${esc(detail)}</span>`;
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
    profiles.forEach((p, i) => mwCard(p.cover, p.title, [t("{n} prints", { n: p.prints.toLocaleString() }),
      p.rating != null && `★ ${p.rating.toLocaleString()} (${p.ratings.toLocaleString()})`, fmtTime(p.prediction_s), `${p.weight_g} g`,
      t("{n} filament(s)", { n: p.materials })].filter(Boolean).join(" · "), () => {
      $("mw-url").value = `https://makerworld.com/en/models/${hit.id}#profileId-${p.profile_id}`;
      $("mw").close();
      $("mw-url-form").requestSubmit();
    }, `<span class="badges"><span class="state ${p.by_author ? "author" : ""}">${esc(p.by_author ? t("By the model author") : t("By {name}", { name: p.creator }))}</span>` +
      (!i && p.prints ? `<span class="state">${t("Most printed")}</span>` : "") + `</span>`));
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
