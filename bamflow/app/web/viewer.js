// 3D preview of an STL file or a 3MF plate.
import * as THREE from "three";
import { OrbitControls } from "../three/OrbitControls.js";
import { STLLoader } from "../three/STLLoader.js";

let view = null;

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

export function show(container, content) {
  view ||= createView(container);
  if (view.content) {
    view.scene.remove(view.content);
    view.content.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); });
  }
  container.replaceChildren(view.renderer.domElement);
  content.updateMatrixWorld(true);  // the box needs the fixed part matrices
  const box = new THREE.Box3().setFromObject(content), size = box.getSize(new THREE.Vector3()), center = box.getCenter(new THREE.Vector3());
  const root = view.content = new THREE.Group();
  content.position.set(-center.x, -center.y, -box.min.z);
  const cells = Math.ceil(Math.max(size.x, size.y) / 10) + 2;  // 10 mm grid
  const grid = new THREE.GridHelper(cells * 10, cells, 0x888888, 0xaaaaaa);
  grid.rotation.x = Math.PI / 2;
  grid.position.z = -.1;
  root.add(content, grid);
  view.scene.add(root);
  const aspect = container.clientWidth / container.clientHeight || 1;  // 0/0 while the tab is hidden
  const radius = Math.max(size.length() / 2, 5);
  view.camera.near = radius / 50;
  view.camera.far = radius * 50;
  view.camera.position.set(-.5, -1, .9).normalize().multiplyScalar(radius * 3.3 / Math.min(1, aspect));
  view.camera.position.z += size.z / 2;
  view.camera.updateProjectionMatrix();
  view.controls.target.set(0, 0, size.z / 2);
  view.controls.update();
  view.render();
  return size.toArray().map(v => Math.round(v * 10) / 10);
}
