"use strict";
// 动效：页面里的切换都做成连贯的动画（一镜到底），不再瞬间硬切。
// 系统开了「减少动态效果」，或者浏览器不支持对应的能力时，全部退回原来的直接切换，功能不受影响。
//   PK.motion.list(容器, 选择器, 选项)   重新渲染列表之前调用，返回 play()：留下的滑到新位置、走掉的原地淡出、新来的浮上来，容器高度跟着变
//   PK.motion.pill(范围, 选择器, 选项)   重新渲染 / 切换选中项之前调用，返回 play()：选中的底色（或下划线）从旧位置滑到新位置
//   PK.motion.ink(范围, 选择器, 属性名)  厂商、季度这种分开的标签：新选中的从点击处晕开，旧的慢慢褪色
//   PK.motion.view(更新函数, 选项)       页面级切换（页签、评论区换视图），用浏览器的 View Transitions 推镜头
//   PK.motion.count(元素, 数值, 格式化)  数字滚动到新值
//   PK.motion.close(弹窗)               关闭弹窗：从哪个按钮 / 卡片长出来的，就缩回哪里去
//   PK.motion.open(弹窗)                从按钮或卡片位置展开详情，正文保持原有布局。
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

  /* ===== 弹窗：卡片外框伸展，文字保持各自的行高和换行 ===== */
  const dialogs = new WeakMap();
  const visible = rect => rect && rect.width && rect.height && rect.bottom > 0 &&
    rect.top < innerHeight && rect.right > 0 && rect.left < innerWidth;

  function clearFlight(dialog, state) {
    for (const animation of state.effects) animation.cancel();
    state.effects = [];
    state.surface?.remove();
    state.surface = null;
    dialog.classList.remove("morph", "shrinking");
  }

  function flight(dialog, state) {
    const { source, closing } = state;
    const from = source?.isConnected ? source.getBoundingClientRect() : null;
    const anchored = visible(from);
    const rect = dialog.getBoundingClientRect();
    const timing = {
      duration: anchored ? (closing ? 370 : 420) : (closing ? 170 : 240),
      direction: closing ? "reverse" : "normal", fill: "both",
      easing: closing ? "cubic-bezier(.72,0,.7,1)" : "cubic-bezier(.25,0,.25,1)"
    };
    const play = (element, frames) => state.effects.push(element.animate(frames, timing));
    if (!anchored) {
      play(dialog, [{ opacity: 0, transform: "translateY(12px)" }, { opacity: 1, transform: "none" }]);
    } else {
      // 只改变空白底板的边界。原始行、明细和标题不放进会变形的容器。
      const style = getComputedStyle(dialog);
      const surface = document.createElement("div");
      surface.className = "dialog-surface";
      surface.setAttribute("aria-hidden", "true");
      surface.style.background = style.backgroundColor;
      const frame = (r, radius, shadow) => ({
        left: r.left + "px", top: r.top + "px", width: r.width + "px",
        height: r.height + "px", borderRadius: radius, boxShadow: shadow
      });
      const start = frame(from, getComputedStyle(source).borderRadius, "0 0 0 rgb(0 0 0 / 0)");
      const end = frame(rect, style.borderRadius, style.boxShadow);
      const title = dialog.querySelector("#dialog-title");
      const history = source.classList.contains("history-row");
      const name = history && source.querySelector("strong");
      const shared = name && title && name.textContent === title.textContent &&
        name.getClientRects().length === 1 && title.offsetHeight < 1.8 * parseFloat(getComputedStyle(title).fontSize);
      const content = shared ? [dialog.querySelector("#dismiss")] : [dialog.querySelector(".dialog-header")];
      content.push(dialog.querySelector("#dialog-content"), dialog.querySelector("#dialog-actions"));
      state.surface = surface;
      dialog.prepend(surface);
      dialog.classList.add("morph");
      play(surface, [start, end]);
      play(surface, [{ opacity: 0 }, { opacity: 1, offset: .26 }, { opacity: 1 }]);
      // 行内说明、时间、分数在原位置显现，收尾无需切换到另一份文字。
      if (history) {
        for (const item of source.querySelectorAll(shared ? ":scope > span:not(.flex), .flex small" : ":scope > span")) {
          play(item, [{ opacity: 1 }, { opacity: 0, offset: .14 },
            { opacity: 0, offset: .52 }, { opacity: 1 }]);
        }
      }
      if (shared) {
        const a = name.getBoundingClientRect(), b = title.getBoundingClientRect();
        const scale = parseFloat(getComputedStyle(name).fontSize) / parseFloat(getComputedStyle(title).fontSize);
        const dx = a.left - b.left, dy = a.top + a.height / 2 - b.top - b.height / 2;
        const atName = "translate(" + dx + "px," + dy + "px) scale(" + scale + ")";
        play(name, [{ opacity: 1 }, { opacity: 0, offset: .06 },
          { opacity: 0, offset: .62 }, { opacity: 1 }]);
        play(title, [{ opacity: 0, transform: atName }, { opacity: 1, transform: atName, offset: .06 },
          { opacity: 1, transform: "none" }]);
      }
      // 正文按原尺寸排版，在伸缩中的卡片边界内渐显，底部操作不会跑到卡片外。
      for (const child of content) {
        const box = child.getBoundingClientRect();
        const clip = bounds => "inset(" + [bounds.top - box.top, box.right - bounds.right,
          box.bottom - bounds.bottom, bounds.left - box.left].map(n => (n + 6) + "px").join(" ") + " round 16px)";
        play(child, [{ clipPath: clip(from) }, { clipPath: clip(rect) }]);
        play(child, [{ opacity: 0 }, { opacity: 0, offset: .56 }, { opacity: 1 }]);
      }
    }
    state.effects[0].onfinish = () => {
      if (dialogs.get(dialog) !== state) return;
      clearFlight(dialog, state);
      if (state.closing) dialog.close();
    };
  }

  function open(dialog) {
    const previous = dialogs.get(dialog);
    if (previous) clearFlight(dialog, previous);
    const source = document.activeElement?.closest("button, [role='button']");
    const state = { source, closing: false, effects: [] };
    dialogs.set(dialog, state);
    dialog.oncancel = event => { event.preventDefault(); close(dialog); };
    dialog.showModal();
    if (!reduced()) flight(dialog, state);
  }

  function close(dialog) {
    if (!dialog?.open) return;
    const state = dialogs.get(dialog);
    if (state?.closing) return;
    if (reduced() || !state) {
      if (state) clearFlight(dialog, state);
      dialog.close();
      return;
    }
    state.closing = true;
    dialog.classList.add("shrinking");
    // 用户在展开途中按返回，沿当前帧直接倒放，避免从完整尺寸重新起步。
    if (state.effects.length) state.effects.forEach(animation => animation.reverse());
    else flight(dialog, state);
  }

  return { reduced, list, pill, ink, view, count, open, close, SPRING, OUT, IN };
})();
