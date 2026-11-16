import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";
import { readFile } from "node:fs/promises";
import { JSDOM } from "jsdom";

const [name, root] = process.argv.slice(2);
const source = (file) => resolve(root, "pages/dashboard/js", file);
const pure = async (file) => import(
  `data:text/javascript;base64,${(await readFile(source(file))).toString("base64")}`
);

if (name === "wheel_units") {
  const { normalizeWheelDelta } = await pure("wheel-gesture.js");
  assert.equal(normalizeWheelDelta({ deltaY: 4, deltaMode: 1 }), 64);
  assert.equal(normalizeWheelDelta({ deltaX: -5, deltaY: 2, deltaMode: 1 }), -80);
  assert.equal(normalizeWheelDelta({ deltaY: 2, deltaMode: 2, pageSize: 430 }), 860);
  assert.equal(normalizeWheelDelta({ deltaY: 91 }), 91);
} else if (name === "wheel_gesture") {
  const { createWheelGesture } = await pure("wheel-gesture.js");
  const gesture = createWheelGesture();
  for (let i = 0; i < 5; i += 1) {
    assert.equal(gesture.wheel({ delta: 140, now: i * 60, overCentered: true }).openDetail, false);
  }
  gesture.endGesture();
  const settled = gesture.snapDone({ centered: true, switched: true });
  gesture.quietElapsed(settled.token);
  assert.equal(gesture.wheel({ delta: 80, now: 900, overCentered: true }).openDetail, true);
  gesture.detailClosed();
  assert.equal(gesture.wheel({ delta: 80, now: 1500, overCentered: true }).openDetail, false);
} else {
  const dom = new JSDOM("<!doctype html><body><div id='overlay'></div></body>", {
    url: "http://localhost/", pretendToBeVisual: true,
  });
  for (const key of ["window", "document", "HTMLElement", "Element", "Node", "getComputedStyle"]) {
    globalThis[key] = dom.window[key];
  }
  globalThis.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window);
  globalThis.cancelAnimationFrame = dom.window.cancelAnimationFrame.bind(dom.window);
  globalThis.matchMedia = () => ({ matches: true, addEventListener() {}, removeEventListener() {} });
  dom.window.matchMedia = globalThis.matchMedia;
  const { openSettings } = await import(pathToFileURL(source("settings-window.js")).href);
  const original = {
    key: "birthday_info_display", name: "生日信息", control: "bool",
    description: "", notes: [], animation: "identity-birthday",
    state: { value: false }, dependency: { blocked: false, inactive: false },
  };
  const feature = { key: "optimize_identity_metadata", name: "身份", settings: [original] };
  let called = 0;
  const bridge = new Proxy({}, {
    get() { return async () => { called += 1; throw new Error("save failed"); }; },
  });
  const api = openSettings({
    overlay: document.getElementById("overlay"), feature, reducedMotion: true,
    bridge, masterEnabled: () => true, readOnly: () => false,
    onWarnings() {}, onDetails() {}, onClose() {},
  });
  try {
    const button = document.querySelector('[role="switch"]');
    assert.ok(button, "没有生成布尔控件");
    assert.equal(button.getAttribute("aria-checked"), "false");
    if (name === "settings_rollback") {
      button.click();
      await new Promise((done) => setTimeout(done, 60));
      assert.equal(called, 1);
      assert.equal(button.getAttribute("aria-checked"), "false");
    } else if (name === "settings_refresh") {
      api.refresh([{ ...original, state: { value: true },
        dependency: { blocked: true, inactive: true } }]);
      assert.equal(button.getAttribute("aria-checked"), "true");
      assert.equal(button.disabled, true);
      api.refresh([{ ...original, state: { value: false },
        dependency: { blocked: false, inactive: false } }]);
      assert.equal(button.getAttribute("aria-checked"), "false");
      assert.equal(button.disabled, false);
    } else {
      throw new Error(`未知场景：${name}`);
    }
  } finally {
    api.close();
    dom.window.close();
  }
}
console.log("functional check passed");
