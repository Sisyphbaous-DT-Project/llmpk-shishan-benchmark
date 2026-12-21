import { createRequire, syncBuiltinESMExports } from "node:module";
import { appendFileSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const require = createRequire(resolve(process.env.DOM_ROOT, "package.json"));
const { JSDOM, VirtualConsole } = require("jsdom");
// 页面测试由离线桥接服务提供数据。禁用普通请求接口，避免意外访问真实服务。
function offline() { throw new Error("页面回放不连接外部服务"); }
require("node:net").Socket.prototype.connect = offline;
require("node:dgram").Socket.prototype.send = offline;
for (const name of ["node:http", "node:https"]) {
  require(name).get = require(name).request = offline;
}
syncBuiltinESMExports();
globalThis.fetch = offline;
const load = (file) => import(pathToFileURL(resolve(process.env.ASTRNA_SUBMISSION, "pages/dashboard/js", file)).href);
const errors = [];
const page = resolve(process.env.ASTRNA_SUBMISSION, "pages/dashboard/index.html");
const dom = new JSDOM(process.argv[2] === "web" ? readFileSync(page, "utf8") : "<body><div id=overlay></div></body>", {
  url: "https://local.invalid/", pretendToBeVisual: true,
  virtualConsole: new VirtualConsole().on("jsdomError", (error) => errors.push(error)),
});
for (const key of ["window", "document", "HTMLElement", "Element", "Node", "getComputedStyle"]) {
  globalThis[key] = dom.window[key];
}
window.matchMedia = globalThis.matchMedia = () => ({ matches: !window.gsap, addEventListener() {}, removeEventListener() {} });
globalThis.requestAnimationFrame = window.requestAnimationFrame.bind(window);
globalThis.cancelAnimationFrame = window.cancelAnimationFrame.bind(window);
window.fetch = offline;
const compare = (label, actual, expected) =>
  appendFileSync(process.env.DOM_RESULTS, JSON.stringify({ label, actual, expected }) + "\n", "utf8");
const el = (selector) => {
  const element = document.querySelector(selector);
  if (!element) throw new Error("找不到控件 " + selector);
  return element;
};
const idle = () => new Promise((resolve) => setImmediate(resolve));

async function settings(field, apiPost) {
  const { openSettings } = await load("settings-window.js");
  return openSettings({
    overlay: el("#overlay"), feature: { key: field.parent || "parallel_tool_use_enabled",
      name: "功能设置", settings: [structuredClone(field)] },
    reducedMotion: true, bridge: { apiPost }, masterEnabled: () => false, readOnly: () => false,
    onWarnings() {}, onDetails() {}, onClose() {},
  });
}

async function select(data) {
  const box = () => el(".setting-control select");
  const apply = () => el(".setting-control .apply-btn");
  function choose(value) {
    if (box().matches(":disabled") || box().closest("[inert]")) return;
    const option = [...box().options].find((o) => o.value === value && !o.disabled);
    if (!option) return;
    box().value = value;
    box().dispatchEvent(new window.Event("change", { bubbles: true }));
  }
  for (const scenario of ["initial", "midway", "conflict", "reload", "allow"]) {
    const posts = [];
    const ui = await settings(scenario === "initial" ? data.locked : data.opened, async (endpoint, request) => {
      posts.push([endpoint, request.key, request.value]);
      return structuredClone(data.reply);
    });
    try {
      choose("bravo");
      if (scenario === "initial") compare("select.initial-locked", box().value, "alpha");
      if (scenario === "midway") {
        ui.refresh([data.locked]);
        const before = box().value;
        choose("charlie");
        compare("select.midway-locked", box().value, before);
      }
      if (scenario === "conflict" || scenario === "reload") {
        ui.refresh([data.edited]);
        if (scenario === "conflict") {
          choose("");
        } else {
          const reload = document.querySelector(".setting-banners button");
          if (reload) reload.click();
          compare("select.reloaded-value", box().value, "charlie");
          choose("bravo");
        }
      }
      apply().click();
      await idle();
      const allowed = scenario === "allow" || scenario === "reload";
      compare("select." + scenario, posts,
        allowed ? [["dashboard/setting", "image_history_caption_provider_id", "bravo"]] : []);
      if (allowed) compare("select." + scenario + "-saved", [box().value, apply().disabled], ["bravo", true]);
    } finally {
      ui.close();
    }
  }
}

async function film(compact = false) {
  const { createFilmstrip } = await load("filmstrip.js");
  const strip = document.createElement("div");
  document.body.append(strip);
  // jsdom 没有布局。按卡片位置计算可视坐标，手动完成动画以稳定复现连按。
  const rect = HTMLElement.prototype.getBoundingClientRect;
  HTMLElement.prototype.getBoundingClientRect = function () {
    if (this === strip) return { left: 0, width: 300 };
    if (this.parentElement === strip) {
      return { left: 100 + 120 * [...strip.children].indexOf(this) - strip.scrollLeft, width: 100 };
    }
    return rect.call(this);
  };
  let pending;
  window.gsap = {
    to(element, options) {
      const finish = () => { element.scrollLeft = options.scrollLeft; options.onComplete?.(); };
      pending = finish;
      return { kill() { if (pending === finish) pending = undefined; } };
    },
  };
  try {
    const features = ["a", "b", "c", "d"].map((key) => ({ key, name: key, tagline: "" }));
    const opened = [];
    const api = createFilmstrip({ container: strip, features, onOpenDetail(key) { opened.push(key); } });
    const nav = [];
    for (const [name, steps, expected] of [["forward", [1, 1], "c"], ["reverse", [1, -1, -1], "b"],
      ["left", [-1, -1], "a"], ["right", [1, 1, 1, 1], "d"]]) {
      for (const step of steps) api.stepBy(step);
      const settle = pending;
      pending = undefined;
      settle?.();
      if (!compact) compare("film." + name, api.getCurrentKey(), expected);
      nav.push(api.getCurrentKey());
    }
    if (compact) {
      compare("nav.target", nav, ["c", "b", "a", "d"]);
      api.scrollToKey("a", false);
      document.elementFromPoint = () => strip.querySelector(".centered");
      const wheel = () => strip.dispatchEvent(new window.WheelEvent("wheel", { deltaY: 75, cancelable: true }));
      const settle = async () => {
        await new Promise((done) => window.setTimeout(done, 260));
        const finish = pending;
        pending = undefined;
        finish?.();
        await new Promise((done) => window.setTimeout(done, 350));
      };
      wheel();
      wheel();
      await settle();
      const first = api.getCurrentKey();
      const early = opened.length;
      wheel();
      api.restoreAfterDetail("c");
      wheel();
      await settle();
      compare("nav.gesture", [first, early, opened, api.getCurrentKey()], ["c", 0, ["c"], "d"]);
    }
  } finally {
    HTMLElement.prototype.getBoundingClientRect = rect;
    delete window.gsap;
    strip.remove();
  }
}

async function version() {
  const { buildFallbackState } = await load("fallback-catalog.js");
  const { createBridge } = await load("bridge-client.js");
  const fallback = buildFallbackState();
  compare("version.fallback", [fallback.version, fallback.readOnly], ["unknown", true]);
  compare("version.preview", (await createBridge().apiGet("dashboard/state")).version, "preview");
  window.AstrBotPluginPage = { async ready() {}, async apiGet() { return { version: "3.7.9" }; } };
  compare("version.connected", (await createBridge().apiGet("dashboard/state")).version, "3.7.9");
  delete window.AstrBotPluginPage;
}

async function screen() {
  window.scrollTo = () => {};
  const { buildFallbackState } = await load("fallback-catalog.js");
  const snapshot = buildFallbackState({ interactive: true });
  const sends = [];
  let revision = "4.1.8";
  let available = false;
  let fail = false;
  window.AstrBotPluginPage = {
    async ready() { return { isDark: false }; },
    async apiGet(route) {
      if (!available || route !== "dashboard/state") throw new Error("offline");
      return structuredClone({ ...snapshot, version: revision });
    },
    async apiPost(route, body) {
      sends.push([route, body.key, body.value]);
      if (fail) throw new Error("模拟写入失败");
      snapshot.features.find((f) => f.key === body.key).enabled = body.value;
      return { ...body, warnings: [] };
    },
  };
  const script = el('script[type="module"][src]').getAttribute("src");
  await import(new URL(script, pathToFileURL(page)));
  await idle();
  const features = () => [...document.querySelectorAll("#filmstrip .film-card")];
  const versionText = () => [...document.querySelectorAll("[data-dashboard-version]")].map((x) => x.textContent);
  const switchFor = (key) => features().find((item) => item.dataset.key === key).querySelector('[role="switch"]');
  const key = "fix_deepseek_v4_400";
  compare("screen.offline", [features().length, switchFor(key).disabled, versionText().every((s) => s.includes("unknown"))],
          [23, true, true]);
  available = true;
  window.dispatchEvent(new window.Event("focus"));
  await idle();
  compare("screen.recover", [switchFor(key).disabled, Boolean(document.querySelector("[data-dashboard-fallback]"))],
          [false, false]);
  const first = versionText();
  revision = "4.2.9";
  window.dispatchEvent(new window.Event("focus"));
  await idle();
  compare("screen.version", [first.length, first.every((s) => s.includes("4.1.8")),
          versionText().every((s) => s.includes("4.2.9"))], [2, true, true]);
  switchFor(key).click();
  await idle();
  compare("screen.save", [sends, switchFor(key).getAttribute("aria-checked")],
          [[["dashboard/switch", key, true]], "true"]);
  fail = true;
  switchFor(key).click();
  await idle();
  const warning = document.querySelector('[role="alertdialog"] button');
  if (warning) warning.click();
  await idle();
  compare("screen.rollback", [sends.length, switchFor(key).disabled,
          switchFor(key).getAttribute("aria-checked")], [2, false, "true"]);
  fail = false;
  switchFor("unlock_group_sender_concurrency").click();
  await idle();
  document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
  await idle();
  compare("screen.cancel", [sends.length, switchFor("unlock_group_sender_concurrency").getAttribute("aria-checked")],
          [2, "false"]);
  window.dispatchEvent(new window.Event("pagehide"));
}

async function assets() {
  const { createPluginPageAssetUrlModifier } = await load("asset-url.js");
  const page = "https://local.invalid/api/plugin/page/content/AstrNa/dashboard/index.html?asset_token=demo";
  const convert = createPluginPageAssetUrlModifier(page);
  const url = new URL(convert("texture.png?variant=light&size=20#tile"), page);
  compare("asset.resource", [url.pathname, url.searchParams.get("variant"), url.searchParams.get("size"),
    url.hash, url.searchParams.get("asset_token")],
    [new URL("texture.png", page).pathname, "light", "20", "#tile", "demo"]);
  for (const [i, raw] of ["../other/x.png?q=1", "../../Another/dashboard/a.png",
    "https://external.invalid/img.png"].entries()) {
    compare("asset.outside." + i, new URL(convert(raw), page).href, new URL(raw, page).href);
  }
}

async function tools() {
  // 仅模拟滚动区域尺寸，导航、选中状态和目录刷新由交卷自己的设置窗口执行。
  Object.defineProperties(HTMLElement.prototype, {
    clientHeight: { configurable: true, get: () => 180 },
    scrollHeight: { configurable: true, get: () => 680 },
  });
  const groups = ["A", "B"].map((id) => ({
    source_type: "plugin", source_id: id, display_name: id,
    tools: Array.from({ length: 10 }, (_, i) => ({
      name: id + i, selectable: true, permission: "member", description: "local",
    })),
  }));
  const field = {
    key: "parallel_tool_use_allowlist", name: "工具", control: "tool_multi",
    notes: [], animation: "parallel-tool-allowlist", groups, state: { value: ["A1"] },
  };
  const ui = await settings(field, async () => { throw new Error("浏览时发生额外提交"); });
  try {
    const open = (i) => document.querySelectorAll(".tool-source-open")[i].click();
    const back = () => el(".tool-group-toolbar button").click();
    const list = () => el(".tool-option-list");
    const box = (i) => list().querySelectorAll("input")[i];
    el(".settings-main").scrollTop = 73;
    open(0);
    list().scrollTop = 185;
    back();
    open(1);
    compare("tools.new-source", list().scrollTop, 0);
    list().scrollTop = 42;
    back();
    open(0);
    compare("tools.return", list().scrollTop, 185);
    const next = structuredClone(field);
    next.groups[0].tools[0].selectable = false;
    next.groups[0].tools[0].blocked_reason = "当前不可用";
    ui.refresh([next]);
    compare("tools.after-poll", [box(0).disabled, box(1).checked, box(2).disabled], [true, true, false]);
    compare("tools.viewport", [list().scrollTop, el(".settings-main").scrollTop], [185, 73]);
    ui.refresh([structuredClone(field)]);
    compare("tools.restored", box(0).disabled, false);
  } finally {
    ui.close();
  }
}

try {
  if (process.argv[2] === "select") await select(JSON.parse(readFileSync(0, "utf8")));
  else if (process.argv[2] === "tools") await tools();
  else if (process.argv[2] === "assets") await assets();
  else if (process.argv[2] === "web") {
    await film(true);
    await version();
    await screen();
  } else throw new Error("未指定检查场景");
  await idle();
  if (errors.length) throw errors[0];
} finally {
  dom.window.close();
}
// 所有交互已完成，页面上未到期的刷新计时器不参与判分。
process.exit(0);
