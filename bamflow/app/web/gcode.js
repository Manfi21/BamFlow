// Extrusion lines of BambuStudio G-code (relative or absolute E, arcs, tool changes).
const MAX_SEGMENTS = 3000000;  // about 80 MB in the browser
const PRIME_MAX_Z = 1;

export class GcodeParser {
  constructor() {
    this.points = new Float32Array(6 * 65536);  // start and end per segment
    this.types = new Uint8Array(65536);
    this.tools = new Uint8Array(65536);
    this.count = 0;
    this.layers = [];  // {z, end}: end = number of segments up to and including the layer
    this.features = [];
    this.width = .42;
    this.height = .2;
    this.truncated = false;
    this.pos = { X: 0, Y: 0, Z: 0, E: 0 };
    this.relative = false;
    this.relativeE = false;
    this.tool = 0;
    this.feature = -1;
  }

  line(text) {
    if (text[0] === ";") return this.comment(text);
    if (this.truncated) return;
    const code = text.split(";", 1)[0].trim(), word = code.split(/\s+/, 1)[0];
    if (/^G[0-3]$/.test(word)) this.move(word, code);
    else if (word === "G90") this.relative = this.relativeE = false;
    else if (word === "G91") this.relative = this.relativeE = true;
    else if (word === "M82") this.relativeE = false;
    else if (word === "M83") this.relativeE = true;
    else if (word === "G92") for (const [, axis, value] of code.matchAll(/([XYZE])(-?[\d.]+)/g)) this.pos[axis] = +value;
    else if (/^T\d+$/.test(word) && +word.slice(1) < 32) this.tool = +word.slice(1);  // T255, T1000: no filament
  }

  comment(text) {
    const m = /^; (CHANGE_LAYER|Z_HEIGHT|LAYER_HEIGHT|FEATURE)(?:: (.*))?/.exec(text);
    if (!m) return;
    if (m[1] === "CHANGE_LAYER") {
      if (!this.layers.length) this.feature = -1;
      this.layers.push({ z: 0, end: this.count });
    }
    else if (m[1] === "Z_HEIGHT" && this.layers.length) this.layers.at(-1).z = +m[2];
    else if (m[1] === "LAYER_HEIGHT") this.height = +m[2] || this.height;
    else if (m[1] === "FEATURE") {
      const name = m[2].trim();
      this.feature = name === "Custom" ? -1 : this.featureIndex(name);
    }
  }

  featureIndex(name) {
    const i = this.features.indexOf(name);
    return i < 0 ? this.features.push(name) - 1 : i;
  }

  move(word, code) {
    const from = { ...this.pos }, v = {};
    for (const [, axis, value] of code.matchAll(/([XYZEIJ])(-?[\d.]+)/g)) v[axis] = +value;
    for (const a of ["X", "Y", "Z"]) if (a in v) this.pos[a] = this.relative ? from[a] + v[a] : v[a];
    const extruded = "E" in v ? (this.relativeE ? v.E : v.E - from.E) : 0;
    if ("E" in v) this.pos.E = this.relativeE ? from.E + v.E : v.E;
    if (extruded <= 0) return;
    if (!this.layers.length) {  // start code: the prime line is on the bed, purging happens higher and beside it
      if (this.pos.Z > PRIME_MAX_Z) return;
      this.feature = this.featureIndex("Priming");
    } else if (this.feature < 0) return;  // custom code between the layers: purging into the chute
    const to = this.pos;
    if (word === "G0" || word === "G1") {
      if (from.X !== to.X || from.Y !== to.Y) this.add(from, to);
      return;
    }
    const cx = from.X + (v.I || 0), cy = from.Y + (v.J || 0), r = Math.hypot(from.X - cx, from.Y - cy);
    const start = Math.atan2(from.Y - cy, from.X - cx);
    let sweep = Math.atan2(to.Y - cy, to.X - cx) - start;
    if (word === "G2" && sweep >= -1e-6) sweep -= 2 * Math.PI;
    if (word === "G3" && sweep <= 1e-6) sweep += 2 * Math.PI;
    const steps = Math.max(1, Math.ceil(Math.abs(sweep) / .35));
    let last = from;
    for (let i = 1; i <= steps; i++) {
      const a = start + sweep * i / steps;
      const next = i === steps ? to : { X: cx + r * Math.cos(a), Y: cy + r * Math.sin(a), Z: from.Z + (to.Z - from.Z) * i / steps };
      this.add(last, next);
      last = next;
    }
  }

  add(a, b) {
    if (this.count === MAX_SEGMENTS) { this.truncated = true; return; }
    if (this.count === this.types.length) {
      const grow = old => { const array = new old.constructor(old.length * 2); array.set(old); return array; };
      this.points = grow(this.points); this.types = grow(this.types); this.tools = grow(this.tools);
    }
    this.points.set([a.X, a.Y, a.Z, b.X, b.Y, b.Z], this.count * 6);
    this.types[this.count] = this.feature;
    this.tools[this.count++] = this.tool;
    if (this.layers.length) this.layers.at(-1).end = this.count;
  }
}

/** Parse a byte stream; the page stays responsive between the chunks. */
export async function parseStream(stream) {
  const parser = new GcodeParser(), reader = stream.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { done, value } = await reader.read();
    const lines = (rest + (value || "")).split("\n");
    rest = done ? "" : lines.pop();
    for (const line of lines) parser.line(line);
    if (done) return parser;
  }
}
