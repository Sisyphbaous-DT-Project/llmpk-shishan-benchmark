"use strict";

const states = {pending:"待检查", running:"检查中", passed:"通过", failed:"未通过", error:"执行异常",
                cancelled:"已停止", skipped:"未完成"};
const levels = {简单:"easy", 中等:"medium", 困难:"hard", 压轴:"boss"};
let cases = [], currentCatalog = [], chosenLevel = "", report = null, reportName = "", active = false;
let timer = 0, began = 0, archived = false;
let qCount = 0, rCount = 0, rTotal = 20;
let runTitle = "";
const when = stamp => new Date(stamp).toLocaleString("zh-CN", {hour12:false});
const description = data => [data.provider, data.model, data.effort, data.harness, data.gray ? "灰测" : ""].filter(Boolean).join(" · ");

function updateRows(animate = false) {
  const play = animate ? PK.motion.list($("rows"),".case") : null;
  const move = animate ? PK.motion.pill($("levels"),".active") : null;
  const term = normalize($("search").value), status = $("result-filter").value;
  for (const el of $("levels").querySelectorAll("button")) {
    el.classList.toggle("active", el.dataset.level === chosenLevel);
    el.setAttribute("aria-pressed", String(el.dataset.level === chosenLevel));
  }
  const visible = cases.filter(c => (!chosenLevel || c.difficulty === chosenLevel) &&
    (!status || c.status === status || (status === "error" && ["cancelled","skipped"].includes(c.status))) &&
    (!term || normalize(c.id + " " + c.title).includes(term)));
  const rows = document.createDocumentFragment();
  for (const c of visible) {
    const row = make("button","case");
    row.dataset.id = c.id;
    row.append(make("code","",c.id),make("span","tag " + levels[c.difficulty],c.difficulty),
               make("span","",c.title),make("span","",c.points + " 分"),
               make("span","pill " + (c.status === "error" ? "error-state" : c.status),states[c.status]),
               make("span","chevron","›"));
    rows.append(row);
  }
  if (!visible.length) rows.append(make("div","empty","没有符合筛选条件的题目"));
  $("rows").replaceChildren(rows);
  move?.();
  play?.();
}

function score(id, number, format) {
  const element = $(id);
  if (element.dataset.score === String(number)) return;
  element.dataset.score = String(number);
  PK.motion.count(element, number, format);
}

function progress(id, value, total) {
  const bar = $(id);
  bar.setAttribute("aria-valuenow", String(value));
  bar.setAttribute("aria-valuemax", String(total));
  const fill = bar.firstElementChild;
  // 连续完成时浏览器直接从当前视觉位置过渡，避免积压动画或跳回上一格。
  fill.style.transitionDuration = active && value > 0 ? "" : "0s";
  fill.style.transform = "scaleX(" + value / total + ")";
}

function stats() {
  const passed = cases.filter(c => c.status === "passed");
  const data = report?.summary;
  const count = data?.completed ?? cases.filter(c => !["pending","running","cancelled"].includes(c.status)).length;
  const points = data?.points ?? passed.reduce((sum, c) => sum+c.points, 0);
  const maximum = data?.maximum ?? 127;
  const legacy = Boolean(report?.legacy);
  const complete = report?.complete === true;
  $("current-meta").hidden = legacy;
  $("legacy-meta").hidden = !legacy;
  if (legacy) text("legacy-meta","历史报告 · " + cases.length + " 题 · " + rTotal + " 项回归 · 规则 " + report.grading_revision);
  text("passed", "通过 " + passed.length + " / " + cases.length);
  text("maximum", " / " + maximum);
  score("points", points, v => String(Math.round(v)));
  score("raw", data?.raw_score_100 ?? data?.score_100 ?? (count ? points * 100 / maximum : null), v => v.toFixed(2));
  score("final", complete ? data.score_100 : null, v => v.toFixed(2));
  score("penalty", complete ? data.regression_penalty ?? null : null, v => (v ? "−" : "") + v.toFixed(2));
  $("deduct").querySelector("small").textContent = legacy && !("regression_penalty" in data) ? "旧规则 · 查看明细" : "查看明细";
  $("penalty").classList.toggle("error", complete && Number(data.regression_penalty) > 0);
  $("breakdown").replaceChildren(...Object.keys(levels).map(k =>
    make("span","",k + " " + passed.filter(c => c.difficulty === k).length + "/" + cases.filter(c => c.difficulty === k).length)));
  qCount = count;
  progress("q-progress", count, cases.length);
  text("q-count", count + " / " + cases.length + " 题");
  progress("r-progress", rCount, rTotal);
  text("r-count", rCount + " / " + rTotal + (legacy ? " 项" : " 组"));
  $("export").disabled = !report;
  updateRows();
}

function inspectCase(c) {
  const content = make("div");
  content.append(make("span","tag " + levels[c.difficulty], c.difficulty + " · " + c.points + " 分"),
                 make("p","",c.title));
  const status = states[c.status] + (Number.isFinite(c.duration) ? " · " + c.duration.toFixed(2) + " 秒" : "");
  content.append(make("p","muted",status));
  if (c.detail) content.append(make("pre","",c.detail));
  modal("第 " + c.id + " 题",content);
}

function deductions() {
  if (!report) return toast("请先完成阅卷或打开历史报告");
  const regression = report.regression;
  const content = make("div"), failures = regression.tests.filter(t => t.status === "failed");
  const weighted = regression.total_weight > 0 && regression.failed_weight != null;
  const summary = "检查 " + regression.tests.length + " 项，未通过 " + failures.length + " 项。";
  if (!report.complete) content.append(make("p","error",summary + "报告未完成，未计算正式扣分。"));
  else if (!weighted) content.append(make("p","",summary + "该旧版规则没有记录加权扣分，保留当时的成绩。"));
  else content.append(make("p","",summary + "失败权重 " + regression.failed_weight + " / " +
    regression.total_weight + "，合计扣 " + report.summary.regression_penalty + " 分。"));
  for (const result of failures) {
    const section = make("section");
    const notes = [];
    if (weighted && result.weight != null) {
      notes.push(result.severity, "权重 " + result.weight);
      if (report.complete) notes.push("单项约扣 " + (100 * result.weight / regression.total_weight).toFixed(4) + " 分");
    }
    if (result.timeout) notes.push("超时未完成");
    section.append(make("strong","",result.title));
    if (notes.length) section.append(make("small","",notes.join(" · ")));
    if (result.detail) section.append(make("pre","",result.detail));
    content.append(section);
  }
  modal("回归明细", content);
}

function showLog(item) {
  const output = $("log-output");
  output.querySelector(".empty")?.remove();
  const line = make("div","log-line");
  line.append(make("time","",new Date().toLocaleTimeString("zh-CN",{hour12:false})), make("strong","",item.name));
  if (item.seconds != null) line.append(make("span","muted",item.seconds.toFixed(2)+" 秒"));
  if (item.message) line.append(make("span","flex"), make("span",item.detail ? "error":"accent-text",item.message));
  if (item.detail) {
    const details = make("details");
    details.append(make("summary","","查看差异"),make("pre","",item.detail));
    line.append(details);
  }
  output.append(line);
  if ($("autoscroll").checked) output.scrollTop = output.scrollHeight;
}

function setStatus(state, note = "", kind = "") {
  text("run-state",state);
  $("run-state").className = "status " + kind;
  text("run-label",note);
  $("run-label").title = note;
}

let histories = [], historyVersion = "";
function historyFilter(version) {
  historyVersion = version;
  const move = PK.motion.pill($("history-versions"),".active");
  for (const button of $("history-versions").querySelectorAll("button")) {
    button.classList.toggle("active",button.dataset.version === version);
    button.setAttribute("aria-pressed",String(button.dataset.version === version));
  }
  move();
  renderHistory(histories);
}

function resetHistoryFilters() {
  $("history-search").value = "";
  historyFilter("");
}

function showLegacy(record) {
  const body = make("div","legacy-results");
  const summary = record.summary;
  const formula = "regression_penalty" in summary;
  const headline = make("div","legacy-summary");
  headline.append(make("span","",when(record.created_at) + " · 规则 " + record.grading_revision),
    make("strong","",record.complete ? (formula ? "最终得分 " : "旧版百分制 ") + summary.score_100 : "未完成"),
    make("div","","通过 " + summary.passed + " / " + summary.total_cases + " 题 · 加权分 " +
      summary.points + " / " + summary.maximum));
  if (formula && record.complete) headline.append(make("div","","原始百分制 " + summary.raw_score_100 +
    " · 回归扣分 " + summary.regression_penalty));
  body.append(headline,make("p","muted","迁移报告沿用原版规则和原始记录，未重新计分。"));
  const failed = record.regression.tests.filter(t => t.status !== "passed");
  body.append(make("h3","","回归检查 · " + record.regression.tests.length + " 项"));
  if (!failed.length) body.append(make("p","muted",record.regression.status === "passed" ? "回归通过" : "回归未完整执行"));
  function detail(label, row) {
    const block = make("details");
    block.append(make("summary",row.status === "failed" ? "error" : "",label));
    block.append(make("pre","",row.detail || states[row.status] || "无附加记录"));
    body.append(block);
  }
  for (const item of failed) detail(item.title + (item.timeout ? " · 超时" : ""),item);
  body.append(make("h3","","逐题结果"));
  for (const c of record.cases) detail([c.id, c.difficulty, c.title, states[c.status]].join(" · "),c);
  let openOnHome = false;
  modal(record.model,body,"在主页查看",() => { openOnHome = true; },() => {
    if (openOnHome) send("show_legacy");
  });
  const actions = $("dialog-actions");
  actions.firstElementChild.textContent = "返回";
  const csv = make("button","secondary-button","导出 CSV");
  csv.onclick = () => send("save_csv",{legacy:true});
  actions.insertBefore(csv,actions.lastElementChild);
}

function renderHistory(records) {
  histories = records;
  const key = normalize($("history-search").value);
  const rows = records.filter(row => {
    const version = !row.legacy ? "v3" : row.grading_revision.startsWith("2.5.") ? "v2.5" : "v2";
    return (!historyVersion || version === historyVersion) &&
      normalize([description(row),row.notes,row.grading_revision].join(" ")).includes(key);
  });
  text("history-count",rows.length);
  const list = $("history-list");
  list.replaceChildren();
  if (!rows.length) list.append(make("p","empty",records.length ? "没有符合条件的历史报告" :
    "暂无历史报告。可以在设置里迁移 V2、V2.5 阅卷器的报告。"));
  for (const row of rows) {
    const button = make("button","history-row");
    const info = make("span","flex");
    info.append(make("strong","",row.model), make("small","",[row.provider,row.effort,row.harness,row.gray ? "灰测" : ""].filter(Boolean).join(" · ")));
    if (row.legacy) info.append(make("small","","旧版报告 · 保留原成绩"));
    if (row.notes) info.append(make("small","",row.notes));
    const counts = make("span");
    counts.append(make("time","",when(row.created_at)),make("small","","规则 " + row.grading_revision + " · 通过 " +
      row.summary.passed + " / " + row.summary.total_cases));
    button.append(info,counts,make("span","history-score",row.complete ? row.summary.score_100 : "未完成"),
                  make("span","","›"));
    button.onclick = () => {
      if (active) return toast("请先结束当前阅卷");
      send("open",{path:row.path});
    };
    list.append(button);
  }
}

function drawReport(event) {
  report = event.report;
  reportName = event.name;
  archived = event.history;
  cases = report.cases;
  const done = report.complete;
  if (archived) {
    chosenLevel = $("search").value = "";
    setResultFilter("");
    rTotal = report.legacy ? report.regression.total_tests : 20;
    rCount = report.legacy ? report.regression.tests.length : done ? rTotal :
      new Set(report.regression.tests.map(t => t.node.split("::")[0])).size;
  } else if (done) rCount = rTotal;
  clearInterval(timer);
  $("time").hidden = !Number.isFinite(report.duration);
  if (!$("time").hidden) text("time", report.duration.toFixed(1) + " 秒");
  runTitle = description(report);
  if (report.legacy) runTitle += " · 规则 " + report.grading_revision + " · 保留原成绩";
  const error = !done && Object.keys(report.execution_errors || {}).length > 0;
  setStatus(error ? "执行异常" : !done ? "已停止" : archived ? "历史成绩" : "阅卷完成",
            runTitle, done ? "" : "bad");
  text("guards", report.regression.status === "passed" ? "全部通过" :
    report.regression.status === "failed" ? "发现功能退化" : "未完成");
  text("jobs",done?"已完成":"未完成");
  text("transfer",archived ? when(report.created_at) : done && uploadEnabled ? "等待上传" : "仅保存在本机");
  text("log-status",done ? "已完成" : "未完成");
  if (archived) {
    $("log-output").replaceChildren();
    showLog({name:runTitle,message:when(report.created_at)});
    for (const c of cases.filter(c => c.detail)) showLog({name:c.id+" "+c.title,detail:c.detail,message:states[c.status]});
    for (const t of report.regression.tests.filter(t => t.detail)) showLog({name:t.title,detail:t.detail,message:"回归未通过"});
    navigate("grade");
  } else showLog({name:done?"阅卷完成":"阅卷未完成",message:done?"最终得分 " + report.summary.score_100:"已保留部分结果"});
  stats();
}

function wireResults() {
  $("migrate").onclick = () => send("pick_legacy");
  $("history-search").oninput = () => renderHistory(histories);
  $("history-versions").onclick = e => {
    const button = e.target.closest("button");
    if (button) historyFilter(button.dataset.version);
  };
  $("levels").onclick = e => {
    const button = e.target.closest("[data-level]");
    if (button) { chosenLevel = button.dataset.level; updateRows(true); }
  };
  $("rows").onclick = e => {
    const id = e.target.closest("[data-id]")?.dataset.id;
    if (id) inspectCase(cases.find(c => c.id === id));
  };
  $("search").oninput = () => updateRows(true);
  $("result-filter").onchange = () => updateRows(true);
  $("deduct").onclick = deductions;
  $("export").onclick = () => send("save_csv");
  $("import").onclick = () => active ? toast("请先结束当前阅卷") : send("pick_report");
  $("reload-history").onclick = () => send("history");
  $("clear-logs").onclick = () => $("log-output").replaceChildren();
  $("log-output").append(make("div","empty","开始阅卷后，这里会逐项显示检查结果。"));
}
