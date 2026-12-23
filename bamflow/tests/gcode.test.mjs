// Run: node --test tests/gcode.test.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { parseStream } from "../app/web/gcode.js";

const GCODE = `G90
M83
G1 X5 Y5 E5
; CHANGE_LAYER
; Z_HEIGHT: 0.2
G1 X10 Y0 Z.2
; FEATURE: Outer wall
G1 X20 E.5 F1800
G1 X30 ; travel
G1 E.8
T1
G3 X10 Y0 I-10 J0 E1
; FEATURE: Custom
G1 X0 E9
T1000
; CHANGE_LAYER
; Z_HEIGHT: 0.4
; FEATURE: Inner wall
G91
G1 X1 Y1 E.1`;

test("layers, arcs, tools and skipped moves", async () => {
  const bytes = new TextEncoder().encode(GCODE);
  // split inside a line
  const p = await parseStream(new ReadableStream({ start(c) { c.enqueue(bytes.slice(0, 95)); c.enqueue(bytes.slice(95)); c.close(); } }));
  assert.deepEqual(p.features, ["Outer wall", "Inner wall"]);
  assert.deepEqual(p.layers.map(l => l.z), [.2, .4]);
  const [first, last] = p.layers.map(l => l.end);
  assert.equal(last, first + 1);
  assert.deepEqual([...p.points.slice(0, 6)].map(v => +v.toFixed(3)), [10, 0, .2, 20, 0, .2]);
  assert.deepEqual([p.tools[0], p.tools[1]], [0, 1]);
  // G3 from (30,0) to (10,0) around (20,0): counterclockwise, over positive Y
  const y = Array.from({ length: first - 1 }, (_, i) => p.points[(i + 1) * 6 + 4]);
  assert.ok(Math.max(...y) > 9.5 && Math.min(...y) > -.001);
  assert.deepEqual([...p.points.slice(first * 6, first * 6 + 6)].map(v => +v.toFixed(1)), [0, 0, .2, 1, 1, .2]);
});
