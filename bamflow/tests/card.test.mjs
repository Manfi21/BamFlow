// Run: node --test tests/card.test.mjs
import assert from "node:assert";
import { test } from "node:test";

let Card;
class Element { style = {}; children = []; append(c) { this.children.push(c); } replaceChildren(...c) { this.children = c; } }
Object.assign(globalThis, {
  HTMLElement: Element, window: {}, location: { protocol: "https:" }, customElements: { define: (_, c) => { Card = c; } },
  document: { hidden: false, createElement: () => new Element(), addEventListener() {}, removeEventListener() {} },
});
await import("../bamflow-card.js");

test("opens the page and replaces an expired session", async () => {
  let sessions = 0, state = "stopped", valid = true;
  const card = new Card();
  card.setConfig({});
  card.hass = {
    panels: { "abc_bamflow": {} }, themes: { darkMode: true },
    callWS: async ({ type, slug }) => {
      if (type.endsWith("/validate_session")) { if (!valid) throw new Error("expired"); return {}; }
      if (slug !== "abc_bamflow") throw new Error(`Addon ${slug} is not installed`);
      return type.endsWith("/session") ? { session: `s${++sessions}` } : { state, ingress_url: "/api/hassio_ingress/x/" };
    },
  };
  await card.refresh();
  assert.match(card.children[0].children[0], /abc_bamflow.*not running/);
  state = "started";
  await card.refresh();
  assert.equal(card.frame.src, "/api/hassio_ingress/x/");
  assert.equal(card.frame.style.colorScheme, "dark");
  assert.equal(sessions, 2);
  const frame = card.frame;
  valid = false;
  await card.refresh();
  assert.match(document.cookie, /^ingress_session=s3;path=\/api\/hassio_ingress\/;SameSite=Strict;Secure$/);
  assert.equal(card.frame, frame);  // the page is not reloaded
});

test("finds the app if the installed one was removed", async () => {
  await import("../bamflow-card.js?app=gone_bamflow");
  const card = new Card();
  const installed = new Set();
  const callWS = async ({ slug }) => {
    if (!installed.has(slug)) throw new Error(`Addon ${slug} is not installed`);
    return { session: "s", state: "started", ingress_url: `/${slug}/` };
  };
  card.setConfig({});
  card.hass = { callWS };
  await card.refresh();
  assert.match(card.children[0].children[0], /gone_bamflow is not installed/);
  installed.add("b3bcd4cd_bamflow");
  await card.refresh();
  assert.equal(card.frame.src, "/b3bcd4cd_bamflow/");
  const fixed = new Card();
  fixed.setConfig({ app: "own_bamflow" });
  fixed.hass = { callWS };
  await fixed.refresh();
  assert.match(fixed.children[0].children[0], /own_bamflow is not installed/);  // no other app if one is set
});
