"use strict";
// 动效：页面里的切换都做成连贯的动画（一镜到底），不再瞬间硬切。
// 系统开了「减少动态效果」，或者浏览器不支持对应的能力时，全部退回原来的直接切换，功能不受影响。
//   PK.motion.list(容器, 选择器, 选项)   重新渲染列表之前调用，返回 play()：留下的滑到新位置、走掉的原地淡出、新来的浮上来，容器高度跟着变
//   PK.motion.pill(范围, 选择器, 选项)   重新渲染 / 切换选中项之前调用，返回 play()：选中的底色（或下划线）从旧位置滑到新位置
//   PK.motion.ink(范围, 选择器, 属性名)  厂商、季度这种分开的标签：新选中的从点击处晕开，旧的慢慢褪色
//   PK.motion.view(更新函数, 选项)       页面级切换（页签、评论区换视图），用浏览器的 View Transitions 推镜头
//   PK.motion.count(元素, 数值, 格式化)  数字滚动到新值
//   PK.motion.close(弹窗)               关闭弹窗：从哪个按钮 / 卡片长出来的，就缩回哪里去
//   弹窗打开时自动从刚点的按钮 / 卡片里长出来（挂在 showModal 上，调用处不用改）。
PK.motion = (() => {
  const SPRING = "cubic-bezier(.34, 1.26, .64, 1)";    // 带一点回弹
  const OUT = "cubic-bezier(.16, 1, .3, 1)";            // 快起慢停
  const IN = "cubic-bezier(.5, 0, .75, 0)";             // 退场：慢起快走
  const media = matchMedia("(prefers-reduced-motion: reduce)");
  const reduced = () => media.matches;
  const noop = () => {};
  // 在屏幕里或者离屏幕很近才做动画，屏幕外的直接到位，省得白算
  const near = r => r.width > 0 && r.bottom > -120 && r.top < innerHeight + 120;
  const finished = (animation, fn) => animation.finished.then(fn, fn);

  // 元素有没有被滚动容器挡住（比如横向滚动的标签排、左边的模型列表）
  function visibleIn(el, stop) {
    const r = el.getBoundingClientRect();
    if (!near(r)) return false;
    for (let node = el.parentElement; node && node !== document.body; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (style.overflowX !== "visible" || style.overflowY !== "visible") {
        const box = node.getBoundingClientRect();
        if (r.right <= box.left || r.left >= box.right || r.bottom <= box.top || r.top >= box.bottom) return false;
      }
      if (node === stop) break;
    }
    return true;
  }
  // 绝对定位的影子要放进容器里：容器是普通定位就临时改成 relative（sticky 之类的本来就能当定位参照）
  function anchor(host) {
    if (getComputedStyle(host).position === "static") host.classList.add("motion-rel");
  }
  function offset(rect, host) {
    const box = host.getBoundingClientRect();
    return { x: rect.left - box.left - host.clientLeft + host.scrollLeft, y: rect.top - box.top - host.clientTop + host.scrollTop };
  }
  // 临时去掉过渡，立刻生效（读取 / 恢复颜色时不要被 .15s 的过渡拖住）
  function instantly(el, fn) {
    el.style.transition = "none";
    fn();
    void el.offsetWidth;
    el.style.transition = "";
  }

  /* ===== 列表重排 ===== */
  // height：容器高度要不要跟着动（自己会滚动的容器，比如左边的模型列表，就不要动高度）
  function list(host, selector, { key = el => el.dataset.id, enter = true, height: animateHeight = true } = {}) {
    if (!host || reduced()) return noop;
    const before = new Map();
    host.querySelectorAll(selector).forEach(el => {
      if (el.classList.contains("motion-ghost")) return;
      const k = key(el), rect = el.getBoundingClientRect();
      if (k != null && rect.width) before.set(k, { el, rect });       // 藏起来的（比如另一个页签里的）不算，免得从左上角飞出来
    });
    const height = host.getBoundingClientRect().height;
    return () => {
      host.getAnimations().forEach(a => a.cancel());       // 上一次还没走完的高度动画：先停掉再量新高度
      const box = host.getBoundingClientRect(), seen = new Set();
      let entering = 0;
      host.querySelectorAll(selector).forEach(el => {
        if (el.classList.contains("motion-ghost")) return;
        const k = key(el), old = before.get(k);
        if (old) {
          seen.add(k);
          if (el === old.el) el.getAnimations().forEach(a => { if (!(a instanceof CSSAnimation)) a.cancel(); });
          const r = el.getBoundingClientRect(), dx = old.rect.left - r.left, dy = old.rect.top - r.top;
          if ((Math.abs(dx) > .5 || Math.abs(dy) > .5) && (near(r) || near(old.rect)))
            el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }], { duration: 620, easing: SPRING });
        } else if (enter && near(el.getBoundingClientRect())) {
          el.animate([{ opacity: 0, transform: "translateY(16px) scale(.98)" }, { opacity: 1, transform: "none" }],
            { duration: 520, delay: 80 + Math.min(entering++, 10) * 45, easing: OUT, fill: "backwards" });
        }
      });
      // 走掉的：在原来的位置留一个影子，缩小淡出
      before.forEach((old, k) => {
        if (seen.has(k) || !near(old.rect)) return;
        anchor(host);
        const ghost = old.el.cloneNode(true), at = offset(old.rect, host);
        ghost.classList.remove("entering", "active");
        ghost.classList.add("motion-ghost");
        [ghost, ...ghost.querySelectorAll("[id], [data-id], [data-key]")].forEach(node => {
          node.removeAttribute("id"); node.removeAttribute("data-id"); node.removeAttribute("data-key");
        });
        ghost.setAttribute("aria-hidden", "true");
        ghost.inert = true;
        Object.assign(ghost.style, { position: "absolute", left: `${at.x}px`, top: `${at.y}px`, width: `${old.rect.width}px`,
          height: `${old.rect.height}px`, margin: "0", animation: "none" });
        host.append(ghost);
        finished(ghost.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "scale(.95)" }],
          { duration: 260, easing: IN, fill: "forwards" }), () => ghost.remove());
      });
      // 容器高度从旧的慢慢变到新的，下面的内容跟着平滑移动
      if (animateHeight && Math.abs(box.height - height) > 1 && near(box))
        host.animate([{ height: `${height}px` }, { height: `${box.height}px` }], { duration: 520, easing: OUT });
    };
  }

  /* ===== 选中块滑动 ===== */
  // line：滑的是 ::after 画的下划线（评论区页签），不是整块底色；host：影子放在哪个容器里（默认放在选中项的父元素里）
  function pill(scope, selector, { line = false, host = null } = {}) {
    const old = !reduced() && scope?.querySelector(selector);
    if (!old || !visibleIn(old)) return noop;
    const from = old.getBoundingClientRect();
    return () => {
      const el = scope.isConnected ? scope.querySelector(selector) : null;
      if (!el || !visibleIn(el)) return;
      const to = el.getBoundingClientRect();
      if (Math.abs(to.left - from.left) < 1 && Math.abs(to.top - from.top) < 1 && Math.abs(to.width - from.width) < 1) return;
      const box = host || el.parentElement;
      anchor(box);
      box.classList.add("motion-iso");
      let look;
      instantly(el, () => {
        const s = getComputedStyle(el, line ? "::after" : null);
        look = { background: s.backgroundColor, borderRadius: s.borderRadius, left: parseFloat(s.left) || 0, right: parseFloat(s.right) || 0,
          bottom: parseFloat(s.bottom) || 0, height: parseFloat(s.height) || 3 };
      });
      // 下划线：按 ::after 的 left / right / bottom / height 从按钮的位置算出来
      const shape = r => line ? { left: r.left + look.left, top: r.bottom + look.bottom * -1 - look.height, width: r.width - look.left - look.right, height: look.height } :
        { left: r.left, top: r.top, width: r.width, height: r.height };
      const a = shape(from), b = shape(to), at = offset(b, box), geo = { background: look.background, borderRadius: look.borderRadius };
      box.querySelectorAll(":scope > .motion-pill").forEach(p => p.remove());   // 连着点：上一个影子直接换掉
      const ghost = document.createElement("span");
      ghost.className = `motion-pill${line ? " line" : ""}`;
      Object.assign(ghost.style, { left: `${at.x}px`, top: `${at.y}px`, width: `${b.width}px`, height: `${b.height}px`, ...geo });
      box.append(ghost);
      instantly(el, () => el.classList.add(line ? "motion-line-hide" : "motion-pill-hide"));
      const anim = ghost.animate([
        { transform: `translate(${a.left - b.left}px, ${a.top - b.top}px)`, width: `${a.width}px`, height: `${a.height}px` },
        { transform: "none", width: `${b.width}px`, height: `${b.height}px` },
      ], { duration: 560, easing: SPRING });
      finished(anim, () => {
        instantly(el, () => el.classList.remove("motion-line-hide", "motion-pill-hide"));
        ghost.remove();
      });
    };
  }

  /* ===== 分开的标签：从点击处晕开 ===== */
  let pointer = null;
  document.addEventListener("pointerdown", event => { pointer = { x: event.clientX, y: event.clientY }; }, true);
  function ink(scope, selector, attr) {
    const old = !reduced() && scope?.querySelector(selector);
    if (!old) return noop;
    const oldKey = old.getAttribute(attr);
    let colors;
    instantly(old, () => {
      const s = getComputedStyle(old);
      colors = { backgroundColor: s.backgroundColor, color: s.color, borderColor: s.borderTopColor };
    });
    return () => {
      const el = scope.isConnected ? scope.querySelector(selector) : null;
      if (!el || el.getAttribute(attr) === oldKey) return;
      const prev = [...scope.querySelectorAll(`[${attr}]`)].find(node => node.getAttribute(attr) === oldKey);
      if (prev && visibleIn(prev)) prev.animate([colors, {}], { duration: 480, easing: OUT });   // 旧的：从选中色慢慢褪回去
      if (!visibleIn(el)) return;
      const r = el.getBoundingClientRect();
      const p = pointer && pointer.x >= r.left && pointer.x <= r.right && pointer.y >= r.top && pointer.y <= r.bottom ? pointer :
        { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      const x = p.x - r.left, y = p.y - r.top, radius = Math.hypot(Math.max(x, r.width - x), Math.max(y, r.height - y)) + 2;
      let fill;
      instantly(el, () => { fill = getComputedStyle(el).backgroundColor; el.classList.add("motion-ink-host", "motion-pill-hide"); });
      const dot = document.createElement("span");
      dot.className = "motion-ink";
      dot.style.background = fill;
      el.append(dot);
      el.animate([{ transform: "scale(.93)" }, { transform: "none" }], { duration: 520, easing: SPRING });
      finished(dot.animate([{ clipPath: `circle(0px at ${x}px ${y}px)` }, { clipPath: `circle(${radius}px at ${x}px ${y}px)` }],
        { duration: 460, easing: OUT }), () => {
        instantly(el, () => el.classList.remove("motion-ink-host", "motion-pill-hide"));
        dot.remove();
      });
    };
  }

  /* ===== 页面级切换：View Transitions ===== */
  // dir：1 往前（新内容从右边推进来）、-1 往回、0 原地淡入淡出
  // slide()：返回要推镜头的那一块（更新前后各调用一次）；hero / heroTarget()：同一个东西从旧位置飞到新位置（卡片变成标题）
  // 更新函数会收到一个参数：true 表示正在过渡里（这时滚动要用瞬移，镜头由过渡来推）
  let running = null;
  function view(update, { dir = 0, slide = null, hero = null, heroTarget = null } = {}) {
    if (reduced() || !document.startViewTransition || document.hidden || document.querySelector("dialog[open]")) {
      update(false);
      return Promise.resolve();
    }
    const root = document.documentElement, named = [];
    const name = (el, value) => { if (el && !named.includes(el)) { el.style.viewTransitionName = value; named.push(el); } };
    const clear = () => named.splice(0).forEach(el => { el.style.viewTransitionName = ""; });
    clear();
    root.dataset.vt = dir > 0 ? "forward" : dir < 0 ? "back" : "fade";
    name(slide?.(), "vt-slide");
    name(hero, "vt-hero");
    const transition = document.startViewTransition(() => {
      clear();
      update(true);
      name(slide?.(), "vt-slide");
      name(heroTarget?.(), "vt-hero");
    });
    running = transition;
    const done = () => {
      if (running !== transition) return;
      running = null;
      clear();
      delete root.dataset.vt;
    };
    transition.finished.then(done, done);
    return transition.finished.catch(noop);
  }

  /* ===== 数字滚动 ===== */
  // value 不是数字（比如还没有成绩）就直接显示 empty；第一次显示时从 0 数上来
  function count(el, value, format, empty = "—") {
    if (!el) return;
    cancelAnimationFrame(el.motionFrame);
    const to = Number(value);
    if (value === null || value === undefined || !Number.isFinite(to)) {
      el.textContent = empty;
      el.motionValue = undefined;
      return;
    }
    const from = el.motionValue ?? 0;
    el.motionValue = to;
    if (reduced() || from === to || !near(el.getBoundingClientRect())) { el.textContent = format(to); return; }
    const start = performance.now(), duration = 900;
    const step = now => {
      const t = Math.min(1, (now - start) / duration), current = t >= 1 ? to : from + (to - from) * (1 - Math.pow(1 - t, 4));
      el.motionValue = current;
      el.textContent = format(current);
      if (t < 1) el.motionFrame = requestAnimationFrame(step); else el.motionValue = to;
    };
    el.textContent = format(from);
    el.motionFrame = requestAnimationFrame(step);
  }

  /* ===== 弹窗：从按钮 / 卡片里长出来，关的时候缩回去 ===== */
  let trigger = null;      // 最近一次点到的按钮 / 卡片
  document.addEventListener("click", event => {
    const el = event.target.closest?.("button, a, label, [role='button'], .rank-row");
    trigger = el ? { el, time: performance.now() } : null;
  }, true);
  const dialogs = new WeakMap();
  const boundDialogs = new WeakSet();
  const onScreen = r => r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
  const sourceTransform = (from, to) => `translate(${from.left + from.width / 2 - to.left - to.width / 2}px, ${from.top + from.height / 2 - to.top - to.height / 2}px) scale(${from.width / to.width}, ${from.height / to.height})`;
  const transparentShadow = "0 0 0 rgb(0 0 0 / 0)";
  function sourceRadius(source, from, rect) {
    const style = getComputedStyle(source), sx = from.width / rect.width, sy = from.height / rect.height;
    const horizontal = [], vertical = [];
    for (const corner of ["TopLeft", "TopRight", "BottomRight", "BottomLeft"]) {
      const values = style[`border${corner}Radius`].split(/\s+/);
      const pixels = (value, size) => value.endsWith("%") ? parseFloat(value) * size / 100 : parseFloat(value) || 0;
      horizontal.push(`${pixels(values[0], from.width) / sx}px`);
      vertical.push(`${pixels(values[1] || values[0], from.height) / sy}px`);
    }
    return `${horizontal.join(" ")} / ${vertical.join(" ")}`;
  }
  const native = HTMLDialogElement.prototype.showModal;
  const nativeClose = HTMLDialogElement.prototype.close;
  function discardContent(state) {
    if (!state?.content) return;
    state.content.effects.forEach(effect => effect.cancel());
    state.content.layer.remove();
    state.content.shared.forEach(item => { item.visual.remove(); item.targetVisual.remove(); });
    state.content = null;
  }
  function snapshot(element) {
    const copy = element.cloneNode(true);
    copy.removeAttribute("id");
    copy.querySelectorAll("[id]").forEach(node => node.removeAttribute("id"));
    copy.classList.remove("entering", "motion-ghost");
    copy.style.animation = "none";
    copy.style.transition = "none";
    copy.style.boxShadow = "none";
    copy.style.outline = "none";
    copy.setAttribute("aria-hidden", "true");
    copy.inert = true;
    return copy;
  }
  function createContent(dialog, source, from, rect) {
    const children = [...dialog.children];
    const layer = document.createElement("div");
    layer.className = "dialog-morph-source";
    Object.assign(layer.style, { top: `${dialog.scrollTop}px`, left: `${dialog.scrollLeft}px`,
      width: `${rect.width}px`, height: `${rect.height}px` });
    layer.setAttribute("aria-hidden", "true");
    layer.inert = true;
    const copy = snapshot(source), sx = rect.width / from.width, sy = rect.height / from.height;
    Object.assign(copy.style, { position: "absolute", left: "0", top: "0", margin: "0", maxWidth: "none",
      width: `${from.width}px`, height: `${from.height}px`, transformOrigin: "0 0", transform: `scale(${sx}, ${sy})` });
    layer.append(copy);
    const shared = [];
    const pairs = [
      [".model-name strong", "#detail-content h3"],
      [".final-score", "#detail-content .detail-scores > div:last-child strong"],
    ];
    if (!source.querySelector(".model-name strong")) pairs.push(["span", ".dialog-head h2"]);
    const lineBox = (element, box) => {
      const height = parseFloat(getComputedStyle(element).lineHeight) || box.height;
      return { left: box.left, top: box.top + (box.height - height) / 2, width: box.width, height };
    };
    const textVisual = (sample, box, text) => {
      const visual = document.createElement("span"), style = getComputedStyle(sample);
      visual.textContent = text;
      visual.setAttribute("aria-hidden", "true");
      visual.inert = true;
      visual.className = "dialog-morph-shared";
      for (const name of ["font-family", "font-size", "font-weight", "font-style", "line-height", "letter-spacing", "color", "text-align"])
        visual.style.setProperty(name, style.getPropertyValue(name));
      Object.assign(visual.style, { left: "0", top: "0", margin: "0", padding: "0", minWidth: "0", minHeight: "0",
        width: `${box.width}px`, height: `${box.height}px`, whiteSpace: "nowrap", maxWidth: "none", transformOrigin: "0 0" });
      return visual;
    };
    for (const [selector, destination] of pairs) {
      const start = source.querySelector(selector), target = dialog.querySelector(destination), twin = copy.querySelector(selector);
      if (!start || !target || !twin) continue;
      const textBounds = element => {
        const node = [...element.childNodes].find(item => item.nodeType === Node.TEXT_NODE && item.textContent.trim());
        const range = document.createRange();
        range.selectNodeContents(node || element);
        return { rect: range.getBoundingClientRect(), text: (node || element).textContent.trim() };
      };
      const first = textBounds(start), last = textBounds(target);
      const a = lineBox(start, first.rect), b = lineBox(target, last.rect);
      if (!a.width || !a.height || !b.width || !b.height) continue;
      const visual = textVisual(start, a, first.text), targetVisual = textVisual(target, b, last.text);
      const fromTransform = `translate(${(a.left - from.left) * sx + dialog.scrollLeft}px, ${(a.top - from.top) * sy + dialog.scrollTop}px) scale(${sx}, ${sy})`;
      const toTransform = `translate(${b.left - rect.left + dialog.scrollLeft}px, ${b.top - rect.top + dialog.scrollTop}px) scale(${b.width / a.width}, ${b.height / a.height})`;
      const targetFromTransform = `translate(${(a.left - from.left) * sx + dialog.scrollLeft}px, ${(a.top - from.top) * sy + dialog.scrollTop}px) scale(${sx * a.width / b.width}, ${sy * a.height / b.height})`;
      const targetToTransform = `translate(${b.left - rect.left + dialog.scrollLeft}px, ${b.top - rect.top + dialog.scrollTop}px) scale(1)`;
      const twinText = [...twin.childNodes].find(item => item.nodeType === Node.TEXT_NODE && item.textContent.trim());
      if (twinText) {
        const hidden = document.createElement("span");
        hidden.textContent = twinText.textContent;
        hidden.style.visibility = "hidden";
        twinText.replaceWith(hidden);
      } else twin.style.visibility = "hidden";
      shared.push({ visual, targetVisual, target, fromTransform, toTransform, targetFromTransform, targetToTransform,
        fromColor: getComputedStyle(start).color, toColor: getComputedStyle(target).color });
    }
    dialog.append(layer, ...shared.flatMap(item => [item.visual, item.targetVisual]));
    return { children, layer, shared, effects: [] };
  }
  function animateContent(state, closing, options) {
    const content = state.content;
    if (!content) return;
    const previous = content.effects;
    const opacity = element => getComputedStyle(element).opacity;
    const initial = new Map();
    if (closing && previous.length) {
      for (const element of [...content.children, content.layer, ...content.shared.flatMap(item => [item.visual, item.targetVisual, item.target])])
        initial.set(element, { opacity: opacity(element), transform: getComputedStyle(element).transform, color: getComputedStyle(element).color });
    }
    previous.forEach(effect => effect.cancel());
    content.effects = [];
    const animate = (element, frames) => content.effects.push(element.animate(frames, options));
    const fade = (element, start, end, wait, finish) => animate(element, [
      { opacity: start, offset: 0 }, { opacity: start, offset: wait },
      { opacity: end, offset: finish }, { opacity: end, offset: 1 },
    ]);
    fade(content.layer, initial.get(content.layer)?.opacity ?? (closing ? 0 : 1), closing ? 1 : 0, .15, .65);
    for (const child of content.children)
      fade(child, initial.get(child)?.opacity ?? (closing ? 1 : 0), closing ? 0 : 1, .15, .65);
    for (const item of content.shared) {
      animate(item.visual, [
        { transform: initial.get(item.visual)?.transform ?? (closing ? item.toTransform : item.fromTransform),
          color: initial.get(item.visual)?.color ?? (closing ? item.toColor : item.fromColor) },
        { transform: closing ? item.fromTransform : item.toTransform, color: closing ? item.fromColor : item.toColor },
      ]);
      animate(item.targetVisual, [
        { transform: initial.get(item.targetVisual)?.transform ?? (closing ? item.targetToTransform : item.targetFromTransform),
          color: initial.get(item.targetVisual)?.color ?? (closing ? item.toColor : item.fromColor) },
        { transform: closing ? item.targetFromTransform : item.targetToTransform, color: closing ? item.fromColor : item.toColor },
      ]);
      fade(item.visual, initial.get(item.visual)?.opacity ?? (closing ? 0 : 1), closing ? 1 : 0, .15, .65);
      fade(item.targetVisual, initial.get(item.targetVisual)?.opacity ?? (closing ? 1 : 0), closing ? 0 : 1, .15, .65);
      if (closing) fade(item.target, initial.get(item.target)?.opacity ?? 0, 0, .15, .65);
      else {
        animate(item.targetVisual, [{ opacity: 0, offset: 0 }, { opacity: 0, offset: .15 },
          { opacity: 1, offset: .65 }, { opacity: 1, offset: .85 }, { opacity: 0, offset: 1 }]);
        animate(item.target, [{ opacity: 0, offset: 0 }, { opacity: 0, offset: .85 }, { opacity: 1, offset: 1 }]);
      }
    }
  }
  function clearDialog(dialog) {
    const state = dialogs.get(dialog);
    dialogs.delete(dialog);
    state?.animation?.cancel();
    discardContent(state);
    dialog.classList.remove("morph", "shrinking");
    dialog.motionFrom = null;
  }
  function bindDialog(dialog) {
    if (boundDialogs.has(dialog)) return;
    boundDialogs.add(dialog);
    dialog.addEventListener("close", () => { if (!dialog.open) clearDialog(dialog); });
    dialog.addEventListener("cancel", event => {
      if (event.defaultPrevented) return;
      event.preventDefault();
      close(dialog);
    });
  }
  HTMLDialogElement.prototype.showModal = function showModal() {
    const recent = trigger && performance.now() - trigger.time < 1500 ? trigger.el : null;
    trigger = null;
    bindDialog(this);
    if (this.open) return native.call(this);
    clearDialog(this);
    if (reduced()) return native.call(this);
    const source = recent && recent.isConnected && !this.contains(recent) ? recent : null;
    const from = source?.getBoundingClientRect();
    this.classList.add("morph");
    native.call(this);
    const rect = this.getBoundingClientRect(), style = getComputedStyle(this);
    const state = { source: onScreen(from) ? source : null, rect, closing: false, animation: null, content: null };
    if (state.source) state.content = createContent(this, source, from, rect);
    dialogs.set(this, state);
    this.motionFrom = state.source;
    const options = { duration: state.source ? 560 : 340, easing: OUT, fill: "both" };
    animateContent(state, false, options);
    state.animation = this.animate([
      { transform: state.source ? sourceTransform(from, rect) : "translateY(16px) scale(.96)", opacity: state.source ? 1 : 0,
        borderRadius: state.source ? sourceRadius(source, from, rect) : style.borderRadius,
        boxShadow: state.source ? transparentShadow : style.boxShadow },
      { transform: "none", opacity: 1, borderRadius: style.borderRadius, boxShadow: style.boxShadow },
    ], options);
    finished(state.animation, () => {
      if (dialogs.get(this) !== state || state.closing) return;
      state.animation.cancel();
      state.animation = null;
      discardContent(state);
      this.classList.remove("morph");
    });
  };
  function close(dialog) {
    if (!dialog?.open) return;
    const previous = dialogs.get(dialog);
    if (previous?.closing) return;
    if (reduced()) {
      nativeClose.call(dialog);
      clearDialog(dialog);
      return;
    }
    const style = getComputedStyle(dialog);
    const initial = { transform: style.transform, opacity: style.opacity,
      borderRadius: style.borderRadius, boxShadow: style.boxShadow };
    const rect = previous?.animation ? previous.rect : dialog.getBoundingClientRect();
    const source = previous?.source;
    const target = source?.isConnected ? source.getBoundingClientRect() : null;
    const returning = onScreen(target);
    const state = { source, rect, closing: true, animation: null, content: previous?.content ?? null };
    if (returning && !state.content) state.content = createContent(dialog, source, target, rect);
    const options = { duration: returning ? 420 : 200, delay: returning ? 60 : 0,
      easing: returning ? "cubic-bezier(.45, 0, .15, 1)" : IN, fill: "both" };
    animateContent(state, true, options);
    dialogs.set(dialog, state);
    previous?.animation?.cancel();
    dialog.classList.add("morph", "shrinking");
    state.animation = dialog.animate([
      initial,
      { transform: returning ? sourceTransform(target, rect) : "translateY(12px) scale(.96)", opacity: returning ? 1 : 0,
        borderRadius: returning ? sourceRadius(source, target, rect) : style.borderRadius, boxShadow: transparentShadow },
    ], options);
    finished(state.animation, () => {
      if (dialogs.get(dialog) !== state || !dialog.open) return;
      nativeClose.call(dialog);
      clearDialog(dialog);
    });
  }

  return { reduced, list, pill, ink, view, count, close, SPRING, OUT, IN };
})();
