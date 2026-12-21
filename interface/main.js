"use strict";

let defaults, workers, enabled = false, uploadEnabled = true, promptFolder = "";
let toastTimer, deferredUpdate = null, closeAfter = false, busyStart = false;
const logGroups = {
  cache:"缓存清理", dashboard:"控制台", dashboard_issue:"报错助手", dashboard_wake:"群聊唤醒",
  delivery:"消息投递", delivery_forward:"图文转发", delivery_limit:"长回复", delivery_tools:"工具调用",
  dynamic:"动态提示", gemini:"Gemini 请求", identity:"成员身份", interop:"模块联动",
  lifecycle:"重载与卸载", memory:"会话记忆", memory_group:"群聊历史", memory_media:"图片与转述",
  provider:"供应商会话", settings_extra:"设置保存", stop:"停止任务", web:"控制台交互"
};

function toast(message) {
  clearTimeout(toastTimer);
  text("snackbar",message);
  $("snackbar").hidden = false;
  toastTimer = setTimeout(() => { $("snackbar").hidden = true; },3800);
}

function modal(title, body, confirm = "知道了", action = null, onClose = null) {
  const dialog = $("dialog");
  if (dialog.open) dialog.close();
  text("dialog-title",title);
  $("dialog-content").replaceChildren(body);
  $("dialog-actions").replaceChildren();
  if (action) {
    const cancel = make("button","text-button","取消");
    cancel.onclick = () => PK.motion.close(dialog);
    $("dialog-actions").append(cancel);
  }
  const ok = make("button","primary-button",confirm);
  ok.onclick = () => { PK.motion.close(dialog); action?.(); };
  $("dialog-actions").append(ok);
  $("dismiss").onclick = () => PK.motion.close(dialog);
  dialog.onclose = () => {
    onClose?.();
    if (deferredUpdate && !dialog.open) {
      const update = deferredUpdate;
      deferredUpdate = null;
      showUpdate(update);
    }
  };
  $("dialog-content").scrollTop = 0;
  PK.motion.open(dialog);
  ok.focus({preventScroll:true});
}

function showUpdate(data) {
  text("version-state","发现新版本 V" + data.latest_version);
  if ($("dialog").open) { deferredUpdate = data; return; }
  const body = make("div","release-info");
  const versions = make("div","release-versions");
  versions.append(make("span","muted","当前版本 V" + $("app-version").textContent),
                  make("span","arrow","→"), make("span","count-chip","V" + data.latest_version));
  body.append(versions,make("p","",data.message));
  modal("发现新版本 V" + data.latest_version, body, "前往官网下载", () => send("download"));
  const buttons = $("dialog-actions");
  buttons.firstElementChild.textContent = "暂不更新";
  const copy = make("button","secondary-button","复制下载链接");
  copy.onclick = () => {
    send("copy",{kind:"download",text:data.download_page});
    copy.textContent = "已复制链接";
  };
  buttons.insertBefore(copy, buttons.lastElementChild);
}

let currentPage = "grade";
const navigation = document.querySelector("nav");
function placeIndicator() {
  const selected = navigation.querySelector(".active");
  navigation.style.setProperty("--tab-width", selected.offsetWidth + "px");
  navigation.style.setProperty("--tab-left", selected.offsetLeft + "px");
}

function navigate(page) {
  if (page === currentPage) return;
  closeMenu();
  const tabs = [...document.querySelectorAll("[data-page]")].map(btn => btn.dataset.page);
  const dir = Math.sign(tabs.indexOf(page) - tabs.indexOf(currentPage));
  const previous = $(currentPage), next = $(page);
  currentPage = page;
  const animate = !PK.motion.reduced() && !document.hidden;
  // 只过渡内容。导航文字始终留在原图层，选中背景在按钮背后独立滑动。
  const offset = window.scrollY;
  for (const view of document.querySelectorAll(".page")) {
    view.getAnimations().forEach(a => a.cancel());
    view.classList.remove("departing");
    view.hidden = view !== next;
    view.inert = view !== next;
  }
  if (animate) {
    previous.hidden = false;
    previous.classList.add("departing");
    const leave = previous.animate([
      {opacity:1,transform:"translateY(-" + offset + "px)"},
      {opacity:0,transform:"translate(" + (-48 * dir) + "px,-" + offset + "px)"}
    ], {duration:215,easing:PK.motion.IN,fill:"both"});
    leave.onfinish = () => {
      if (previous.classList.contains("departing")) {
        previous.hidden = true;
        previous.classList.remove("departing");
      }
      leave.cancel();
    };
    next.animate([{opacity:0,transform:"translateX(" + (76 * dir) + "px)"}, {opacity:1,transform:"none"}],
      {duration:510,delay:105,easing:PK.motion.OUT,fill:"backwards"});
  }
  for (const btn of document.querySelectorAll("[data-page]")) {
    btn.classList.toggle("active",btn.dataset.page === page);
    if (btn.classList.contains("active")) btn.setAttribute("aria-current","page");
    else btn.removeAttribute("aria-current");
  }
  placeIndicator();
  if (page === "history") send("history");
  if (page === "logs" && $("autoscroll").checked) $("log-output").scrollTop = $("log-output").scrollHeight;
  window.scrollTo(0,0);
}

function setBusy(flag) {
  active = flag;
  busyStart = false;
  $("start").hidden = flag;
  $("stop").hidden = !flag;
  $("stop").disabled = false;
  for (const control of $("form").querySelectorAll("input,textarea,button")) {
    if (control.id !== "stop") control.disabled = flag;
  }
  $("start").disabled = !enabled || flag;
  $("import").disabled = flag;
}

function syncPrompt() {
  const folder = $("folder").value.trim();
  send("prompt",{folder});
  clearError("folder");
}

function allocation() {
  const q = Number($("questions").value), r = Number($("regressions").value);
  $("allocation-q").style.flexGrow = String(Math.max(0,q));
  $("allocation-r").style.flexGrow = String(Math.max(0,r));
  text("total-workers","合计最多 " + (q + r) + " 路");
}

function showSettings(values, manual) {
  workers = values;
  $("questions").value = values.questions;
  $("regressions").value = values.regressions;
  text("mode",manual ? "手动设置" : "自动推荐");
  text("recommended","推荐 " + defaults.questions + " + " + defaults.regressions);
  allocation();
}

function wireSettings() {
  for (const [field,label,max] of [["questions","阅卷并发",50],["regressions","回归并发",20]]) {
    const row = make("div","setting-row");
    row.innerHTML = '<div><label for="'+field+'">'+label+'</label><small>1 到 '+max+' 路</small></div><span class="flex"></span>' +
      '<div class="stepper"><button class="icon-button" aria-label="减少'+label+'"><i data-lucide="minus"></i></button>' +
      '<input id="'+field+'" type="number" required step="1" min="1" max="'+max+'">' +
      '<button class="icon-button" aria-label="增加'+label+'"><i data-lucide="plus"></i></button></div>';
    $("steppers").append(row);
    const input = $(field);
    input.oninput = () => { allocation(); text("mode","尚未保存"); };
    row.querySelectorAll("button").forEach((button,index) => {
      button.onclick = () => { if (index) input.stepUp(); else input.stepDown(); input.oninput(); };
    });
  }
  $("reset").onclick = () => send("settings",{manual:false});
  $("save").onclick = () => {
    for (const key of ["questions","regressions"]) {
      if (!$(key).checkValidity()) {
        modal("请检查并发设置", "请输入 1 到 " + $(key).max + " 之间的整数。", "返回填写", null, () => $(key).focus());
        return;
      }
    }
    send("settings",{manual:true,workers:{questions:Number($("questions").value),regressions:Number($("regressions").value)}});
  };
  $("check-update").onclick = () => {
    $("check-update").disabled = true;
    text("version-state","正在检查更新…");
    send("check_update");
  };
}

function started(event) {
  setBusy(true);
  report = null;
  reportName = event.name + ".json";
  archived = false;
  rCount = 0;
  rTotal = 20;
  runTitle = description(event.metadata);
  cases = currentCatalog.map(c => ({...c,status:"pending"}));
  chosenLevel = $("search").value = "";
  setResultFilter("");
  $("log-output").replaceChildren();
  showLog({name:"开始阅卷",message:runTitle});
  setStatus("正在阅卷",runTitle,"running");
  text("transfer","");
  text("jobs",event.workers.questions + " 路");
  text("guards",event.workers.regressions + " 路");
  began = Date.now();
  $("time").hidden = false;
  const tick = () => text("time", (Math.floor((Date.now()-began)/1000))+" 秒");
  tick();
  timer = setInterval(tick,1000);
  stats();
}

function uploadStatus(event) {
  const state = {uploaded:"已上传", duplicate:"已收录", retry:"稍后自动重试", skipped:"未上传", rejected:"未收录"}[event.status] || "上传异常";
  text("upload-info",state + " · " + event.note);
  if (event.name === reportName && !archived) {
    text("transfer","LLMPK " + state);
    showLog({name:"成绩上传",message:state,detail:event.note});
  }
}

function receive(event) {
  switch (event.type) {
    case "init":
      defaults = event.defaults;
      enabled = !event.ready_error;
      uploadEnabled = event.upload_enabled;
      $("not-ready").hidden = enabled;
      text("not-ready",event.ready_error);
      for (const el of document.querySelectorAll("[data-revision]")) el.textContent = event.revision;
      text("app-version",event.app_version);
      $("start").disabled = !enabled;
      $("folder").value = promptFolder = event.folder;
      text("prompt-text",event.prompt);
      currentCatalog = event.catalog;
      cases = currentCatalog.map(c => ({...c,status:"pending"}));
      applyOptions(event.options,"loading");
      for (const key of Object.keys(fields)) $(key).value = event.values[key] || "";
      $("gray").checked = Boolean(event.values.gray);
      text("cpu",event.cpu + " 核");
      text("ram",event.memory != null ? (event.memory / 1024).toFixed(1)+" GB":"无法读取");
      text("upload-mode",uploadEnabled ? "自动上传" : "已关闭");
      text("upload-info",uploadEnabled ? "完整成绩将自动提交到 LLMPK，断网后会自动补传。" : "报告只保存到本机。");
      showSettings(event.workers,event.manual);
      setStatus(enabled ? "准备就绪":"待验证","阅卷 " + workers.questions + " 路 · 回归 " + workers.regressions + " 路");
      text("transfer",uploadEnabled?"完整成绩自动上传 LLMPK":"成绩仅保存在本机");
      stats();
      send("ready");
      break;
    case "notice": toast(event.text); break;
    case "error":
      busyStart = false;
      if (!active) $("start").disabled = !enabled;
      modal("操作未完成",event.text);
      break;
    case "invalid": busyStart = false; $("start").disabled = !enabled; showErrors(event.fields); break;
    case "options": applyOptions(event.options,event.options?"server":"offline"); break;
    case "upload": uploadStatus(event); break;
    case "update": $("check-update").disabled = false; showUpdate(event.update); break;
    case "up_to_date":
      $("check-update").disabled = false;
      text("version-state",event.text);
      if (event.manual) toast(event.text);
      break;
    case "settings":
      showSettings(event.workers,event.manual);
      if (!active && !report) text("run-label","阅卷 " + workers.questions + " 路 · 回归 " + workers.regressions + " 路");
      toast(event.manual ? "并发设置已保存" : "已恢复自动推荐");
      break;
    case "folder": $("folder").value = event.folder; syncPrompt(); break;
    case "prompt":
      if (event.folder === $("folder").value.trim()) {
        promptFolder = event.folder;
        text("prompt-text",event.prompt);
      }
      break;
    case "started": started(event); break;
    case "status": showLog({name:event.message}); text("run-label",event.message); break;
    case "regression_start": rTotal = event.total; rCount = 0; stats(); break;
    case "regression_progress": rCount = event.completed; stats(); break;
    case "activity":
      text("jobs",event.questions+" 路");
      text("guards",event.regressions+" 路");
      text("log-status","阅卷 " + event.questions + " 路 · 回归 " + event.regressions + " 路");
      break;
    case "case_start":
      cases.find(c => c.id === event.id).status = "running";
      text("run-label",runTitle);
      updateRows();
      break;
    case "case":
      Object.assign(cases.find(c => c.id === event.case.id),event.case);
      stats();
      break;
    case "observation":
      if (event.name.startsWith("reg_")) event.name = "回归 · " + (logGroups[event.name.slice(4)] || event.name);
      showLog(event); break;
    case "report": drawReport(event); break;
    case "done":
      clearInterval(timer);
      setBusy(false);
      if (!report) setStatus("未生成成绩","请查看运行日志","bad");
      if (!$("history").hidden) send("history");
      if (closeAfter) send("quit");
      break;
    case "history": renderHistory(event.reports); break;
    case "legacy": showLegacy(event.report); break;
    case "migration_started":
      $("migrate").disabled = true;
      $("migration-result").hidden = false;
      text("migration-result","正在读取旧版报告…");
      break;
    case "migration_finished": {
      $("migrate").disabled = false;
      if (event.error) {
        text("migration-result","没有完成迁移");
        modal("无法迁移报告",event.error);
        break;
      }
      const r = event.result;
      const message = "新增 " + r.imported + " 份 · 已有 " + r.duplicates + " 份 · 跳过 " + r.skipped + " 份";
      text("migration-result",message);
      if (!$("history").hidden) send("history");
      const notes = r.incomplete ? "\n其中 " + r.incomplete + " 份未完成，已按原状态保留。" : "";
      const issues = r.problems.length ? "\n\n跳过的文件\n" + r.problems.join("\n") : "";
      modal("旧版报告迁移完成", message + notes + issues, "查看历史报告", () => {
        resetHistoryFilters();
        if (currentPage === "history") send("history");
        else navigate("history");
      });
      break;
    }
    case "close_requested":
      if (active || busyStart) modal("停止阅卷并退出？","已完成的结果将保存在本机，本次不会生成正式成绩。","停止并退出",
        () => { closeAfter = true; send("cancel"); });
      else send("quit");
      break;
  }
}

buildFields();
wireResults();
wireSettings();
icons();
document.querySelectorAll("[data-page]").forEach(button => {
  button.onclick = () => navigate(button.dataset.page);
});
placeIndicator();
new ResizeObserver(placeIndicator).observe(navigation);
requestAnimationFrame(() => navigation.classList.add("moving"));
$("browse").onclick = () => send("pick_folder",{folder:$("folder").value.trim()});
$("refresh").onclick = () => {
  text("catalog-status","正在同步模型目录");
  send("refresh");
};
$("folder").oninput = syncPrompt;
document.querySelectorAll(".copy-prompt").forEach(button => {
  button.onclick = () => {
    if (promptFolder !== $("folder").value.trim()) { syncPrompt(); return toast("正在更新交卷目录，请稍后再复制"); }
    send("copy",{text:$("prompt-text").textContent});
  };
});
$("form").onsubmit = event => {
  event.preventDefault();
  closeMenu();
  if (!enabled || busyStart || active) return;
  const metadata = readFields(), errors = validateFields(metadata);
  if (Object.keys(errors).length) return showErrors(errors);
  busyStart = true;
  $("start").disabled = true;
  send("start",{folder:$("folder").value.trim(),metadata});
};
$("stop").onclick = () => {
  $("stop").disabled = true;
  setStatus("正在停止","正在保留已完成的结果");
  send("cancel");
};
window.chrome.webview.addEventListener("message",event => receive(event.data));
send("init");
