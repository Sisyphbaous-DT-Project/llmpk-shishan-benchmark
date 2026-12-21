"use strict";

const PK = {};
const $ = id => document.getElementById(id);
const send = (type, data = {}) => window.chrome.webview.postMessage({type, ...data});
const icons = () => lucide.createIcons({attrs: {"stroke-width": 1.8}});
const text = (id, value) => { $(id).textContent = value; };
function make(tag, className, content) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (content !== undefined) el.textContent = content;
  return el;
}

const fields = {provider: "厂商", model: "模型名称", effort: "推理档位", harness: "Harness 工具"};
const normalize = s => s.trim().replace(/\s+/g, " ").toLowerCase();
const manual = "其他（手动输入）";
let directory = {providers: [], models: [], efforts: [], harnesses: []};
let opened = null;
let highlighted = -1;
const effortHelp = {None: "不思考", Minimal: "最少推理", Persistent: "持续推理模式"};
const resultLabels = {"":"全部结果", passed:"通过", failed:"未通过", running:"检查中", pending:"待检查", error:"异常或停止"};

function setResultFilter(value) {
  $("result-filter").value = value;
  text("result-label", resultLabels[value]);
}

function closeMenu() {
  if (!opened) return;
  $(opened).setAttribute("aria-expanded", "false");
  $(opened).removeAttribute("aria-activedescendant");
  $(opened + "-menu").hidden = true;
  $(opened).closest(".field").classList.remove("open");
  highlighted = -1;
  opened = null;
}

function optionsFor(field) {
  if (field === "result-filter") return Object.keys(resultLabels);
  if (field === "model") {
    const provider = normalize($("provider").value);
    return directory.models.filter(item => !provider || normalize(item.provider) === provider).map(m => m.name);
  }
  return field === "harness" ? directory.harnesses : directory[field + "s"];
}

function clearError(field) {
  $(field).setAttribute("aria-invalid", "false");
  ($(field).closest(".field") || $(field)).classList.remove("invalid");
}

function choose(field, value) {
  const input = $(field);
  closeMenu();
  if (field === "result-filter") {
    setResultFilter(value);
    input.focus({preventScroll:true});
    input.dispatchEvent(new Event("change"));
    return;
  }
  if (field === "provider" && normalize(input.value) !== normalize(value)) $("model").value = "";
  input.value = value === manual ? "" : value;
  if (value === manual) input.placeholder = "请输入" + fields[field];
  if (input.value) clearError(field);
  if (field === "model" && !$("provider").value.trim()) {
    const item = directory.models.find(m => normalize(m.name) === normalize(value));
    if (item && item.provider !== "其他") {
      $("provider").value = item.provider;
      clearError("provider");
    }
  }
  input.focus();
}

function highlight(next) {
  const menu = $(opened + "-menu");
  if (!menu.children.length) return;
  highlighted = (next + menu.children.length) % menu.children.length;
  for (let i = 0; i < menu.children.length; i++) menu.children[i].classList.toggle("focus", i === highlighted);
  const item = menu.children[highlighted];
  $(opened).setAttribute("aria-activedescendant", item.id);
  if (item.offsetTop < menu.scrollTop) menu.scrollTop = item.offsetTop;
  else if (item.offsetTop + item.offsetHeight > menu.scrollTop + menu.clientHeight)
    menu.scrollTop = item.offsetTop + item.offsetHeight - menu.clientHeight;
}

function placeMenu() {
  if (!opened) return;
  const menu = $(opened + "-menu");
  const rect = $(opened).closest(".field").getBoundingClientRect();
  const above = rect.top - document.querySelector("header").getBoundingClientRect().bottom - 14;
  const below = innerHeight - rect.bottom - 14;
  const up = below < Math.min(menu.scrollHeight, 360, innerHeight * .4) && above > below;
  menu.classList.toggle("up", up);
  menu.style.setProperty("--available", Math.max(60, up ? above : below) + "px");
}

function showMenu(field, search = "") {
  closeMenu();
  opened = field;
  const menu = $(field + "-menu"), input = $(field);
  const labels = optionsFor(field).filter(s => normalize(s).includes(normalize(search)));
  if (field !== "effort" && field !== "result-filter") labels.push(manual);
  menu.replaceChildren();
  labels.forEach((label, index) => {
    const option = make("div", "option" + (label === manual ? " custom" : ""),
      field === "result-filter" ? resultLabels[label] : label);
    option.setAttribute("role","option");
    option.setAttribute("aria-selected", String(label === input.value));
    option.id = field + "-item-" + index;
    if (field === "effort" && effortHelp[label]) option.append(make("small", "muted", " · " + effortHelp[label]));
    option.addEventListener("mousedown", e => e.preventDefault());
    option.addEventListener("click", () => choose(field, label));
    menu.append(option);
  });
  menu.hidden = false;
  menu.scrollTop = 0;
  input.setAttribute("aria-expanded", "true");
  input.closest(".field").classList.add("open");
  placeMenu();
  const selected = labels.indexOf(input.value);
  if (selected >= 0) highlight(selected);
}

function bindMenu(field, arrow) {
  const input = $(field);
  input.onclick = () => opened === field ? closeMenu() : showMenu(field);
  if (arrow) {
    arrow.onmousedown = e => e.preventDefault();
    arrow.onclick = () => {
      input.focus();
      input.onclick();
    };
  }
  input.onkeydown = event => {
    if (event.isComposing) return;
    if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      if (opened !== field) showMenu(field);
      const step = event.key === "ArrowDown" ? 1 : -1;
      highlight(highlighted < 0 && step < 0 ? -1 : highlighted + step);
    } else if (opened === field && (event.key === "Enter" || (event.key === " " && !arrow))) {
      event.preventDefault();
      const item = $(field + "-menu").children[highlighted];
      if (item) item.click();
      else closeMenu();
    } else if (event.key === "Escape" || event.key === "Tab") closeMenu();
    else if (event.key === " " && input.readOnly) {
      event.preventDefault();
      showMenu(field);
    }
  };
}

function buildFields() {
  for (const [field, title] of Object.entries(fields)) {
    const holder = make("div","field");
    holder.innerHTML = '<label for="' + field + '">' + title + ' <small>*</small></label>' +
      '<div class="control"><input id="' + field + '" autocomplete="off" aria-expanded="false" role="combobox" aria-required="true" ' +
      'aria-controls="' + field + '-menu" spellcheck="false"><button type="button" class="icon-button" tabindex="-1" aria-label="选择' +
      title + '"><i data-lucide="chevron-down"></i></button></div><div hidden class="menu" role="listbox" id="' + field + '-menu"></div>';
    $("fields").append(holder);
    const input = $(field), arrow = holder.querySelector("button");
    input.readOnly = field === "effort";
    input.maxLength = input.readOnly ? 20 : 100;
    input.placeholder = input.readOnly ? "选择推理档位" : "选择或输入" + title;
    input.addEventListener("input", () => {
      if (input.value.trim()) clearError(field);
      if (field === "provider" && directory.models.some(m =>
          normalize(m.name) === normalize($("model").value) && normalize(m.provider) !== normalize(input.value))) {
        $("model").value = "";
      }
      showMenu(field, input.value);
    });
    bindMenu(field, arrow);
  }
  bindMenu("result-filter");
  window.addEventListener("resize", placeMenu);
  window.addEventListener("scroll", placeMenu, {passive:true});
  document.addEventListener("pointerdown", ev => { if (!ev.target.closest(".field")) closeMenu(); });
  $("note-switch").onchange = () => {
    const show = $("note-switch").checked;
    $("note-box").inert = !show;
    $("note-box").classList.toggle("expanded",show);
    if (show) $("notes").focus({preventScroll:true});
    else {
      $("notes").value = "";
      $("notes").oninput();
    }
  };
  $("notes").oninput = () => text("note-count", $("notes").value.length + " / 2000");
}

function applyOptions(data, source) {
  if (data) directory = data;
  const count = directory.models.length;
  text("catalog-status", source === "server" ? "LLMPK · " + count + " 个模型" :
    count ? "本地目录 · " + count + " 个模型" : source === "loading" ? "正在同步模型目录" : "离线 · 支持手动输入");
  if (opened && opened !== "result-filter") showMenu(opened);
}

function readFields() {
  const info = {gray: $("gray").checked};
  for (const field of Object.keys(fields)) info[field] = $(field).value.trim();
  if ($("note-switch").checked) info.notes = $("notes").value.trim();
  return info;
}

function validateFields(info) {
  const errors = {};
  for (const [key, name] of Object.entries(fields)) {
    if (!info[key] || info[key] === manual) errors[key] = "请填写" + name;
  }
  if (!$("folder").value.trim()) errors.folder = "请选择交卷目录";
  return errors;
}

function showErrors(errors) {
  closeMenu();
  const names = Object.keys(errors);
  for (const field of names) {
    if (!$(field)) continue;
    $(field).setAttribute("aria-invalid","true");
    ($(field).closest(".field") || $(field)).classList.add("invalid");
  }
  modal("请补全测试信息", Object.values(errors).join("\n"), "返回填写", null, () => $(names[0])?.focus());
}
