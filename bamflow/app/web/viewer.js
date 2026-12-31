// 3D preview of an STL file, a 3MF plate or G-code.
import * as THREE from "three";
import { OrbitControls } from "../three/OrbitControls.js";
import { STLLoader } from "../three/STLLoader.js";
import { parseStream } from "./gcode.js";

const views = new Map();  // container -> view

function createView(container) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(40, 1, 1, 10000);
  camera.up.set(0, 0, 1);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x777777, 2.2), camera);
  const light = new THREE.DirectionalLight(0xffffff, 1.8);
  light.position.set(1, 2, 1);
  camera.add(light);
  const controls = new OrbitControls(camera, renderer.domElement);
  const render = () => renderer.render(scene, camera);
  controls.addEventListener("change", render);
  new ResizeObserver(() => {
    const { clientWidth: w, clientHeight: h } = container;
    if (!w || !h) return;
    renderer.setSize(w, h);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    render();
  }).observe(container);
  return { renderer, scene, camera, controls, render, content: null };
}

const bytes = text => Uint8Array.from(atob(text), c => c.charCodeAt(0)).buffer;

function material(color) {
  const valid = /^#[0-9a-f]{6}/i.test(color || "");
  return new THREE.MeshStandardMaterial({ color: valid ? color.slice(0, 7) : "#9e9e9e", roughness: .75, flatShading: true, side: THREE.DoubleSide });
}

function build(plate) {
  const group = new THREE.Group();
  const geometries = plate.meshes.map(m => {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(bytes(m.v)), 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array(bytes(m.t)), 1));
    return g;
  });
  for (const p of plate.parts) {
    const mesh = new THREE.Mesh(geometries[p.mesh], material(p.color)), m = p.matrix;
    mesh.matrixAutoUpdate = false;
    mesh.matrix.set(m[0], m[3], m[6], m[9], m[1], m[4], m[7], m[10], m[2], m[5], m[8], m[11], 0, 0, 0, 1);
    group.add(mesh);
  }
  return group;
}

export async function load(url, isStl) {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
  if (!isStl) return build(await r.json());
  const group = new THREE.Group();
  group.add(new THREE.Mesh(new STLLoader().parse(await r.arrayBuffer()), material()));
  return group;
}

export function clear(container) {
  const view = views.get(container);
  if (!view?.content) return;
  view.scene.remove(view.content);
  view.content.traverse(o => { o.geometry?.dispose(); o.material?.map?.dispose(); o.material?.dispose(); });
  view.content = null;
}

/** Move the content so that the middle of its bed is at 0/0. */
function place(content, box, bed, plates) {
  const middle = (low, high, center) => {
    if (!plates) return (low + high) / 2;
    // BambuStudio puts the plates of a project side by side, with a gap of a fifth of the bed.
    const size = high - low, step = size * 1.2;
    return (low + high) / 2 + Math.floor((center - low + size * .1) / step) * step;
  };
  const center = box.getCenter(new THREE.Vector3());
  content.position.set(bed ? -middle(bed[0], bed[2], center.x) : -center.x, bed ? -middle(bed[1], bed[3], center.y) : -center.y, -box.min.z);
}

/** Bed with a 10 mm grid and a label at the front edge. */
function drawBed(bed, label) {
  const group = new THREE.Group(), w = bed[2] - bed[0], d = bed[3] - bed[1], x = w / 2, y = d / 2, thin = [];
  for (let i = 10; i < w; i += 10) thin.push(i - x, -y, 0, i - x, y, 0);
  for (let i = 10; i < d; i += 10) thin.push(-x, i - y, 0, x, i - y, 0);
  const lines = (points, color, opacity) => new THREE.LineSegments(new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(points, 3)),
    new THREE.LineBasicMaterial({ color, transparent: true, opacity }));
  const flat = (width, depth, options) => new THREE.Mesh(new THREE.PlaneGeometry(width, depth),
    new THREE.MeshBasicMaterial({ transparent: true, depthWrite: false, side: THREE.DoubleSide, ...options }));
  const canvas = document.createElement("canvas"), text = canvas.getContext("2d");
  canvas.width = 512; canvas.height = 64;
  text.font = "48px sans-serif"; text.textAlign = "center"; text.textBaseline = "middle"; text.fillStyle = "#8a8a8a";
  text.fillText(label, 256, 32);
  const front = flat(w * .6, w * .075, { map: new THREE.CanvasTexture(canvas) });
  front.position.y = -y - w * .05;
  group.add(flat(w, d, { color: 0x808080, opacity: .16 }), lines(thin, 0x888888, .35),
    lines([-x, -y, 0, x, -y, 0, x, -y, 0, x, y, 0, x, y, 0, -x, y, 0, -x, y, 0, -x, -y, 0], 0x4caf6d, 1), front);
  return group;
}

/** bed: [left, front, right, back] of the printer; from: bed the coordinates of the content refer to, plates: several beds side by side. */
export function show(container, content, { bed = null, from = null, plates = false, label = "" } = {}) {
  if (!views.has(container)) views.set(container, createView(container));
  const view = views.get(container);
  clear(container);
  container.replaceChildren(view.renderer.domElement);
  content.removeFromParent();  // shown again on another bed
  content.position.set(0, 0, 0);
  content.updateMatrixWorld(true);  // the box needs the fixed part matrices
  const box = new THREE.Box3().setFromObject(content), size = box.getSize(new THREE.Vector3());
  const root = view.content = new THREE.Group();
  place(content, box, bed && from, plates);
  const cells = Math.ceil(Math.max(size.x, size.y) / 10) + 2;  // without a known bed: grid below the model
  const ground = bed ? drawBed(bed, label) : new THREE.GridHelper(cells * 10, cells, 0x888888, 0xaaaaaa);
  if (!bed) ground.rotation.x = Math.PI / 2;
  ground.position.z = -.1;
  root.add(content, ground);
  view.scene.add(root);
  const aspect = container.clientWidth / container.clientHeight || 1;  // 0/0 while the tab is hidden
  const radius = Math.max((bed ? Math.hypot(bed[2] - bed[0], bed[3] - bed[1], size.z) : size.length()) / 2, 5);
  view.controls.zoomToCursor = !!bed;  // a small model anywhere on the bed
  view.camera.near = radius / 50;
  view.camera.far = radius * 50;
  view.camera.position.set(...(bed ? [-.25, -1, .95] : [-.5, -1, .9])).normalize().multiplyScalar(radius * (bed ? 2.3 : 3.3) / Math.min(1, aspect));
  const target = new THREE.Vector3(0, bed ? (bed[1] - bed[3]) * .09 : 0, size.z / 2);  // the front edge is nearer and needs more room
  view.camera.position.add(target);
  view.camera.updateProjectionMatrix();
  view.controls.target.copy(target);
  view.controls.update();
  view.render();
  return size.toArray().map(v => Math.round(v * 10) / 10);
}

// --- G-code ---

const FEATURES = { "Outer wall": "#ff7d38", "Inner wall": "#ffe64d", "Overhang wall": "#1f1fff", "Sparse infill": "#b03029",
  "Internal solid infill": "#9654cc", "Top surface": "#f04040", "Bottom surface": "#665cc7", "Bridge": "#4d80ba",
  "Gap infill": "#ffffff", "Support": "#00d000", "Support interface": "#008000", "Prime tower": "#b3e3ab", "Brim": "#00876e",
  "Skirt": "#00876e", "Ironing": "#ff8c69", "Priming": "#c0a0ff" };
const BOX_LIMIT = 800000;  // more segments are drawn as thin lines
// Template of one line: x along the line, y across, z down; seen from below it stays open.
const BOX = [[[0, -.5, 0], [1, -.5, 0], [1, .5, 0], [0, .5, 0], [0, 0, 1]], [[0, -.5, -1], [1, -.5, -1], [1, -.5, 0], [0, -.5, 0], [0, -1, 0]],
  [[0, .5, -1], [1, .5, -1], [1, .5, 0], [0, .5, 0], [0, 1, 0]]];
const VERTEX = `
  attribute vec3 start; attribute vec3 end; attribute vec3 tint;
  uniform float width; uniform float height;
  varying vec3 shade;
  void main() {
    vec3 along = normalize(end - start), across = vec3(-along.y, along.x, 0.);
    vec3 p = mix(start, end, position.x) + along * (position.x - .5) * width * .5 + across * position.y * width;
    p.z += position.z * height;
    vec3 n = across * normal.y + vec3(0., 0., normal.z);
    shade = tint * (.45 + .55 * max(dot(n, normalize(vec3(-.4, -.8, 1.))), 0.));
    gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.);
  }`;
const FRAGMENT = `varying vec3 shade; void main() { gl_FragColor = vec4(shade, 1.); #include <colorspace_fragment>
  }`.replace("; #include", ";\n#include");

export async function loadGcode(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
  const deflate = r.headers.get("X-Deflate") === "1";
  const g = await parseStream(deflate ? r.body.pipeThrough(new DecompressionStream("deflate-raw")) : r.body);
  if (!g.count) throw new Error("no extrusion found");
  g.bed = JSON.parse(r.headers.get("X-Bed") || "null");
  return g;
}

/** Show parsed G-code; returns functions for the layer slider and the coloring. */
export function showGcode(container, g, filamentColors, label) {
  const boxes = g.count <= BOX_LIMIT, geometry = new THREE.InstancedBufferGeometry();
  const position = [], normal = [];
  if (boxes) {
    for (const [a, b, c, d, n] of BOX) for (const p of [a, b, c, a, c, d]) { position.push(...p); normal.push(...n); }
  } else { position.push(0, 0, 0, 1, 0, 0); normal.push(0, 0, 1, 0, 0, 1); }
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(position, 3));
  geometry.setAttribute("normal", new THREE.Float32BufferAttribute(normal, 3));
  const points = g.points.subarray(0, g.count * 6), buffer = new THREE.InstancedInterleavedBuffer(points, 6);
  geometry.setAttribute("start", new THREE.InterleavedBufferAttribute(buffer, 3, 0));
  geometry.setAttribute("end", new THREE.InterleavedBufferAttribute(buffer, 3, 3));
  const tint = new THREE.InstancedBufferAttribute(new Uint8Array(g.count * 3), 3, true);
  geometry.setAttribute("tint", tint);
  const min = [Infinity, Infinity, 0], max = [-Infinity, -Infinity, 0];
  for (let i = 0; i < points.length; i++) {
    const axis = i % 3;
    if (points[i] < min[axis]) min[axis] = points[i];
    if (points[i] > max[axis]) max[axis] = points[i];
  }
  geometry.boundingBox = new THREE.Box3(new THREE.Vector3(...min), new THREE.Vector3(...max));
  const shader = new THREE.ShaderMaterial({ vertexShader: VERTEX, fragmentShader: FRAGMENT, side: THREE.DoubleSide,
    uniforms: { width: { value: g.width }, height: { value: g.height } } });
  const object = new (boxes ? THREE.Mesh : THREE.LineSegments)(geometry, shader);
  object.frustumCulled = false;
  const group = new THREE.Group();
  group.add(object);

  const rgb = c => new THREE.Color(/^#[0-9a-f]{6}/i.test(c || "") ? c.slice(0, 7) : "#9e9e9e").toArray().map(v => Math.round(v * 255));
  const color = byFilament => {
    const palette = byFilament ? Array.from({ length: 32 }, (_, i) => rgb(filamentColors[i])) : g.features.map(f => rgb(FEATURES[f]));
    const key = byFilament ? g.tools : g.types;
    for (let i = 0; i < g.count; i++) tint.array.set(palette[key[i]], i * 3);
    tint.needsUpdate = true;
  };
  color(true);
  geometry.instanceCount = g.count;
  show(container, group, { bed: g.bed, from: g.bed, label });
  const { render } = views.get(container);
  return {
    setLayer(n) { geometry.instanceCount = g.layers[n - 1].end; render(); },
    setColor(byFilament) { color(byFilament); render(); },
    legend: g.features.map(name => ({ name, color: FEATURES[name] || "#9e9e9e" })),
  };
}
