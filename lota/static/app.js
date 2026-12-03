"use strict";

const $ = (selector) => document.querySelector(selector);
const root = $("#content");
const dialog = $("#dialog");
const state = {
  project: null, projects: [], tools: [], tab: "gallery", generation: 0,
  offset: 0, status: "", checkpoint: "", images: [], selections: new Map(),
  token: (()=>{try{return localStorage.getItem("lota-token")||sessionStorage.getItem("lota-token")||"";}catch{return "";}})(),
};
// 图库每页张数：可选，记在浏览器里（接口一次最多 200 张）
const PER_PAGE_OPTIONS = [36, 60, 100, 200];
const REVIEW_PAGE_SIZE = 48;   // 标注系统页“收不进来的标注”、已排除的图：每页张数（一页画太多图网页会卡）
let perPage = (() => { try { const n = +localStorage.getItem("lota-per-page"); return PER_PAGE_OPTIONS.includes(n) ? n : 36; } catch { return 36; } })();
const nav = [
  ["gallery", "原图与分拣", "M3 5h14v11H3z M4 14l4-5 3 3 2-2 3 4"],
  ["labels", "标注", "M4 4h8l4 4v9H4z M7 12l2 2 4-4"],
  ["datasets", "数据集", "M3 5h14v4H3z M4 9v7h12V9 M8 12h4"],
  ["models", "训练与模型", "M4 15h2m2 0V9m4 6V5m4 10v-3"],
  ["workflows", "工作流", "M3 4h5v4H3z M12 12h5v4h-5z M5 8v6h7 M12 5h5v4"],
  ["jobs", "任务记录", "M4 4h12v12H4z M7 7h6m-6 3h6m-6 3h6"],
];
// 左侧导航：按使用顺序分组。["tab", key] 是本页内的视图；["link", 地址, 名称, 图标, 标记] 是独立页面
const ICONS = {
  home: "M3 9l7-6 7 6v8H3z M8 17v-5h4v5",
  book: "M4 4h5a2 2 0 0 1 2 2v11a2 2 0 0 0-2-2H4z M16 4h-5 M16 4v11h-5",
  tag: "M3 3h7l7 7-7 7-7-7z M7 7h.01",
  flow: "M3 4h5v4H3z M12 12h5v4h-5z M5 8v6h7 M12 5h5v4",
  trophy: "M6 3h8v5a4 4 0 0 1-8 0z M6 5H3a3 3 0 0 0 3 3 M14 5h3a3 3 0 0 1-3 3 M10 12v3 M7 17h6",
  shield: "M10 2l7 3v5c0 4-3 7-7 8-4-1-7-4-7-8V5z M7 10l2 2 4-4",
  search: "M9 15A6 6 0 1 0 9 3a6 6 0 0 0 0 12z M13.5 13.5L17 17",
  camera: "M3 6h3l1.5-2h5L14 6h3v10H3z M10 14a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
  tool: "M12 3a4 4 0 0 0 4 5l-8 8a2 2 0 0 1-3-3l8-8a4 4 0 0 0-1-2z",
  gear: "M10 13a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M10 2v2m0 12v2M2 10h2m12 0h2M4.3 4.3l1.4 1.4m8.6 8.6 1.4 1.4M4.3 15.7l1.4-1.4m8.6-8.6 1.4-1.4",
  plug: "M7 2v4m6-4v4 M5 6h10v3a5 5 0 0 1-10 0z M10 14v4",
  filter: "M3 4h14l-5.5 6.5V16l-3 1.5v-7z",
};
const SIDEBAR = [
  ["开始", [["link", "/overview", "总览", "home"], ["link", "/guide", "使用指南", "book"]]],
  ["图像准备", [["link", "/prefilter", "初选", "filter"], ["link", "/types", "照片类型", "tag"]]],
  ["数据", [["tab", "gallery"], ["tab", "labels"], ["link", "/datasets", "数据集", "datasets"]]],
  ["训练与应用", [["link", "/flow", "工作流", "flow", "推荐"], ["link", "/models", "模型中心", "trophy"],
    ["link", "/inspect", "智能质检", "shield"], ["link", "/streams", "实时监控", "camera"], ["link", "/review", "结果复核", "search"], ["link", "/toolbox", "工具箱", "tool"]]],
  ["系统", [["tab", "jobs"], ["link", "/settings", "项目设置", "gear"], ["link", "/developers", "开发者 API", "plug"]]],
];
const LEGACY_TABS = ["datasets", "models", "workflows"];   // 已有新版独立页面，旧视图收进“旧版页面”
const fieldLabels = {
  image_ids: "图片 ID", image_id: "图片 ID", limit: "处理上限", stability_seconds: "文件稳定等待（秒）",
  decision: "复核结论", checkpoint: "检查点", site_id: "站点", note: "备注",
  max_distance: "感知哈希距离", tasks: "标注 JSON", version: "版本名",
  val_fraction: "验证集比例", test_fraction: "测试集比例", seed: "随机种子",
  dataset_version: "数据集版本", model_version: "模型版本", weights: "初始权重路径",
  alias: "发布别名", epochs: "训练轮次", imgsz: "输入尺寸", batch: "批大小", workers: "加载进程数",
  device: "运行设备", selector: "模型版本或别名", split: "评估数据集", confidence: "置信度阈值",
  predictions: "推理结果", min_confidence: "最低置信度", language: "识别语言",
  labels: "检测目标", destination: "目标文件夹", execute: "执行文件分流", hints_path: "历史分类文件", model_dir: "特征模型", batch_size: "批大小", tool: "工具",
};
const statusLabels = {
  accepted: "已确认", rejected: "已排除", pending: "待复核", queued: "待运行",
  running: "运行中", succeeded: "已完成", failed: "失败", paused: "已暂停",
  cancelled: "已取消", interrupted: "已中断",
};
const telemetryClasses = "transformer\nmeter\npole\ncabinet\nmanhole\ncable";
const logisticsClasses = "standard\nfragile\noversized\ndamaged";
const templates = {
  telecom: {id: "telecom-inspection", name: "通信巡检", task: "detect", classes: telemetryClasses, require_site: false},
  logistics: {id: "logistics-sorting", name: "物流分拣", task: "classify", classes: logisticsClasses, require_site: false},
  blank: {id: "", name: "", task: "detect", classes: "", require_site: false},
};

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key in node && !key.startsWith("aria")) node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}

function icon(path) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  svg.setAttribute("viewBox", "0 0 20 20");
  svg.setAttribute("aria-hidden", "true");
  const line = document.createElementNS(namespace, "path");
  for (const [key, val] of Object.entries({d: path, fill: "none", stroke: "currentColor", "stroke-width": "1.25", "stroke-linecap": "round", "stroke-linejoin": "round"})) line.setAttribute(key, val);
  svg.append(line);
  return svg;
}

function button(title, action, variant = "", extra = {}) {
  return h("button", {type: "button", class: "btn " + variant, onclick: action, ...extra}, title);
}

function asyncClick(fn) {
  return async (event) => {
    const target = event?.currentTarget;
    if (target && target instanceof HTMLButtonElement) target.disabled = true;
    try { await fn(event); } catch (error) { notifyUser(error.message, true); }
    finally { if (target && target instanceof HTMLButtonElement) target.disabled = false; }
  };
}

function message(error) {
  if (typeof error === "string") return error;
  if (Array.isArray(error)) return error.map((item) => (item.loc || []).join(".") + " " + item.msg).join("；");
  return error ? JSON.stringify(error) : "";
}

async function request(path, method = "GET", body, mode = "json") {
  if(method==="GET" && state.annotationTask && /\/projects\/[^/]+\/(annotations|datasets|models|hub\/(ls-status|review-items|review-tab|excluded|push-batches|batch-tab))(\?|$)/.test(path)){
    path+=(path.includes("?")?"&":"?")+"annotation_task="+encodeURIComponent(state.annotationTask);
  }
  const headers = {};
  if (state.token) headers.Authorization = "Bearer " + state.token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body)});
  if (!response.ok) {
    let error;
    try { error = await response.json(); } catch { error = null; }
    const text = message(error?.detail) || "请求失败 (" + response.status + ")";
    if (response.status === 401) $("#connection-dot").className = "indicator error";
    throw new Error(text);
  }
  return mode === "blob" ? response.blob() : response.status === 204 ? null : response.json();
}

// 保存子项目配置：保存时先取最新配置，只把这个编辑框管的那部分改上去，再按最新版本号保存。
// 后台任务（比如按照片类型抽图会自动加类别）随时会改配置；用打开窗口时的旧配置整份覆盖，要么报
// “Project revision changed”，要么把后台的改动冲掉。保存时又被改了就重取再试一次。
async function saveProjectConfig(project, apply) {
  for (let attempt = 0; ; attempt++) {
    const latest = await request(pathFor(project));
    const config = structuredClone(latest.config);
    apply(config, latest.config);
    try {
      return await request(pathFor(project), "PUT", {config, expected_revision: latest.revision});
    } catch (e) {
      if (attempt >= 2 || !/revision changed/i.test(e.message)) throw e;
    }
  }
}
function pathFor(project = state.project) {
  if (!project) throw new Error("请选择子项目场景");
  return "/api/projects/" + encodeURIComponent(project.id);
}

function notifyUser(text, failure = false) {
  const item = h("div", {class: "toast" + (failure ? " error" : "")}, text);
  $("#notifications").append(item);
  setTimeout(() => item.remove(), failure ? 7000 : 3600);
}

function selected(project = state.project) {
  if (!project) return new Set();
  if (!state.selections.has(project.id)) {
    let stored = [];
    try { stored = JSON.parse(sessionStorage.getItem("lota-selected-" + project.id) || "[]"); } catch {}
    state.selections.set(project.id, new Set(stored));
  }
  return state.selections.get(project.id);
}

// 当前子项目：所有页面共用（数据集、模型中心等页面读 localStorage，工作流读 sessionStorage），两处都写
function shareCurrentProject(id) { try { sessionStorage.setItem("lota-project", id); localStorage.setItem("lota-project", id); } catch {} }

function saveSelection(project = state.project) {
  if (project) sessionStorage.setItem("lota-selected-" + project.id, JSON.stringify([...selected(project)]));
}

function empty(text) { return h("div", {class: "empty"}, text); }
function panel(...children) { return h("section", {class: "panel"}, children); }
function code(data) { return h("pre", {class: "code"}, JSON.stringify(data, null, 2)); }
function pill(text, type = "") { return h("span", {class: "pill " + type}, text); }
function statusPill(value) {
  return pill(statusLabels[value] || value || "—",
    ["accepted", "succeeded"].includes(value) ? "good" :
    ["rejected", "failed", "cancelled"].includes(value) ? "bad" :
    ["running", "pending", "interrupted"].includes(value) ? "warn" : "");
}
function page(title, hint, actions) {
  return h("header", {class: "page-head"},
    h("div", {}, h("h1", {}, title), hint ? h("p", {}, hint) : null), actions || null);
}
function field(title, control, hint = "", wide = false) {
  return h("label", {class: "field" + (wide ? " wide" : "") + (control.type === "checkbox" ? " check" : "")},
    control.type === "checkbox" ? [control, h("span", {}, title)] : [h("span", {}, title), control],
    hint ? h("small", {}, hint) : null);
}
function option(value, title) { return h("option", {value}, title); }
function select(values, current, extra = {}) {
  const control = h("select", extra, values.map((entry) => Array.isArray(entry) ? option(...entry) : option(entry, entry)));
  if (current !== undefined) control.value = current;
  return control;
}
function textInput(value = "", extra = {}) { return h("input", {type: "text", value, ...extra}); }
function lines(value = "") { return h("textarea", {value}); }
function splitLines(value) { return value.split(/[\n,]+/).map((x) => x.trim()).filter(Boolean); }

function openDialog(title, content, wide = false) {
  if (dialog._viewerCleanup) dialog._viewerCleanup();  // 打开别的对话框时退出大图查看器
  dialog.classList.toggle("wide", wide);
  dialog.replaceChildren(
    h("header", {class: "dialog-head"}, h("h2", {id: "dialog-title"}, title), button("关闭", () => dialog.close(), "small")),
    h("div", {class: "dialog-body"}, content),
  );
  if (!dialog.open) { dialog._scrollY = window.scrollY; dialog.showModal(); }
}
// 对话框关掉时浏览器会把焦点还给打开它的按钮（常在页面顶部），页面跟着跳上去；这里恢复原来的滚动位置
dialog.addEventListener("close", () => { const y = dialog._scrollY; if (y != null) requestAnimationFrame(() => window.scrollTo(0, y)); });

function formContent(children, title, submit) {
  const errorBox = h("p", {class: "form-error", role: "alert"});
  const submitButton = h("button", {type: "submit", class: "btn primary"}, title);
  const form = h("form", {}, children, errorBox, h("div", {class: "actions"}, submitButton));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submitButton.disabled = true;
    errorBox.textContent = "";
    try { await submit(); }
    catch (error) { errorBox.textContent = error.message; }
    finally { submitButton.disabled = false; }
  });
  return form;
}

function renderShell() {
  const picker = $("#project-picker");
  picker.replaceChildren(option("", state.projects.length ? "请选择场景" : "尚无场景"),
    ...state.projects.map((project) => option(project.id, project.config.name)));
  picker.value = state.project?.id || "";
  $("#current-name").textContent = state.project ? state.project.config.name : "场景管理";
  const tabItem = (key, suffix = "") => {
    const [, title, shape] = nav.find((n) => n[0] === key);
    return h("button", {
      type: "button", class: "nav-item", "aria-current": state.tab === key ? "page" : "false",
      disabled: !state.project, onclick: () => navigate(key),
    }, h("span", {class: "nav-icon"}, icon(shape)), title + suffix);
  };
  const linkItem = (href, title, shape, badge) => h("a", {class: "nav-item", href},
    h("span", {class: "nav-icon"}, icon(ICONS[shape] || nav.find((n) => n[0] === shape)[2])), title,
    badge ? h("span", {class: "nav-badge"}, badge) : null);
  const legacyOpen = LEGACY_TABS.includes(state.tab);
  $("#navigation").replaceChildren(
    ...SIDEBAR.map(([group, items]) => h("div", {class: "nav-group"}, h("div", {class: "nav-title"}, group),
      ...items.map((it) => it[0] === "tab" ? tabItem(it[1]) : linkItem(...it.slice(1))))),
    h("details", {class: "nav-group nav-legacy", open: legacyOpen},
      h("summary", {class: "nav-title"}, "旧版页面"),
      ...LEGACY_TABS.map((key) => tabItem(key, "（旧版）"))));
  const project = state.project;
  $("#project-actions").replaceChildren(...(project ? [
    pill(project.active ? "运行中" : "已停用", project.active ? "good" : "warn"),
    button("配置", () => scenarioDialog(project), "small"),
    button("合并", () => mergeDialog(project), "small", {title: "把别的子项目并进来：它变成这里的一个标注任务"}),
    button(project.active ? "停用场景" : "启动场景", asyncClick(async () => {
      await request(pathFor(project) + "/activate", "POST", {active: !project.active});
      await initialize(project.id);
    }), project.active ? "small" : "small primary"),
  ] : []));
}

// 合并子项目：把 B 并进当前子项目 A。B 的标注 / 数据集 / 模型变成 A 的一个标注任务，图片和类别并进 A，B 停用（目录保留）
function mergeDialog(project) {
  const others = (state.projects || []).filter((p) => p.id !== project.id && !String(p.config?.name || "").startsWith("[已并入"));
  if (!others.length) { notifyUser("没有可以并入的其他子项目", true); return; }
  const source = select(others.map((p) => [p.id, (p.config?.name || p.id) + "（" + p.id + "）"]), others[0].id);
  const code = textInput(others[0].id, {placeholder: "小写字母、数字、短横线"});
  source.onchange = () => { code.value = source.value; out.replaceChildren(); go.disabled = true; };
  code.oninput = () => { out.replaceChildren(); go.disabled = true; };
  const out = h("div"), body = () => ({source: source.value, task_code: code.value.trim()});
  const n = (x) => (x == null ? 0 : x);
  const show = (r, done) => {
    const c = r.catalog || {}, f = r.files || {}, learn = r.sorting?.learning || {}, cats = r.categories || {};
    const ls = r.label_studio;
    out.replaceChildren(h("div", {class: "panel"},
      h("p", {}, h("strong", {}, (done ? "已合并：" : "试合并结果（还没改任何东西）：")), "“" + r.source_name + "” → “" + r.target_name + "” 的标注任务 ",
        h("code", {}, r.task_code), "。"),
      h("ul", {},
        h("li", {}, `图片：B 共 ${n(c.images_b)} 张，新增 ${n(c.new)} 张，两边都有 ${n(c.already_in_a)} 张（相同内容只留一份）` +
          (c.skipped_deleted_in_a ? `，A 里删过的 ${c.skipped_deleted_in_a} 张不并` : "") + `；原图副本${done ? "" : "将"}硬链接 ${n(c.raw_linked)} 张`),
        h("li", {}, `标注任务：B 本身变成 ${r.task_code}` + (Object.keys(r.annotation_tasks?.moved || {}).length
          ? "；B 原有任务 " + Object.entries(r.annotation_tasks.moved).map(([a, b]) => a + " → " + b).join("、") : "")),
        h("li", {}, "搬过去的内容：" + ((f.items || []).join("、") || "（B 还没有标注 / 模型）") +
          (done ? `（复制 ${n(f.copied)} 个、硬链接 ${n(f.linked)} 个、改写路径 ${n(f.rewritten)} 个）` : "")),
        h("li", {}, "类别：新增 " + ((cats.added || []).join("、") || "无") +
          ((cats.conflicts_a_kept || []).length ? "；同代码不同名（保留 A 的）：" + cats.conflicts_a_kept.map((x) => `${x.code}（A：${x.a} / B：${x.b}）`).join("、") : "")),
        h("li", {}, `人工确认的类别：新增 ${n(learn.added)} 张` + ((learn.conflicts || []).length ? `；${learn.conflicts.length} 张两边不一致，保留 A 的` : "")),
        (r.sources_added || []).length ? h("li", {}, "图片来源：加入 " + r.sources_added.join("、")) : "",
        (r.workflows || []).length ? h("li", {}, "工作流：" + r.workflows.join("、") + "（标注 / 数据集 / 模型步骤已绑定到这个任务）") : "",
        ls ? h("li", {}, `Label Studio 项目 #${ls.project_id}：` + (ls.warning || ls.plan || ((ls.storage_added ? "已登记 A 的原图目录；" : "") + `webhook 改了 ${n(ls.webhooks_updated)} 个`))) : "",
        ...(r.warnings || []).map((w) => h("li", {class: "error"}, w)),
        h("li", {class: "small muted"}, done ? "B 已停用并改名“[已并入 …]”，目录原样保留；确认没问题后可以手动删除。" :
          "正式合并后 B 会停用并改名“[已并入 …]”，目录保留；A 的已有数据冲突时都以 A 为准。"))));
  };
  const trial = asyncClick(async () => {
    out.replaceChildren(empty("正在试合并…"));
    try { show(await request(pathFor(project) + "/merge", "POST", {...body(), dry_run: true}), false); go.disabled = false; }
    catch (e) { out.replaceChildren(h("p", {class: "error"}, e.message)); }
  });
  const go = button("正式合并", asyncClick(async () => {
    if (!confirm(`把“${source.selectedOptions[0].textContent}”并入“${project.config?.name || project.id}”？`)) return;
    go.disabled = true;
    out.replaceChildren(empty("正在合并…（大文件用硬链接，一般很快）"));
    try { const r = await request(pathFor(project) + "/merge", "POST", {...body(), dry_run: false}); show(r, true); await initialize(project.id); }
    catch (e) { out.replaceChildren(h("p", {class: "error"}, e.message)); }
  }), "primary", {disabled: true});
  openDialog("合并子项目到“" + (project.config?.name || project.id) + "”", h("div", {},
    h("p", {}, "选一个子项目并进来：它的标注、数据集、模型变成这里的一个标注任务（原来训练的模型还能用），图片和类别并进来，相同的图只留一份。先试合并看报告，再正式合并。"),
    h("div", {class: "form-grid"}, field("要并入的子项目", source), field("变成的标注任务代码", code, "默认用子项目代码")),
    h("div", {class: "actions"}, button("试合并（只看报告）", trial), go), out), true);
}

// 当前标注任务按子项目存在浏览器里，key 和 ui.js 一样：标注系统 / 数据集 / 模型中心切过去都是同一个任务
function loadAnnotationTask(project){
  if(!project)return "";
  let t="";try{t=localStorage.getItem("lota.annotationTask:"+project.id)||"";}catch{}
  return t&&(project.config?.annotation_tasks||{})[t]?t:"";
}
function saveAnnotationTask(project,t){
  state.annotationTask=t||"";
  if(!project)return;
  try{t?localStorage.setItem("lota.annotationTask:"+project.id,t):localStorage.removeItem("lota.annotationTask:"+project.id);}catch{}
}

async function initialize(preferred) {
  const generation = ++state.generation;
  try {
    const [projects, tools] = await Promise.all([request("/api/projects"), request("/api/tools")]);
    if (generation !== state.generation) return;
    state.projects = projects;
    state.tools = tools;
    const chosen = preferred ?? state.project?.id ?? (()=>{try{return sessionStorage.getItem("lota-project")||localStorage.getItem("lota-project");}catch{return null;}})();
    const previousId=state.project?.id;
    state.project = projects.find((project) => project.id === chosen) || projects[0] || null;
    if(previousId!==state.project?.id)state.annotationTask=loadAnnotationTask(state.project);   // 每个子项目记住自己的当前标注任务（数据集、模型中心页同一份）
    if (state.project) shareCurrentProject(state.project.id);
    $("#connection-dot").className = "indicator ready";
    await navigate(state.tab);
  } catch (error) {
    $("#connection-dot").className = "indicator error";
    renderShell();
    root.replaceChildren(page("连接工作台", error.message), button("连接设置", connectionDialog, "primary"));
  }
}

async function navigate(tab) {
  state.tab = tab;
  const generation = ++state.generation;
  renderShell();
  if (!state.project) {
    root.replaceChildren(page("子项目场景", "从场景模板开始，配置原图目录、标签和工作流。"),
      panel(button("新建场景", () => scenarioDialog(), "primary")));
    return;
  }
  root.replaceChildren(empty("正在加载…"));
  const projects = {gallery: galleryPage, labels: labelsPage, datasets: datasetsPage,
    models: modelsPage, workflows: workflowsPage, jobs: jobsPage};
  try {
    const content = await projects[tab]();
    if (generation === state.generation) {
      disconnectThumbs();
      root.replaceChildren(content);
      if (tab === "gallery") observeThumbs();
    }
  } catch (error) {
    if (generation === state.generation) root.replaceChildren(empty(error.message),
      button("重试", () => navigate(tab)));
  }
}

// 操作完只刷新内容：不清空页面、不回到顶部，已经加载好的缩略图直接搬过去（不重新下载、不闪）
async function refresh(tab = state.tab) {
  if (!state.project || state.tab !== tab) return;
  const pages = {gallery: galleryPage, labels: labelsPage, datasets: datasetsPage,
    models: modelsPage, workflows: workflowsPage, jobs: jobsPage};
  const generation = ++state.generation;
  let content;
  try { content = await pages[tab](); } catch (error) { notifyUser("刷新失败：" + error.message); return; }
  if (generation !== state.generation) return;
  const y = window.scrollY;   // 换内容前一刻的位置（对话框关闭后的滚动已经恢复）
  const loaded = new Map();
  for (const old of root.querySelectorAll(".photo-media[data-started]")) if (old.querySelector("img")) loaded.set(old.dataset.path, old);
  for (const media of content.querySelectorAll?.(".photo-media") || []) {
    const old = loaded.get(media.dataset.path);
    if (old) { media.replaceChildren(...old.childNodes); media.dataset.started = "true"; }
  }
  disconnectThumbs();
  root.replaceChildren(content);
  if (tab === "gallery") observeThumbs();
  window.scrollTo(0, y);
}

function connectionDialog() {
  const token = textInput(state.token, {type: "password", autocomplete: "off", placeholder: "使用服务配置的访问令牌"});
  openDialog("连接设置", formContent(field("访问令牌", token, "仅保存在当前浏览器标签页的会话中。"), "保存并连接", async () => {
    state.token = token.value.trim();
    sessionStorage.setItem("lota-token", state.token); try{localStorage.setItem("lota-token", state.token);}catch{}
    dialog.close();
    await initialize();
  }));
}

$("#connection-button").addEventListener("click", connectionDialog);
$("#new-project").addEventListener("click", () => scenarioDialog());
$("#project-picker").addEventListener("change", (event) => {
  const project = state.projects.find((item) => item.id === event.target.value);
  if (!project) return renderShell();
  state.project = project;
  state.offset = 0;
  state.status = "";
  state.checkpoint = "";
  shareCurrentProject(project.id);
  navigate("gallery");
});

function scenarioDialog(project) {
  const initial = project?.config || {};
  const template = select([["telecom", "通信巡检"], ["logistics", "物流分拣"], ["blank", "自定义"]], "telecom");
  const identifier = textInput(project?.id || "", {required: true, pattern: "[a-z0-9][a-z0-9-]{0,62}", readOnly: Boolean(project)});
  const name = textInput(initial.name || "", {required: true, maxLength: 100});
  const task = select([["detect", "目标检测（画框：找出物体在哪）"], ["segment", "实例分割（画轮廓：裂纹、锈蚀面积、病灶）"], ["obb", "旋转框（框 + 角度：俯拍、零件、抓取）"], ["pose", "姿态关键点（人体、机械臂、车辆关键点）"], ["classify", "图像分类（整张图是什么）"]], initial.task || "detect");
  const classes = lines((initial.classes || []).join("\n"));
  classes.required = true;
  const requireSite = h("input", {type: "checkbox", checked: initial.require_site ?? false});
  const interval = h("input", {type: "number", min: 0, max: 86400, step: 1, value: initial.scan_interval_seconds ?? 0, required: true});
  const scanLimit = h("input", {type: "number", min: 1, max: 1000000, step: 1, value: initial.scan_limit ?? 5000, required: true});
  const studio = initial.label_studio || {};
  const studioUrl = textInput(studio.base_url || "", {type: "url", placeholder: "http://127.0.0.1:8080"});
  const studioId = h("input", {type: "number", min: 1, step: 1, value: studio.project_id ?? ""});
  const studioToken = textInput(studio.token_env || "", {placeholder: "LABEL_STUDIO_TOKEN"});
  const studioMedia = textInput(studio.media_base || "", {placeholder: "http://host/media/{image_id}"});
  const studioLocal = textInput(studio.local_files_root || "");
  const sourceRows = [];
  const sourceList = h("div");
  function addSource(source = {}) {
    const row = {
      name: textInput(source.name || "", {placeholder: "来源名称"}),
      path: textInput(source.path || "", {placeholder: "/path/to/originals"}),
      site_pattern: textInput(source.site_pattern || "", {placeholder: "(?P<site>...)"}),
      checkpoint: textInput(source.checkpoint || ""),
      manifest_path: textInput(source.manifest_path || ""),
      exclude: textInput((source.exclude || []).join(",")),
      recursive: h("input", {type: "checkbox", checked: source.recursive ?? true}),
    };
    const item = h("div", {class: "step"}, h("div", {class: "form-grid"},
      field("来源名称", row.name), field("服务器绝对路径", row.path),
      field("站点提取表达式", row.site_pattern), field("默认检查点", row.checkpoint),
      field("下载清单路径", row.manifest_path), field("排除模式（逗号分隔）", row.exclude),
      field("包含子目录", row.recursive),
      button("移除来源", () => { sourceRows.splice(sourceRows.indexOf(row), 1); item.remove(); }, "danger small")));
    sourceRows.push(row);
    sourceList.append(item);
  }
  for (const source of initial.sources || []) addSource(source);
  const routeRows = [];
  const routeList = h("div");
  function addRoute(label = "", destination = "") {
    const row = [textInput(label, {placeholder: "类别代码"}), textInput(destination, {placeholder: "目的地或队列"})];
    const item = h("div", {class: "step"}, h("div", {class: "form-grid"},
      field("类别代码", row[0]), field("分流去向", row[1]),
      button("移除路由", () => { routeRows.splice(routeRows.indexOf(row), 1); item.remove(); }, "danger small")));
    routeRows.push(row);
    routeList.append(item);
  }
  for (const [key, value] of Object.entries(initial.routes || {})) addRoute(key, value);
  function applyTemplate() {
    const data = templates[template.value];
    identifier.value = data.id;
    name.value = data.name;
    task.value = data.task;
    classes.value = data.classes;
    requireSite.checked = data.require_site;
  }
  if (!project) { applyTemplate(); template.addEventListener("change", applyTemplate); }
  const form = formContent([
    h("div", {class: "form-grid"},
      project ? null : field("场景模板", template, "", true),
      field("场景 ID", identifier), field("显示名称", name),
      field("旧版默认任务（兼容）", task), field("发布数据集时要求站点信息", requireSite),
      field("旧版默认标签（兼容）", classes, "检测和分类请在标注任务管理中分别配置。", true),
      field("自动扫描间隔（秒）", interval, "0 表示手动扫描。"),
      field("每次扫描处理上限", scanLimit)),
    h("fieldset", {}, h("legend", {}, "图片来源"), sourceList, button("添加来源", () => addSource(), "small")),
    h("fieldset", {}, h("legend", {}, "Label Studio"), h("div", {class: "form-grid"},
      field("服务 URL", studioUrl), field("标注项目 ID", studioId),
      field("令牌环境变量名称", studioToken),
      field("媒体 URL", studioMedia), field("本地文件根目录", studioLocal, "媒体 URL 或本地文件根目录至少填写一个。"))),
    h("fieldset", {}, h("legend", {}, "类别分流"), routeList, button("添加路由", () => addRoute(), "small")),
  ], "保存场景", async () => {
    const sources = sourceRows.map((row) => ({
      name: row.name.value.trim(), path: row.path.value.trim(), recursive: row.recursive.checked,
      ...Object.fromEntries(["site_pattern", "checkpoint", "manifest_path"]
        .filter((key) => row[key].value.trim()).map((key) => [key, row[key].value.trim()])),
      exclude: splitLines(row.exclude.value),
    })).filter((source) => source.path || source.name);
    const config = {
      name: name.value.trim(), task: task.value, classes: splitLines(classes.value), require_site: requireSite.checked, categories: initial.categories || {}, annotation_tasks: initial.annotation_tasks || {},
      sources, scan_interval_seconds: Number(interval.value), scan_limit: Number(scanLimit.value),
      routes: Object.fromEntries(routeRows.filter(([key]) => key.value.trim())
        .map(([key, value]) => [key.value.trim(), value.value.trim()])),
    };
    if (studioUrl.value.trim()) config.label_studio = {
      base_url: studioUrl.value.trim(), project_id: Number(studioId.value), token_env: studioToken.value.trim(),
      media_base: studioMedia.value.trim() || null, local_files_root: studioLocal.value.trim() || null,
    };
    const id = identifier.value.trim();
    if (project) await saveProjectConfig({id}, (fresh) => {
      const keep = {categories: fresh.categories || {}, annotation_tasks: fresh.annotation_tasks || {}};
      for (const k of ["label_studio", ...Object.keys(config)]) delete fresh[k];   // 表单没填 Label Studio = 去掉连接，和以前一样
      Object.assign(fresh, config, keep);
    });
    else await request("/api/projects/" + encodeURIComponent(id), "PUT", {config});
    dialog.close();
    notifyUser("场景已保存");
    await initialize(id);
  });
  openDialog(project ? "编辑场景" : "新建子项目场景", form);
}

let thumbObserver;
function disconnectThumbs() {
  if (thumbObserver) { thumbObserver.disconnect(); thumbObserver = null; }
}

async function loadPhoto(target) {
  if (target.dataset.started) return;
  target.dataset.started = "true";
  try {
    const blob = await request(target.dataset.path, "GET", undefined, "blob");
    if (!target.isConnected) return;
    const url = URL.createObjectURL(blob);
    const image = h("img", {alt: target.dataset.alt || "图片预览", decoding: "async"});
    image.addEventListener("load", () => URL.revokeObjectURL(url), {once: true});
    image.addEventListener("error", () => {
      URL.revokeObjectURL(url);
      if (target.isConnected) target.replaceChildren(h("span", {}, "无法显示图片"));
    }, {once: true});
    image.src = url;
    target.replaceChildren(image);
  } catch {
    if (target.isConnected) target.replaceChildren(h("span", {}, "预览不可用"));
  }
}

function observeThumbs() {
  const targets = root.querySelectorAll(".photo-media");
  if (!("IntersectionObserver" in window)) { targets.forEach(loadPhoto); return; }
  thumbObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) if (entry.isIntersecting) {
      thumbObserver?.unobserve(entry.target);
      loadPhoto(entry.target);
    }
  }, {rootMargin: "160px"});
  targets.forEach((target) => thumbObserver.observe(target));
}

function fileName(photo) {
  return (photo.source_path || photo.path || photo.image_id).split(/[\\/]/).pop();
}

function previewPath(project, photo) {
  return pathFor(project) + "/images/" + encodeURIComponent(photo.image_id) + "/preview";
}

function updateSelectionUI() {
  const values = selected();
  const count = $("#selection-count");
  if (count) count.textContent = "已选 " + values.size + " 张";
  for (const card of root.querySelectorAll(".photo[data-image-id]")) {
    const marked = values.has(card.dataset.imageId);
    card.classList.toggle("is-selected", marked);
    card.querySelector('input[type="checkbox"]').checked = marked;
  }
  for (const action of root.querySelectorAll("[data-needs-selection]")) {
    action.disabled = !values.size || !state.project?.active;
  }
}

function changeSelection(photo, checked, project = state.project) {
  const values = selected(project);
  if (checked) values.add(photo.image_id); else values.delete(photo.image_id);
  saveSelection(project);
  if (project?.id === state.project?.id) updateSelectionUI();
}

function setVisible(checked) {
  const values = selected();
  for (const photo of state.images) {
    if (checked) values.add(photo.image_id); else values.delete(photo.image_id);
  }
  saveSelection();
  updateSelectionUI();
}

// 选中当前筛选范围里的全部图片（跨页）。后台工具一次最多处理 1000 张，所以最多选 1000 张
const SELECT_ALL_MAX = 1000;
async function selectAllInRange(project = state.project) {
  const r = state.galleryRange || {}, values = selected(project), ids = [];
  for (let offset = 0; ids.length < SELECT_ALL_MAX; offset += 200) {
    const q = new URLSearchParams({limit: "200", offset: String(offset)});
    let rows;
    if (r.usingSorting) { if (r.category) q.set("category", r.category); if (!r.status) q.set("exclude_rejected", "true"); rows = (await request(pathFor(project) + "/sorting?" + q)).items || []; }
    else { q.set("status", !r.status ? "active" : r.status === "all" ? "" : r.status); if (!q.get("status")) q.delete("status"); if (r.checkpoint) q.set("checkpoint", r.checkpoint); if (r.category) q.set("category", r.category); rows = await request(pathFor(project) + "/images?" + q); }   // 类别 + 状态一起筛时也要带类别，跟列表页一致（以前漏了，会从全部类别里选满 1000 张）
    ids.push(...rows.map((x) => x.image_id));
    if (rows.length < 200) break;
  }
  const chosen = ids.slice(0, SELECT_ALL_MAX);
  for (const id of chosen) values.add(id);
  saveSelection(project); updateSelectionUI();
  notifyUser("已选中 " + chosen.length + " 张" + (ids.length > SELECT_ALL_MAX || (r.total || 0) > SELECT_ALL_MAX ? "（筛选范围超过 " + SELECT_ALL_MAX + " 张，只选了前 " + SELECT_ALL_MAX + " 张；处理完再选下一批）" : ""));
}

function clearSelection() {
  selected().clear();
  saveSelection();
  updateSelectionUI();
}

function stat(label, value) {
  return h("div", {class: "metric"}, h("span", {}, label), h("strong", {}, String(value ?? 0)));
}

function flags(photo) {
  const bits = [statusPill(photo.status)];
  if (photo.raw_path) bits.push(pill("已抽取", "good"));
  if ((photo.aliases || []).length > 1) bits.push(pill("同内容 ×" + photo.aliases.length));
  if (photo.site_conflict?.length || photo.checkpoint_conflict?.length) bits.push(pill("来源冲突", "warn"));
  if (!photo.site_id && state.project?.config.require_site) bits.push(pill("缺站点", "warn"));
  if (photo.quality?.flags?.length) bits.push(pill("画质提醒", "warn"));
  return bits;
}

function imageCard(project, photo) {
  const name = fileName(photo);
  const thumbnail = h("button", {type: "button", class: "photo-media",
    "aria-label": "预览 " + name, dataset: {path: previewPath(project, photo), alt: name},
    onclick: () => previewDialog(project, photo),
  }, h("span", {}, "图片预览"));
  const check = h("input", {type: "checkbox", checked: selected(project).has(photo.image_id),
    onchange: (event) => changeSelection(photo, event.target.checked, project)});
  const meta = [photo.site_id, photo.checkpoint, photo.width && photo.height ? photo.width + " × " + photo.height : null].filter(Boolean).join(" · ");
  return h("article", {class: "photo" + (check.checked ? " is-selected" : ""), dataset: {imageId: photo.image_id}}, thumbnail,
    h("div", {class: "photo-body"}, h("strong", {class: "photo-name", title: name}, name),
      h("div", {class: "actions"}, flags(photo)), h("p", {class: "photo-meta", title: meta}, meta),
      h("div", {class: "rail"}, h("label", {class: "photo-select"}, check, "选取"),
        button("复核", () => reviewDialog(project, photo), "small"))));
}

async function queueTool(tool, args, project = state.project, announce = true) {
  const takesTask = !!state.tools.find((t) => t.id === tool)?.schema?.properties?.annotation_task;
  if(state.annotationTask && takesTask && /^(labels|dataset|model)\./.test(tool))args={...args,annotation_task:state.annotationTask};
  const job = await request(pathFor(project) + "/tools/" + encodeURIComponent(tool), "POST", args);
  if (announce) notifyUser("已提交任务 " + String(job.id || "").slice(0, 8));
  return job;
}

async function waitJob(project, job, rounds = 14) {
  if (!job.id) return job;
  for (let i = 0; i < rounds; i++) {
    if (i) await new Promise((resolve) => setTimeout(resolve, 650));
    const current = await request(pathFor(project) + "/jobs/" + encodeURIComponent(job.id));
    if (current.status === "succeeded") return current;
    if (["failed", "interrupted", "cancelled"].includes(current.status)) throw new Error(current.error || statusLabels[current.status]);
  }
  return null;
}

function confirmExtract(project = state.project) {
  const ids = [...selected(project)];
  if (!ids.length) return;
  const node = formContent(h("p", {}, "把选中的 " + ids.length + " 张原图复制到当前场景的原图库。"), "确认抽取", async () => {
    const job = await queueTool("catalog.extract", {image_ids: ids}, project);
    dialog.close();
    const result = await waitJob(project, job);
    if (result && project.id === state.project?.id && state.tab === "gallery") refresh("gallery");
  });
  openDialog("确认抽取样本", node);
}

async function galleryPage() {
  const project = state.project;
  const query = new URLSearchParams({limit: String(perPage), offset: String(state.offset)});
  // 复核状态：空 = 默认不显示已排除的；all = 全部（含已排除）
  if (state.status && state.status !== "all") query.set("status", state.status);
  else if (!state.status) query.set("status", "active");
  if (state.checkpoint) query.set("checkpoint", state.checkpoint);
  if (state.category) query.set("category", state.category);   // 类别 + 状态 / 检查点一起筛（以前这时会忽略类别）
  const sortQuery=new URLSearchParams({limit:String(perPage),offset:String(state.offset)});
  if(state.category)sortQuery.set("category",state.category);
  if(!state.status)sortQuery.set("exclude_rejected","true");
  const [stats, originalImages, sorting] = await Promise.all([request(pathFor(project) + "/stats"), request(pathFor(project) + "/images?" + query),request(pathFor(project)+"/sorting?"+sortQuery)]);
  // 选了某个自动分类才按分拣结果列；默认列全部原图（没有分拣结果的图也要看得到）
  const usingSorting=!!state.category&&(!state.status||state.status==="all")&&!state.checkpoint;
  const images=usingSorting?sorting.items:originalImages;
  // 当前筛选范围一共多少张（按检查点筛选时算不出总数，只能逐页翻）
  let total=null;
  if(usingSorting)total=state.category?(sorting.categories[state.category]||0):Object.values(sorting.categories).reduce((a,b)=>a+b,0);
  else if(!state.checkpoint&&!state.category)total=state.status==="all"?stats.total:!state.status?stats.total-((stats.review||{}).rejected||0):state.status==="extracted"?stats.extracted:(stats.review||{})[state.status]??null;
  state.galleryRange={usingSorting,category:state.category||"",status:state.status||"",checkpoint:state.checkpoint||"",total};
  if (project !== state.project) return document.createDocumentFragment();
  state.images = images;
  const status = select([["", "未排除的（默认）"], ["all", "全部（含已排除）"], ["pending", "待复核"], ["accepted", "已确认"],
    ["rejected", "已排除"], ["extracted", "已抽取"]], state.status, {class: "filter", "aria-label": "复核状态"});
  const checkpoint = textInput(state.checkpoint, {class: "filter", placeholder: "输入检查点", "aria-label": "检查点筛选"});
  const category=select([["","全部自动分类"],...Object.entries(sorting.categories).map(([key,count])=>[key,categoryLabel(key,project.config)+" ("+count+")"])],state.category||"");
  category.onchange=()=>{state.category=category.value;state.offset=0;navigate("gallery");};
  const filter = h("form", {class: "gallery-filter"}, category, status, checkpoint,
    h("button", {type: "submit", class: "btn"}, "筛选"));
  filter.addEventListener("submit", (event) => {
    event.preventDefault(); state.status = status.value; state.checkpoint = checkpoint.value.trim(); state.offset = 0; navigate("gallery");
  });
  const hasSelection = selected(project).size > 0 && project.active;
  const selection = h("section", {class: "panel tight selection-bar"}, h("div", {class: "rail"},
    h("div", {class: "actions"}, h("strong", {id: "selection-count"}, "已选 " + selected(project).size + " 张"),
      button("选中本页", () => setVisible(true), "small", {disabled: !images.length}),
      button("取消本页", () => setVisible(false), "small", {disabled: !images.length}),
      button("选中全部筛选结果" + (total != null ? "（" + Math.min(total, SELECT_ALL_MAX) + " 张）" : ""), asyncClick(() => selectAllInRange(project)), "small", {disabled: !images.length, title: "把当前筛选范围里的图全部勾上（跨页），一次最多 " + SELECT_ALL_MAX + " 张"}),
      button("清空", clearSelection, "small")),
    h("div", {class: "actions"},
      button("批量复核所选", () => batchReviewDialog(project), "small", {disabled: !hasSelection, dataset: {needsSelection: "true"}}),
      button("提交标注", () => toolDialog("labels.push", {image_ids: [...selected(project)]}), "small", {
        disabled: !hasSelection, dataset: {needsSelection: "true"}}),
      button("抽取所选", () => confirmExtract(project), "small primary", {disabled: !hasSelection, dataset: {needsSelection: "true"}}))));
  const pageNo = Math.floor(state.offset / perPage) + 1, pages = total == null ? null : Math.max(1, Math.ceil(total / perPage));
  const go = (n) => { n = Math.max(1, pages ? Math.min(pages, n) : n); state.offset = (n - 1) * perPage; navigate("gallery"); };
  const hasNext = pages ? pageNo < pages : images.length >= perPage;
  const pager = () => {
    const jump = h("input", {type: "number", min: 1, max: pages || undefined, value: pageNo, class: "page-jump", "aria-label": "页码"});
    jump.onkeydown = (e) => { if (e.key === "Enter") go(parseInt(jump.value, 10) || 1); };
    const size = select(PER_PAGE_OPTIONS.map((n) => [String(n), "每页 " + n + " 张"]), String(perPage), {"aria-label": "每页张数"});
    size.onchange = () => { const first = state.offset; perPage = +size.value; try { localStorage.setItem("lota-per-page", size.value); } catch {}
      state.offset = Math.floor(first / perPage) * perPage; navigate("gallery"); };   // 换每页张数后，仍停在当前看到的第一张所在的页
    return h("div", {class: "panel tight rail pagination"}, h("span", {class: "small muted"},
      images.length ? "显示第 " + (state.offset + 1) + "–" + (state.offset + images.length) + " 张" + (total != null ? "，共 " + total + " 张" : "") : "没有结果"),
      h("div", {class: "actions"}, size,
        button("首页", () => go(1), "small", {disabled: pageNo <= 1}),
        button("上一页", () => go(pageNo - 1), "small", {disabled: pageNo <= 1}),
        jump, pages ? h("span", {class: "small"}, "/ " + pages) : "",
        button("跳转", () => go(parseInt(jump.value, 10) || 1), "small"),
        button("下一页", () => go(pageNo + 1), "small", {disabled: !hasNext}),
        button("末页", () => go(pages), "small", {disabled: !pages || pageNo >= pages})));
  };
  return h("div", {},
    page("原图与分拣", "按站点和检查点复核样本，选中后抽取到当前场景。", h("div", {class: "actions"},
      button("刷新", () => refresh("gallery")), button("扫描原图", () => toolDialog("catalog.scan"), "primary", {disabled: !project.active}))),
    h("div", {class: "metrics"}, stat("内容去重后", stats.total), stat("待复核", stats.review?.pending), stat("已排除（默认不显示）", stats.review?.rejected),
      stat("已抽取", stats.extracted), stat("来源路径", Object.values(stats.sources || {}).reduce((sum, x) => sum + x, 0))),
    panel(h("strong", {}, "选图步骤"),
      h("p", {}, "先运行自动分拣，再按类型复核并抽取图片。"),
      h("p", {class:"small muted"}, "点击编辑工作流，可添加检测指定目标和目录分流节点。")),
    panel(button("\u7c7b\u522b\u7f16\u8f91\u5668",()=>categoryEditor()),button("\u4ece\u7167\u7247\u7c7b\u578b\u62bd\u56fe",()=>toolDialog("curation.pick_type",{only_confirmed:true}),"",{title:"\u6309\u201c\u7167\u7247\u7c7b\u578b\u201d\u9875\u7684\u5f52\u7c7b\u7ed3\u679c\u628a\u67d0\u7c7b\u7167\u7247\u590d\u5236\u8fdb\u672c\u5b50\u9879\u76ee\uff0c\u7c7b\u522b\u4e00\u8d77\u5e26\u8fc7\u6765\uff0c\u4e0d\u7528\u91cd\u65b0\u5206\u62e3"}),button("按照片类型补类别",()=>toolDialog("curation.backfill_types",{dry_run:true}),"",{title:"给本子项目已有的图按“照片类型”页的结果补上类别"}),button("\u786e\u8ba4\u6240\u9009\u56fe\u7247\u7c7b\u522b",()=>toolDialog("curation.confirm",{image_ids:[...selected(project)],category:state.category||""})),
 button("\u8bad\u7ec3\u7167\u7247\u5206\u7c7b\u5668",()=>toolDialog("curation.train")),
 button("\u91cd\u65b0\u5f52\u7c7b\u6240\u9009\u56fe\u7247",()=>toolDialog("curation.reclassify",{image_ids:[...selected(project)]})),
 button("\u79fb\u9664\u6240\u9009\u56fe\u7247\u7684\u7c7b\u522b",()=>cleanupDialog(project,"unconfirm")),
 button("\u6392\u9664\u6240\u9009\uff08\u53ef\u6062\u590d\uff09",()=>cleanupDialog(project,"reject")),
 button("\u6062\u590d\u6240\u9009\u4e3a\u5f85\u590d\u6838",()=>cleanupDialog(project,"restore")),
 button("\u5220\u9664\u6240\u9009\u56fe\u7247",()=>cleanupDialog(project,"delete"),"danger"),filter), selection, images.length ? pager() : "",
    images.length ? h("div", {class: "gallery"}, images.map((photo) => imageCard(project, photo))) :
      empty(project.config.sources.length ? "当前筛选范围没有图片。可扫描原图或清除筛选。" : "在场景配置中添加图片来源，保存后扫描原图。"),
    pager());
}

// 大图查看器：先秒开 1800px 预览，后台换成原图；滚轮缩放、拖动平移、双击 适应/100%；
// ← → 切换，X 排除，Delete 删除；排除/删除后自动跳到下一张
function previewDialog(project, photo) {
  if (dialog._viewerCleanup) dialog._viewerCleanup();  // 从“近重复”里再打开时，先清掉上一个查看器
  let list = (state.images || []).slice();
  let idx = list.findIndex((x) => x.image_id === photo.image_id);
  if (idx < 0) { list = [photo]; idx = 0; }
  let changed = false, view = {s: 1, x: 0, y: 0, w: 1, h: 1}, token = 0;
  const img = h("img", {class: "pv-img", alt: "", draggable: false});
  const stage = h("div", {class: "pv-stage"}, img);
  const info = h("span", {class: "small"}), zoomText = h("span", {class: "small muted"});
  const flagsBox = h("div", {class: "actions"}), nearResult = h("div"), detailBox = h("div");
  const pick = h("input", {type: "checkbox"});
  const withSource = h("input", {type: "checkbox"});
  const apply = () => { img.style.transform = `translate(${view.x}px,${view.y}px) scale(${view.s})`; zoomText.textContent = Math.round(view.s * 100) + "%"; };
  const fit = () => {
    const W = stage.clientWidth, H = stage.clientHeight;
    view.s = Math.min(W / view.w, H / view.h); view.x = (W - view.w * view.s) / 2; view.y = (H - view.h * view.s) / 2; apply();
  };
  const actual = (cx = stage.clientWidth / 2, cy = stage.clientHeight / 2) => zoomAt(1 / view.s, cx, cy);
  function zoomAt(f, cx, cy) {
    const ns = Math.min(8, Math.max(0.03, view.s * f)); f = ns / view.s;
    view.x = cx - (cx - view.x) * f; view.y = cy - (cy - view.y) * f; view.s = ns; apply();
  }
  stage.addEventListener("wheel", (e) => { e.preventDefault(); const r = stage.getBoundingClientRect(); zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top); }, {passive: false});
  stage.addEventListener("pointerdown", (e) => {
    stage.setPointerCapture(e.pointerId); const sx = e.clientX, sy = e.clientY, ox = view.x, oy = view.y; stage.classList.add("dragging");
    stage.onpointermove = (m) => { view.x = ox + m.clientX - sx; view.y = oy + m.clientY - sy; apply(); };
    stage.onpointerup = () => { stage.onpointermove = null; stage.classList.remove("dragging"); };
  });
  stage.addEventListener("dblclick", (e) => { const r = stage.getBoundingClientRect(); Math.abs(view.s - 1) < 0.01 ? fit() : actual(e.clientX - r.left, e.clientY - r.top); });

  async function show() {
    const p = list[idx], my = ++token;
    dialog.querySelector("#dialog-title").textContent = `${fileName(p)}（${idx + 1} / ${list.length}）`;
    pick.checked = selected(project).has(p.image_id);
    flagsBox.replaceChildren(...[].concat(flags(p)), h("span", {class: "small muted"}, [p.site_id, p.checkpoint].filter(Boolean).join(" · ")));
    nearResult.replaceChildren();
    detailBox.replaceChildren(h("details", {}, h("summary", {}, "来源与画质记录"), code({source: p.source_path, size: [p.width, p.height],
      quality: p.quality, aliases: p.aliases, note: p.review_note})));
    info.textContent = "加载预览…"; img.style.opacity = ".35";
    try {  // 1) 快速预览
      const b = await request(previewPath(project, p) + "?size=1800", "GET", undefined, "blob");
      if (my !== token) return;
      await setSrc(b, true);
      info.textContent = `预览 · 正在加载原图…`;
    } catch { info.textContent = "预览不可用"; }
    try {  // 2) 原图
      const b = await request(pathFor(project) + "/images/" + encodeURIComponent(p.image_id) + "/original", "GET", undefined, "blob");
      if (my !== token) return;
      await setSrc(b, false);
      info.textContent = `原图 ${view.w} × ${view.h} · ${(b.size / 1048576).toFixed(1)} MB`;
    } catch { if (my === token) info.textContent += "（原图加载失败，显示的是预览）"; }
  }
  function setSrc(blob, first) {
    return new Promise((resolve) => {
      const url = URL.createObjectURL(blob), probe = new Image();
      probe.onload = () => {
        const ow = view.w;
        img.src = url; img.style.opacity = "1";
        view.w = probe.naturalWidth; view.h = probe.naturalHeight;
        if (first) fit(); else { view.s *= ow / view.w; apply(); }  // 换原图时保持当前视野
        setTimeout(() => URL.revokeObjectURL(url), 2000); resolve();
      };
      probe.onerror = () => { URL.revokeObjectURL(url); resolve(); };
      probe.src = url;
    });
  }
  const go = (d) => { if (!list.length) return; idx = (idx + d + list.length) % list.length; show(); };
  const after = () => { if (!list.length) { dialog.close(); return; } if (idx >= list.length) idx = 0; show(); };
  let busy = false;
  async function run(tool, args, mutates = true) {
    if (busy) throw Error("上一个操作还没完成");
    busy = true;
    try {
      const job = await queueTool(tool, args, project, false);
      const done = await waitJob(project, job, 40);
      if (!done) throw Error("任务还在排队/运行，稍后到“任务记录”查看");
      if (mutates) changed = true;
      return done.outputs?.result || {};
    } finally { busy = false; }
  }
  const exclude = asyncClick(async () => {
    const p = list[idx];
    await run("catalog.reject", {image_ids: [p.image_id], decision: "rejected"});
    p.status = "rejected"; notifyUser("已排除：" + fileName(p)); go(1);
  });
  const restore = asyncClick(async () => {
    const p = list[idx];
    await run("catalog.reject", {image_ids: [p.image_id], decision: "pending"});
    p.status = "pending"; notifyUser("已恢复为待复核"); show();
  });
  const remove = asyncClick(async () => {
    const p = list[idx];
    if (!confirm(`删除这张照片？\n${fileName(p)}\n\n` + (withSource.checked ? "⚠️ 服务器上的原图文件也会被删掉，不可恢复！" : "（只从本场景删除，原图文件保留）"))) return;
    const r = await run("catalog.delete", {image_ids: [p.image_id], delete_source: withSource.checked});
    selected(project).delete(p.image_id); saveSelection();
    list.splice(idx, 1); notifyUser("已删除" + (r.deleted_sources?.length ? `，连同 ${r.deleted_sources.length} 个原图文件` : "")); after();
  });
  pick.onchange = () => { changeSelection(list[idx], pick.checked, project); };
  const keys = (e) => {
    if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName) && e.target.type !== "checkbox") return;
    if (e.key === "ArrowRight") { e.preventDefault(); go(1); } else if (e.key === "ArrowLeft") { e.preventDefault(); go(-1); }
    else if (e.key === "x" || e.key === "X") exclude(); else if (e.key === "Delete") remove();
    else if (e.key === "f" || e.key === "F") fit(); else if (e.key === "1") actual();
  };
  openDialog("", h("div", {class: "pv"},
    h("div", {class: "rail"}, info, zoomText),
    stage,
    h("div", {class: "pv-bar"},
      h("div", {class: "actions"},
        button("‹ 上一张", () => go(-1), "small"), button("下一张 ›", () => go(1), "small"),
        button("适应窗口 (F)", fit, "small"), button("100% (1)", () => actual(), "small"),
        h("label", {class: "photo-select"}, pick, "选取")),
      h("div", {class: "actions"},
        button("复核", () => reviewDialog(project, list[idx]), "small"),
        button("查找近重复", asyncClick(async () => {
          const r = await run("catalog.near", {image_id: list[idx].image_id}, false);
          const m = r.items || [];
          nearResult.replaceChildren(h("div", {class: "actions"}, m.length ? m.map((it) => button(fileName(it) + " · 距离 " + it.distance, () => previewDialog(project, it), "small"))
            : h("span", {class: "small muted"}, "没有近重复候选")));
        }), "small", {disabled: !project.active}),
        button("恢复待复核", restore, "small"),
        button("排除这张 (X)", exclude, "small"),
        h("label", {class: "photo-select", title: "勾选后删除时连服务器上的原图文件一起删（不可恢复）"}, withSource, "连原图文件"),
        button("删除这张 (Del)", remove, "small danger"))),
    flagsBox, nearResult, detailBox,
    h("p", {class: "small muted"}, "滚轮缩放（以鼠标位置为中心）· 按住拖动 · 双击切换 适应/100% · ← → 上一张/下一张 · X 排除并跳到下一张 · Delete 删除")), true);
  dialog.classList.add("viewer");
  const cleanup = () => {
    dialog.classList.remove("viewer"); dialog.removeEventListener("keydown", keys);
    dialog.removeEventListener("close", onClose); dialog._viewerCleanup = null;
    if (changed && state.tab === "gallery") refresh("gallery");
  };
  const onClose = () => cleanup();
  dialog._viewerCleanup = cleanup;
  dialog.addEventListener("keydown", keys);
  dialog.addEventListener("close", onClose);
  requestAnimationFrame(show);
}

function reviewDialog(project, photo) {
  const decision = select([["pending", "待复核"], ["accepted", "已确认"], ["rejected", "已排除"]], photo.status || "pending");
  const checkpoint = textInput(photo.checkpoint || "");
  const site = textInput(photo.site_id || "");
  const note = lines(photo.review_note || "");
  const form = formContent(h("div", {class: "form-grid"}, field("复核结论", decision), field("站点", site),
    field("检查点", checkpoint), field("备注", note, "", true)), "提交复核", async () => {
    const job = await queueTool("catalog.review", {
      image_id: photo.image_id, decision: decision.value, checkpoint: checkpoint.value.trim() || null,
      site_id: site.value.trim() || null, note: note.value.trim() || null,
    }, project);
    dialog.close();
    const result = await waitJob(project, job);
    if (result && project.id === state.project?.id && state.tab === "gallery") refresh("gallery");
  });
  openDialog("复核 " + fileName(photo), form);
}

// 每个参数的中文说明（键：工具.参数 或 参数）；没写的就不显示
const FIELD_HELP = {
  "image_ids": "在图库里勾选的图片，这里只显示张数",
  "curation.confirm.category": "把所选照片人工确认为这个类别；分类器只从人工确认过的照片学习",
  "curation.train.version": "给这次训练出的分类器起个名字，已自动填好（日期时间），一般不用改",
  "curation.train.model_dir": "把照片变成特征向量的视觉模型（SigLIP2），服务器上已有，选默认即可",
  "curation.reclassify.version": "用哪个已训练好的分类器来归类，默认最新的",
  "curation.reclassify.min_confidence": "把握不到这个分数的照片记为“未知”，留给人工；0.7 是稳妥值，调低归得多但错得也多",
  "sorting.classify.hints_path": "可选：以前的分类结果文件，留空即可",
  "sorting.classify.model_dir": "可选：留空就用当前生效的照片分类器",
  annotation_task: "同一场景有多套标注任务时选用哪一套；只有一套时不显示", limit: "最多处理多少张", seed: "随机种子：相同种子每次抽到同样的图，换数字就换一批",
  confidence: "模型把握不到这个分数的框不要；0.25 适合预标注（多给框让人删），0.5 适合正式判定",
  device: "0 = 用显卡（快），cpu = 用处理器（慢）", epochs: "训练轮数，60 左右；数据少时加 patience 提前停",
  imgsz: "训练/推理时把图缩放到的边长，640 是常用值", batch: "每批几张，显存 8G 用 8", workers: "读图进程数，2 即可",
  val_fraction: "拿多少比例的图做验证（0.15 = 15%）", test_fraction: "拿多少比例的图做最终测试，可以是 0",
  dataset_version: "已发布的数据集版本名", model_version: "给新模型起名，如 demo-y8m-v2", selector: "模型版本名，或 production 这样的别名",
  weights: "初始权重 .pt 文件（在权重目录里）", alias: "发布别名，通常用 production", split: "在哪个子集上评估：val 验证集 / test 测试集",
};
const helpFor = (id, key) => FIELD_HELP[id + "." + key] || FIELD_HELP[key] || "";
const stamp = () => { const d = new Date(), z = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}${z(d.getMonth() + 1)}${z(d.getDate())}-${z(d.getHours())}${z(d.getMinutes())}`; };

async function toolDialog(id, preset = {}) {
  const tool = state.tools.find(x => x.id === id);
  const project = state.project, config = project.config;
  const controls = {}, notes = [];
  // 工具特有的选项
  let extra = {};
  if (/^labels\.(push|pull)$/.test(id) && !config.label_studio) {
    openDialog(tool.title, h("div", {},
      h("p", {}, "当前场景「" + config.name + "」还没连接 Label Studio，所以没法提交/回收标注。"),
      h("p", {class: "small muted"}, "点下面的按钮会自动在 Label Studio（8081）里新建一个项目（标签就是本场景的类别：" + config.classes.join("、") +
        "），挂好服务器图片目录，并把连接存进场景配置。需要服务器引擎目录的 .env 里已经填了 LABEL_STUDIO_TOKEN。"),
      h("div", {class: "actions"}, button("一键连接 Label Studio", asyncClick(async () => {
        const job = await queueTool("labels.ls_setup", {}, project);
        const done = await waitJob(project, job, 40);
        if (!done) { notifyUser("还在连接中，稍后到“任务记录”查看"); return; }
        dialog.close(); await initialize(project.id);
        notifyUser("已连接 Label Studio 项目 #" + (done.outputs?.result?.project_id ?? ""));
        toolDialog(id, preset);
      }), "primary"))));
    return;
  }
  if (id === "curation.confirm") {
    const enabled = Object.keys(config.categories || {}).filter(k => config.categories[k].enabled);
    // 本场景的类别在前，44 个标准照片类型在后（选了标准类型，提交时自动加进场景）
    const std = await fetch("/static/standard_categories.json").then(r => r.json()).catch(() => ({}));
    const options = [...enabled.map(k => [k, categoryLabel(k)]),
      ...Object.entries(std).filter(([k]) => !enabled.includes(k)).map(([k, c]) => [k, c.name + " / " + c.name_en + "（标准类型）"])];
    if (!enabled.length) notes.push(h("p", {class: "small muted"}, "本场景还没有自己的照片类别，下面列的是标准照片类型；选一个提交时会自动加进本场景。也可以用“类别编辑器”自定义。"));
    extra.category = select(options, preset.category && options.some(o => o[0] === preset.category) ? preset.category : options[0]?.[0]);
  }
  if (id === "curation.train" || id === "curation.reclassify") {
    const info = await request(pathFor(project) + "/classifiers");
    const total = Object.values(info.confirmed).reduce((a, b) => a + b, 0);
    notes.push(h("p", {class: "small muted"}, "人工已确认 " + total + " 张：" +
      (Object.entries(info.confirmed).map(([k, n]) => categoryLabel(k) + " " + n).join("，") || "无") +
      (id === "curation.train" ? "。训练至少要 2 个类别、每类最好 ≥5 张且来自不同站点。" : "")));
    if (id === "curation.train" && (total < 4 || Object.keys(info.confirmed).length < 2)) {
      openDialog(tool.title, h("div", {}, ...notes,
        h("p", {class: "error"}, "现在还不能训练：已确认的照片不够。"),
        h("ol", {}, h("li", {}, "在图库勾选几张同一类型的照片（如都是“大门”）"),
          h("li", {}, "点“确认所选图片类别”，选对应类别"),
          h("li", {}, "再对另一个类型重复一次；至少 2 个类别、每类 5 张以上，再来训练"))));
      return;
    }
    if (id === "curation.train") {
      const fm = (await request("/api/feature_models")).models;
      extra.version = textInput("cls-" + stamp());
      extra.model_dir = select(fm.length ? fm.map(m => [m.path, m.name + "（" + m.type + "）"]) : [["", "（服务器上没找到 SigLIP 模型）"]], fm[0]?.path || "");
    } else {
      if (!info.classifiers.length) {
        openDialog(tool.title, h("div", {}, ...notes, h("p", {}, "还没有训练好的照片分类器。先点“训练照片分类器”，训练完再来归类。")));
        return;
      }
      extra.version = select(info.classifiers.map(c => [c.version, c.version + " · " + c.classes.length + " 类" +
        (c.accuracy != null ? " · 验证准确率 " + (c.accuracy * 100).toFixed(0) + "%" : "")]), info.classifiers[0].version);
    }
  }
  if (id === "labels.class_tab") {   // 类别从当前标注任务（没选任务就用场景）的类别里选
    const def = state.annotationTask ? (config.annotation_tasks || {})[state.annotationTask] : null;
    const names = (def?.classes || config.classes || []);
    extra.class_name = select(names.map(c => [c, c]), preset.class_name || names[0] || "");
    notes.push(h("p", {class: "small muted"}, "会把当前标注里含这个类别的图（排除掉的不算）集中到 Label Studio 的“LOTA·重查 <类别>”标签页。数据集版本留空 = 全部收回来的标注；填了只看这个数据集里的图。改完一张点 Update，全部看完后点“回收标注”，再打包新数据集。"));
  }
  if (TOOL_PITFALLS[id]) notes.push(pitfall(TOOL_PITFALLS[id]));
  const tasks = Object.keys(config.annotation_tasks || {});
  // 和新版工作流共用同一套参数定义：中文名、说明、下拉选项、推荐默认值（/api/nodes）
  const catalog = await nodeCatalog();
  const node = catalog.nodes[id] || {};
  if (node.desc) notes.unshift(h("p", {class: "small muted"}, node.desc.replace(/\*\*/g, "")));
  const fields = Object.entries(tool.schema.properties || {}).filter(([key]) => key !== "annotation_task" || tasks.length).map(([key, spec]) => {
    const p = (node.params || {})[key];
    let value = preset[key] ?? p?.default ?? spec.default ?? (key === "image_ids" ? [...selected()] : "");
    if (Array.isArray(value) && key !== "image_ids" && p && !p.json) value = value.join(",");
    let input;
    if (key === "image_ids") {
      input = h("input", {type: "text", readOnly: true, value: value.length + " 张"});
      input._value = value;
      if (!value.length) notes.push(h("p", {class: "error"}, "还没有勾选图片：先在图库里勾选要处理的照片。"));
      if (value.length > SELECT_ALL_MAX) notes.push(h("p", {class: "error"}, "已勾选 " + value.length + " 张，一次最多处理 " + SELECT_ALL_MAX + " 张：请先“清空”再分批选。"));
    } else if (extra[key]) input = extra[key];
    else if (key === "annotation_task") input = select(Object.keys(config.annotation_tasks || {}).map(x => [x, x]), value);
    else if (p?.kind === "combo") input = select(p.values.map(v => [v, v === "" ? "（不填）" : v]), value);
    else if (p?.kind === "weights") input = select(catalog.weights.map(w => [w, w.split("/").pop()]), value || catalog.weights[0]);
    else if (p?.kind === "model") input = select(catalog.models.length ? catalog.models : [["production", "production（还没有模型）"]], value || "production");
    else if (p?.kind === "phototype") input = select([["", "（不限）"], ...catalog.phototypes], value || "");
    else if (p?.kind === "toggle" || spec.type === "boolean") input = h("input", {type: "checkbox", checked: !!value});
    else if (p?.kind === "number") input = h("input", {type: "number", value: value ?? "", min: p.min, max: p.max, step: p.step || "any"});
    else input = spec.enum ? select(spec.enum.map(x => [x, x]), value) :
      (spec.type === "array" || spec.type === "object") && !p ? lines(JSON.stringify(value || (spec.type === "array" ? [] : {}), null, 2)) :
      textInput(value ?? "");
    controls[key] = {input, spec, p};
    return field(p?.label || fieldLabels[key] || key, input, p?.help || helpFor(id, key));
  });
  openDialog(tool.title, formContent(h("div", {}, ...notes, h("div", {class: "form-grid"}, ...fields)), "提交任务", async () => {
    const args = {};
    for (const [key, {input, spec, p}] of Object.entries(controls)) {
      if (input._value) args[key] = input._value;
      else if (input.type === "checkbox") args[key] = input.checked;
      else if (input.value !== "") args[key] = (p?.array || (spec.type === "array" && p)) ? input.value.replace(/，/g, ",").split(",").map(x => x.trim()).filter(Boolean) :
        spec.type === "array" || spec.type === "object" || p?.json ? JSON.parse(input.value) :
        spec.type === "integer" || spec.type === "number" || p?.kind === "number" ? Number(input.value) : input.value;
    }
    // 不跳到“任务记录”：留在当前页，后台跟踪，完成后提示并刷新当前页
    const tab = state.tab;
    const job = await queueTool(id, args, project, false);
    dialog.close();
    toastWithAction("已提交「" + tool.title + "」，完成后会提示", "查看进度", () => navigate("jobs"));
    trackJob(project, job, tool.title, (current) => {
      if (id === "curation.confirm") { selected(project).clear(); saveSelection(project); }   // 确认完清空勾选，方便选下一批
      if (id === "curation.backfill_types") backfillReport(project, current?.outputs?.result, args);
      if (project.id === state.project?.id && state.tab === tab) refresh(tab);
    });
  }), true);
}

// 添加检测类别：只在末尾追加，类别代码用小写字母、数字、下划线（Label Studio 里写成 “grounding bar” 也能自动对上 grounding_bar）
function addClassDialog(project = state.project) {
  const code = textInput("", {placeholder: "例如 grounding_bar"});
  openDialog("添加类别", formContent(h("div", {},
    h("p", {}, "现有类别：" + (project.config.classes || []).join("、")),
    field("新类别代码", code, "小写字母开头，只用小写字母、数字、下划线；Label Studio 里的标签写成 “grounding bar” 也能自动对应到 grounding_bar"),
    h("p", {class: "small muted"}, "加了以后：①以前的标注没检查过新类别，要在“标注系统”里“送回复核”；②当前 Label Studio 项目里没有这个标签的话，页面会提示新建一个。"),
    pitfall(["加类别后直接训练会把模型教坏：旧图里有新目标却没框，模型会学成“这不是目标”。一定先把旧标注“送回复核”补查新类别。",
      "补查旧图时，先用少量新类别标注训一个初版模型，再用它给旧图预画新类别的框，比人工从头找快得多。",
      "类别只能在末尾追加，不要删、不要改名，否则已有标注和模型的类别编号会错位。"])),
    "添加", async () => {
      const v = code.value.trim().toLowerCase().replace(/[\s-]+/g, "_");
      if (!/^[a-z0-9][a-z0-9_.-]{0,63}$/.test(v)) throw Error("类别代码只能用小写字母、数字、下划线、点、短横线");
      await saveProjectConfig(project, (config) => {
        if (config.classes.includes(v)) throw Error("已经有这个类别：" + v);
        config.classes = [...config.classes, v];
      });
      dialog.close(); await initialize(project.id); notifyUser("已添加类别 " + v);
    }), true);
}

// “按照片类型补类别”的结果：试运行时先给统计，确认后再真正写入
function backfillReport(project, r, args) {
  if (!r) return;
  const rows = Object.entries(r.by_type || {}).map(([name, n]) => h("tr", {}, h("td", {}, name), h("td", {}, String(n.confirmed)), h("td", {}, String(n.predicted))));
  const skipped = Object.entries(r.skipped || {}).map(([k, n]) => k + " " + n).join("，");
  openDialog("按照片类型补类别" + (r.dry_run ? "（试运行）" : ""), h("div", {},
    h("p", {}, "子项目共 " + r.images + " 张，对上“照片类型”页的 " + r.matched + " 张：" +
      (r.dry_run ? "可补为已确认 " : "已补为已确认 ") + r.confirmed + " 张，" + (r.dry_run ? "可归类待复核 " : "已归类待复核 ") + r.predicted + " 张。"),
    rows.length ? h("table", {class: "table"}, h("thead", {}, h("tr", {}, h("th", {}, "类型"), h("th", {}, "已确认"), h("th", {}, "待复核"))), h("tbody", {}, ...rows)) :
      h("p", {class: "muted"}, "没有可补的图。"),
    skipped ? h("p", {class: "small muted"}, "跳过：" + skipped) : "",
    r.picked_missing ? h("p", {class: "small muted"}, "以前抽过的原图里有 " + r.picked_missing + " 张已经找不到（删了或移走了），没法对上。") : "",
    r.dry_run && (r.confirmed || r.predicted) ? h("div", {class: "actions"}, button("确认写入", asyncClick(async () => {
      const job = await queueTool("curation.backfill_types", {...args, dry_run: false}, project, false);
      dialog.close();
      trackJob(project, job, "按照片类型补类别", (done) => { backfillReport(project, done?.outputs?.result, {...args, dry_run: false}); if (state.tab === "gallery") refresh("gallery"); });
    }), "primary")) : ""));
}

// 关键操作点的避坑提示
function pitfall(items, title = "⚠️ 避坑") {
  return h("div", {class: "panel callout pitfall"}, h("strong", {}, title), h("ul", {}, ...items.map((t) => h("li", {}, t))));
}
const TOOL_PITFALLS = {
  "labels.rereview": ["整批确认（Create Annotations From Predictions）= 不看就认可：只用在“可整批确认”这一批；“要看”那批（含随机抽查的）一定逐张看。",
    "模型预画的框最容易“顺手认可”：框歪了、漏了也照样提交，错误会一轮轮被模型学进去。",
    "每张图要框全所有类别再选 Targets reviewed；图里确实没有目标才选 No target。"],
  "labels.push_prelabel": ["预画的框只是建议：删错框、补漏框、调边界后再选 Targets reviewed，别看到有框就直接提交。",
    "每张图要框全所有类别，不能只框模型画出来的那几种。"],
  "curation.find_by_model": ["只挑“模型拿不准”的图，数据会越来越偏（模型自信地错的图永远挑不到）：挑图策略用 mixed，或每轮掺一些随机的。",
    "“每个文件夹最多几张”设 3 左右，避免一堆同一站点、几乎一样的照片。"],
  "dataset.publish": ["还没固定考试集的话，每一版测试集都不一样，成绩不能直接比；数据集页可以「📌 固定为考试集」。",
    "负样本（No target 图）太少，模型容易误报；保持 10% 左右。"],
  "curation.train": ["照片分类器只从人工确认过的照片学：每类至少 5 张、最好来自不同站点。"],
};
function toastWithAction(text, label, action, failure = false) {
  const item = h("div", {class: "toast has-action" + (failure ? " error" : "")}, h("span", {}, text),
    h("button", {type: "button", class: "toast-action", onclick: () => { item.remove(); action(); }}, label));
  $("#notifications").append(item);
  setTimeout(() => item.remove(), failure ? 10000 : 4500);
}

// 后台轮询任务状态（间隔逐步拉长到 5 秒），成功调 onDone，失败给出可点的提示
async function trackJob(project, job, title, onDone) {
  if (!job?.id) { onDone?.(job); return; }
  let delay = 700, errors = 0;
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, delay));
    delay = Math.min(delay * 1.4, 5000);
    let current;
    try { current = await request(pathFor(project) + "/jobs/" + encodeURIComponent(job.id)); errors = 0; }
    catch { if (++errors >= 10) return; continue; }
    if (current.status === "succeeded") { notifyUser("✓「" + title + "」已完成"); onDone?.(current); return; }
    if (["failed", "interrupted", "cancelled"].includes(current.status)) {
      toastWithAction("「" + title + "」" + (statusLabels[current.status] || "失败") + (current.error ? "：" + current.error : ""),
        "查看任务记录", () => navigate("jobs"), true);
      return;
    }
  }
}
// 收不进来的标注：按原因分组列出来，看图（带框，斜框按角度画）、看怎么改、一键打开 Label Studio 任务；斜框可一键转正
async function reviewItemsPanel(project,runAndRefresh){
  const items=await request(pathFor(project)+"/hub/review-items").catch(()=>[]);
  if(!items.length)return "";
  const kinds={rotated:"框是斜的",class:"类别名对不上",coverage:"没选确认选项",conflict:"标注不一致",geometry:"框的位置/大小有问题",unsure:"拿不准",stale:"加类别前的旧标注",other:"其他"};
  const counts={};for(const it of items)counts[it.kind]=(counts[it.kind]||0)+1;
  const picked=new Set();let filter=Object.keys(counts)[0],pageNo=0;
  const grid=h("div",{class:"gallery"}),bar=h("div",{class:"actions"}),tabs=h("div",{class:"actions"}),pager=h("div",{class:"panel tight rail pagination"});
  const media=(it)=>{
    const box=h("div",{class:"fix-media"},h("span",{class:"small muted"},"加载中…"));
    request(previewPath(project,it),"GET",undefined,"blob").then((blob)=>{
      const url=URL.createObjectURL(blob),img=h("img",{alt:it.image_id.slice(0,12)});
      img.addEventListener("load",()=>URL.revokeObjectURL(url),{once:true});img.src=url;
      box.replaceChildren(img,...it.boxes.map((b)=>h("div",{class:"fix-box"+(b.rotation?" rotated":""),title:b.label+(b.rotation?" · 斜 "+b.rotation.toFixed(1)+"°":""),
        style:`left:${b.x}%;top:${b.y}%;width:${b.width}%;height:${b.height}%;transform:rotate(${b.rotation}deg)`},h("i",{},b.label))));
    }).catch(()=>box.replaceChildren(h("span",{},"预览不可用")));
    return box;
  };
  // 一组可能上千张（加了新类别后旧标注全进“加类别前的旧标注”）：分页画，勾选只改这一张和按钮条，不整组重画、不重新下载预览
  const PAGE=REVIEW_PAGE_SIZE;
  const card=(it)=>{
    const art=h("article",{class:"photo"+(picked.has(it.image_id)?" is-selected":"")});
    const check=h("input",{type:"checkbox",checked:picked.has(it.image_id),onchange:(e)=>{
      e.target.checked?picked.add(it.image_id):picked.delete(it.image_id);art.classList.toggle("is-selected",e.target.checked);drawBar();}});
    art.append(media(it),
      h("div",{class:"photo-body"},h("strong",{class:"photo-name",title:it.image_id},it.image_id.slice(0,12)),
        h("div",{class:"actions"},pill(it.reason,it.kind==="stale"?"":"warn"),it.max_rotation?pill("斜 "+it.max_rotation.toFixed(1)+"°",it.max_rotation>20?"bad":"warn"):""),
        h("p",{class:"small muted"},it.fix),
        h("div",{class:"rail"},h("label",{class:"photo-select"},check,"选取"),
          ...it.links.filter((l)=>l.url).map((l)=>h("a",{href:l.url,target:"_blank",rel:"noopener",class:"small"},"LS #"+l.task+" ↗")))));
    return art;
  };
  const drawGrid=()=>{
    const shown=items.filter((it)=>it.kind===filter),pages=Math.max(1,Math.ceil(shown.length/PAGE));
    pageNo=Math.max(0,Math.min(pageNo,pages-1));
    const part=shown.slice(pageNo*PAGE,(pageNo+1)*PAGE);
    grid.replaceChildren(...part.map(card));
    const go=(n)=>{pageNo=n;drawGrid();grid.scrollIntoView({block:"start",behavior:"smooth"});};
    const jump=h("input",{type:"number",min:1,max:pages,value:pageNo+1,class:"page-jump","aria-label":"页码"});
    jump.onkeydown=(e)=>{if(e.key==="Enter")go((parseInt(jump.value,10)||1)-1);};
    pager.hidden=pages<=1;
    pager.replaceChildren(h("span",{class:"small muted"},"第 "+(pageNo*PAGE+1)+"–"+(pageNo*PAGE+part.length)+" 张，共 "+shown.length+" 张（每页 "+PAGE+" 张）"),
      h("div",{class:"actions"},
        button("首页",()=>go(0),"small",{disabled:pageNo<=0}),
        button("上一页",()=>go(pageNo-1),"small",{disabled:pageNo<=0}),
        jump,h("span",{class:"small"},"/ "+pages),
        button("下一页",()=>go(pageNo+1),"small",{disabled:pageNo>=pages-1}),
        button("末页",()=>go(pages-1),"small",{disabled:pageNo>=pages-1})));
  };
  const drawTabs=()=>tabs.replaceChildren(...Object.entries(counts).map(([k,n])=>button(kinds[k]+" "+n,()=>{filter=k;picked.clear();pageNo=0;draw();},k===filter?"small primary":"small")));
  const drawBar=()=>{
    const shown=items.filter((it)=>it.kind===filter),page=shown.slice(pageNo*PAGE,(pageNo+1)*PAGE).map((it)=>it.image_id);
    const ids=[...picked],all=shown.map((it)=>it.image_id),use=ids.length?ids:all,label=ids.length?"所选 "+ids.length+" 张":"这一组 "+all.length+" 张";
    const lsTab=async(ev)=>{   // 后台给任务打标记（几百个要一两分钟），按钮上显示进度；完了再打开 Label Studio
      const btn=ev?.currentTarget,kind=filter,url=pathFor(project)+"/hub/review-tab";
      const w=window.open("about:blank","_blank");   // 先开窗口再填地址，免得被浏览器当弹窗拦掉
      if(w)w.document.write("<p style='font:15px sans-serif;padding:24px'>正在准备 Label Studio 标签页，几百个任务要一两分钟，请稍候…</p>");
      const old=btn?.textContent;if(btn)btn.disabled=true;
      try{
        let j=await request(url,"POST",{kind,annotation_task:state.annotationTask||""});
        while(j.running){
          if(btn)btn.textContent=j.total?`准备中 ${j.done}/${j.total}…`:"准备中…";
          await new Promise((r)=>setTimeout(r,1500));
          j=await request(url+"?kind="+encodeURIComponent(kind));
        }
        if(j.error)throw new Error(j.error);
        notifyUser(j.result.message);
        if(w&&j.result.url)w.location=j.result.url;else{if(w)w.close();if(j.result.url)window.open(j.result.url,"_blank");}
      }catch(e){if(w)w.close();notifyUser(e.message,true);}
      finally{if(btn){btn.disabled=false;btn.textContent=old;}}
    };
    bar.replaceChildren(
      button("在 Label Studio 里只看这一组 ↗",lsTab,"primary"),
      page.length<all.length?button(page.every((i)=>picked.has(i))?"取消本页":"选中本页",()=>{const on=!page.every((i)=>picked.has(i));page.forEach((i)=>on?picked.add(i):picked.delete(i));drawGrid();drawBar();},"small"):"",
      button(picked.size===shown.length?"取消全选":"全选这一组（"+all.length+" 张）",()=>{if(picked.size===shown.length)picked.clear();else all.forEach((i)=>picked.add(i));drawGrid();drawBar();},"small"),
      filter==="rotated"?button("斜框转正（"+label+"）",runAndRefresh("labels.straighten",{image_ids:use},"斜框转正"),"primary"):"",
      filter==="coverage"?button("批量补确认（"+label+"）",(ev)=>{
        const fixable=["Confirm all target classes have been reviewed","Confirm the single image category"];
        const n=shown.filter((it)=>use.includes(it.image_id)&&fixable.includes(it.raw_reason)).length;
        if(!n){notifyUser("这里没有“画了框、忘选确认选项”的图；没画框或选了 No target 的要在 Label Studio 里逐个判断",true);return;}
        if(!confirm("给 "+n+" 张“画了框、但没选确认选项”的图统一补上确认选项（Targets reviewed），然后回收进引擎。\n\n"+
          "这会跳过逐张检查：如果其中有框没画全的图，漏掉的目标会被当成“不是目标”进训练集。\n只在你确定当时都画全了时使用。继续？"))return;
        return runAndRefresh("labels.confirm_reviewed",{image_ids:use},"批量补确认")(ev);
      },"",{title:"只补“框画了、确认选项没选”的；没画框、或画了框却选 No target 的不动"}):"",
      filter==="stale"||filter==="class"||filter==="coverage"?button("送回 Label Studio 复核",()=>toolDialog("labels.rereview"),filter==="stale"?"primary":""):"",
      button(ids.length?"排除所选 "+ids.length+" 张（质量不行）":"排除所选（先勾选图）",(ev)=>{   // 拍糊、拍错、无关的图混进来了
        if(!ids.length){notifyUser("先在下面勾选要排除的图（拍糊、拍错、和任务无关的）",true);return;}
        if(!confirm("排除这 "+ids.length+" 张图：\n· 标成“已排除”：不进数据集、不再送去标注、从这里消失；\n· 同时删掉它们在 Label Studio 里的任务（标注队列里不再出现）。\n\n照片本身不删，在图库里选中点“恢复所选为待复核”可以撤销（Label Studio 任务要重新提交）。继续？"))return;
        return runAndRefresh("labels.exclude",{image_ids:ids,delete_in_label_studio:true},"排除质量不行的图")(ev);
      },"danger",{title:"标成已排除（可恢复），并删掉 Label Studio 里的任务"}));
  };
  const draw=()=>{drawTabs();drawGrid();drawBar();};
  draw();
  return panel(h("strong",{},"收不进来的标注："+items.length+" 张"),
    h("p",{class:"small muted"},"在 Label Studio 提交了、但引擎没收进来（或要重新确认）的图。点上面的分组看每一类；“LS #…” 直接打开那个任务，改好提交后点“立即回收标注”，改好的会从这里消失。"),
    filter==="rotated"||counts.rotated?h("p",{class:"small muted"},"斜框转正：把斜框改成刚好包住它的水平框（直接改 Label Studio 里的标注，然后自动回收）。角度大于 45° 的不自动转，请在 Label Studio 里重画。"):"",
    counts.stale?h("p",{class:"small muted"},"“加类别前的旧标注”："+counts.stale+" 张是加新类别之前标的，没找过新类别，所以先不收。旧图里确定没有新类别 → 上面“旧标注认定不含新加的类别…”一次认定；可能有 → “送回 Label Studio 复核”补画。"):"",
    tabs,bar,grid,pager);
}
// 最近几次“提交所选图片”：新抽的照片类型、新加类别要标的图送进 Label Studio 后混在几千个旧任务里找不到，这里一键只看这一批
async function pushBatchesPanel(project){
  const batches=await request(pathFor(project)+"/hub/push-batches").catch(()=>[]);
  if(!batches.length)return "";
  const url=pathFor(project)+"/hub/batch-tab";
  const openTab=(b)=>async(ev)=>{   // 后台给任务打标记，按钮上显示进度；完了打开 Label Studio 的标签页
    const btn=ev?.currentTarget,old=btn?.textContent;
    const w=window.open("about:blank","_blank");   // 先开窗口再填地址，免得被浏览器当弹窗拦掉
    if(w)w.document.write("<p style='font:15px sans-serif;padding:24px'>正在准备 Label Studio 标签页，请稍候…</p>");
    if(btn)btn.disabled=true;
    try{
      let j=await request(url,"POST",{job_id:b.job_id,step:b.step,annotation_task:state.annotationTask||""});
      while(j.running){
        if(btn)btn.textContent=j.total?`准备中 ${j.done}/${j.total}…`:"准备中…";
        await new Promise((r)=>setTimeout(r,1500));
        j=await request(url);
      }
      if(j.error)throw new Error(j.error);
      notifyUser(j.result.message);
      if(w&&j.result.url)w.location=j.result.url;else{if(w)w.close();if(j.result.url)window.open(j.result.url,"_blank");}
    }catch(e){if(w)w.close();notifyUser(e.message,true);}
    finally{if(btn){btn.disabled=false;btn.textContent=old;}}
  };
  const when=(t)=>{const d=new Date(t*1000);return isNaN(d)?"":d.toLocaleString("zh-CN",{hour12:false});};
  return panel(h("strong",{},"最近提交的批次"),
    h("p",{class:"small muted"},"刚提交的图混在 Label Studio 几千个旧任务里不好找：点“在 Label Studio 里只看这一批”，会建一个“LOTA·最近提交的一批”标签页，只显示这一批（换一批再点就换成那一批）。"),
    ...batches.map((b,i)=>h("div",{class:"rail"},
      h("div",{class:"actions"},h("strong",{},when(b.created)),h("span",{},b.images+" 张"+(b.prelabel?"（带模型预测）":"")),
        b.pushed!=null?h("span",{class:"small muted"},"新送去 "+b.pushed+(b.existing?"，已在 Label Studio "+b.existing:"")):"",
        ...(b.categories||[]).map(([c,n])=>pill(c+" "+n,""))),
      button("在 Label Studio 里只看这一批 ↗",openTab(b),i===0?"small primary":"small"))));
}
// 从当前标注任务里排除了的图（质量不行）：看图、恢复
async function excludedImagesPanel(project,runAndRefresh){
  const items=await request(pathFor(project)+"/hub/excluded").catch(()=>[]);
  if(!items.length)return "";
  const open=()=>{
    const picked=new Set(),grid=h("div",{class:"gallery"}),pager=h("div",{class:"actions"}),PAGE=REVIEW_PAGE_SIZE,pages=Math.ceil(items.length/PAGE);let pageNo=0;
    const draw=()=>{
      pager.replaceChildren(...(pages>1?[button("上一页",()=>{pageNo--;draw();},"small",{disabled:pageNo<=0}),
        h("span",{class:"small"},"第 "+(pageNo+1)+" / "+pages+" 页（共 "+items.length+" 张）"),
        button("下一页",()=>{pageNo++;draw();},"small",{disabled:pageNo>=pages-1})]:[]));
      grid.replaceChildren(...items.slice(pageNo*PAGE,(pageNo+1)*PAGE).map((it)=>{
      const img=h("div",{class:"fix-media"},h("span",{class:"small muted"},"加载中…"));
      request(previewPath(project,it),"GET",undefined,"blob").then((blob)=>{const u=URL.createObjectURL(blob),el=h("img",{alt:""});
        el.addEventListener("load",()=>URL.revokeObjectURL(u),{once:true});el.src=u;img.replaceChildren(el);}).catch(()=>img.replaceChildren(h("span",{},"预览不可用")));
      const check=h("input",{type:"checkbox",checked:picked.has(it.image_id),onchange:(e)=>{e.target.checked?picked.add(it.image_id):picked.delete(it.image_id);}});
      return h("article",{class:"photo"},img,h("div",{class:"photo-body"},h("strong",{class:"photo-name",title:it.image_id},it.image_id.slice(0,12)),
        h("p",{class:"small muted"},(it.note||"")+(it.at?" · "+it.at:"")),h("label",{class:"photo-select"},check,"选取")));
      }));
    };
    draw();
    openDialog("已从标注中排除的图（"+items.length+" 张）",h("div",{},
      h("p",{class:"small muted"},"这些图不进这个标注任务的数据集、不再送去标注。恢复后，删掉了 Label Studio 任务的要重新“提交所选图片”。图库里的照片一直都在。"),
      h("div",{class:"actions"},button("恢复所选",(ev)=>{
        if(!picked.size){notifyUser("先勾选要恢复的图",true);return;}
        dialog.close();return runAndRefresh("labels.exclude",{image_ids:[...picked],restore:true},"恢复排除的图")(ev);},"primary")),grid,pager),true);
  };
  return panel(h("div",{class:"rail"},h("strong",{},"已从标注中排除："+items.length+" 张"),button("查看 / 恢复",open,"small")),
    h("p",{class:"small muted"},"在“收不进来的标注”里因为质量不行排除的图。"));
}
// 旧标注认定不含新加的类别：先预览（哪些旧标签表、少了哪些类别、多少张），确认后记下认定并回收
async function ackNewClassesDialog(project,withTask){
  const run=async(dryRun)=>{
    const job=await request(pathFor(project)+"/tools/labels.ack_new_classes","POST",withTask({dry_run:dryRun}));
    const done=await waitJob(project,job,120);
    if(!done)throw new Error("还在处理，稍后到任务记录里看结果");
    return done.outputs?.result||{};
  };
  const body=h("div",{},empty("正在找旧标签表…"));
  openDialog("旧标注认定不含新加的类别",body,true);
  let r;
  try{r=await run(true);}catch(e){body.replaceChildren(h("p",{class:"error"},e.message));return;}
  const todo=(r.old_schemas||[]).filter((o)=>!o.already);
  if(!todo.length){body.replaceChildren(h("p",{},(r.old_schemas||[]).length?"旧标签表都已经认定过了。":"没有旧标签表：所有标注都是按现在的标签标的。"));return;}
  const go=button("确认认定并回收",asyncClick(async()=>{
    if(!confirm("认定后，这些旧标注直接当作“图里没有新加的类别”进数据集。\n如果旧图里其实有这些类别，模型会学成“这不是目标”。确定？"))return;
    go.disabled=true;body.append(empty("正在认定并回收…"));
    try{const x=await run(false);notifyUser("已认定 "+(x.acknowledged||0)+" 套旧标签表"+(x.pull?"，回收通过 "+(x.pull.accepted||0)+" 张":""));dialog.close();refresh("labels");}
    catch(e){notifyUser(e.message,true);go.disabled=false;}
  }),"primary");
  body.replaceChildren(
    h("p",{},"现在的标签："+(r.classes||[]).join("、")),
    h("ul",{},...todo.map((o)=>h("li",{},"按旧标签（"+o.classes.join("、")+"）标的："+o.annotations+" 张已回收、Label Studio 里 "+o.label_studio_tasks+" 个任务；当时没找过 ",
      h("strong",{},o.new_classes.join("、"))))),
    h("p",{},"确定这些旧图里都没有 "+[...new Set(todo.flatMap((o)=>o.new_classes))].join("、")+" 时，可以直接认定，旧标注和新标注一起打包训练；"+
      "不确定就用“送回 Label Studio 复核”，把旧图带着原来的框送回去补画。"),
    h("p",{class:"small muted"},"以后再加新标签，标签表又变了，需要再认定一次（每次都要你判断旧图里有没有新类别）。"),
    h("div",{class:"actions"},go));
}

async function labelsPage(){
  const project=state.project;
  const ls=await request(pathFor(project)+"/hub/ls-status").catch(e=>({connected:false,error:e.message}));
  // 直接排“回收标注”任务（不弹参数框），完成后刷新本页
  const pullNow=asyncClick(async()=>{const job=await queueTool("labels.pull",{},project,false);notifyUser("正在从 Label Studio 回收标注…");
    trackJob(project,job,"回收标注",()=>{if(state.tab==="labels"&&state.project?.id===project.id)refresh("labels");});});
  const withTask=(args)=>state.annotationTask?{...args,annotation_task:state.annotationTask}:args;   // 选了标注任务：按钮作用在任务自己的 Label Studio 项目上
  const autoPull=(on)=>asyncClick(async()=>{const job=await request(pathFor(project)+"/tools/labels.ls_webhook","POST",withTask({enabled:on,engine_url:"http://127.0.0.1:8795"}));
    trackJob(project,job,on?"开启自动回收":"关闭自动回收",()=>{if(state.tab==="labels"&&state.project?.id===project.id)refresh("labels");});});
  const runAndRefresh=(tool,args,title,then)=>asyncClick(async()=>{
    const job=await request(pathFor(project)+"/tools/"+encodeURIComponent(tool),"POST",withTask(args));notifyUser("已提交「"+title+"」");
    trackJob(project,job,title,async(done)=>{if(then)await then(done);if(state.tab==="labels"&&state.project?.id===project.id)refresh("labels");});});
  // 类别：只能在末尾追加（删改会让已有标注的类别编号错位）；加了以后旧标注要“送回复核”检查新类别
  const taskDef=state.annotationTask?(project.config.annotation_tasks||{})[state.annotationTask]:null;
  const classesPanel=taskDef?panel(h("div",{class:"rail"},h("strong",{},"标签（标注任务 "+taskDef.name+"）"),button("管理标注任务",()=>annotationTaskEditor(),"small")),
    h("p",{},(taskDef.classes||[]).map((c,i)=>i+". "+c).join("　")),
    h("p",{class:"small muted"},"这是当前标注任务的标签，在“管理标注任务”里改；Label Studio 项目、回收、送回复核都按这个任务来。"),
    h("div",{class:"actions"},button("旧标注认定不含新加的类别…",()=>ackNewClassesDialog(project,withTask),"small"))):
    panel(h("div",{class:"rail"},h("strong",{},"检测类别"),button("添加类别",()=>addClassDialog(project),"small")),
    h("p",{},(project.config.classes||[]).map((c,i)=>i+". "+c).join("　")),
    h("p",{class:"small muted"},"一个模型可以识别多个类别，以后还能接着加。新类别只加在末尾；加了以后，以前的标注没检查过新类别，要先“送回复核”再进数据集。"),
    h("div",{class:"actions"},button("旧标注认定不含新加的类别…",()=>ackNewClassesDialog(project,withTask),"small")));
  const cfg=ls.config||{},cfgBad=ls.connected&&!ls.error&&((cfg.missing_classes||[]).length||cfg.has_review_choice===false);
  const cfgPanel=cfgBad?h("section",{class:"panel callout"},h("strong",{},"Label Studio 项目 #"+ls.project_id+" 的标注配置不完整"),
    (cfg.missing_classes||[]).length?h("p",{},"缺少类别："+cfg.missing_classes.join("、")):"",
    cfg.has_review_choice===false?h("p",{},"没有 “Targets reviewed / No target” 选项：在这个项目里标的图，引擎没法确认框已画全，所以收不进来。"):"",
    h("p",{class:"small muted"},"加了标签：点“更新标注界面”，把新标签加进这个项目，所有图都留在一个项目里（推荐）。旧图要不要补画新类别：用“送回 Label Studio 复核”，或确定旧图里没有新类别时用“旧标注认定不含新加的类别”。"),
    h("div",{class:"actions"},
      button("更新 Label Studio 项目 #"+ls.project_id+" 的标注界面",runAndRefresh("labels.ls_update_config",{},"更新标注界面"),"primary"),
      button("另建一个新项目（旧项目不动）",runAndRefresh("labels.ls_setup",{new:true},"新建 Label Studio 项目",
        async()=>{await request(pathFor(project)+"/tools/labels.ls_webhook","POST",withTask({enabled:true,engine_url:"http://127.0.0.1:8795"}));await initialize(project.id);})))):"";
  const reviewPanel=await reviewItemsPanel(project,runAndRefresh);
  const excludedPanel=await excludedImagesPanel(project,runAndRefresh);
  const batchesPanel=await pushBatchesPanel(project);
  let status;
  if(!ls.connected)status=panel(h("strong",{},"Label Studio"),h("p",{},(taskDef?"标注任务“"+taskDef.name+"”":"这个子项目")+"还没连接 Label Studio。第一次“提交所选图片”时会自动按标签建项目。"));
  else if(ls.error)status=panel(h("strong",{},"Label Studio 项目 #"+ls.project_id),h("p",{class:"error"},"连不上 Label Studio："+ls.error));
  else{
    const behind=Math.max(0,(ls.annotated||0)-(ls.pulled||0));
    status=panel(h("div",{class:"rail"},h("strong",{},"Label Studio 项目 #"+ls.project_id+(ls.title?" · "+ls.title:"")),
        ls.url?h("a",{href:ls.url,target:"_blank",rel:"noopener"},"打开 Label Studio ↗"):""),
      h("div",{class:"metrics"},stat("任务",ls.tasks),stat("已标注",ls.annotated),stat("已回收到引擎",ls.pulled),stat("自动回收",ls.auto_pull?"已开启":"未开启")),
      behind?h("p",{},"Label Studio 里有 "+behind+" 个已标注任务还没回收到引擎（只有选了 Targets reviewed / No target 的才算已复核）。"):h("p",{class:"small muted"},"标注都已回收。"),
      h("p",{class:"small muted"},ls.auto_pull?"自动回收已开启：在 Label Studio 提交或修改标注后，引擎会自动回收，不用手动操作。":"开启自动回收后，在 Label Studio 提交或修改标注，引擎会自动回收。"),
      h("div",{class:"actions"},button("立即回收标注",pullNow,"primary"),
        ls.auto_pull?button("关闭自动回收",autoPull(false)):button("开启自动回收",autoPull(true))));
  }
  const guideUrl=pathFor(project)+"/hub/guideline"+(state.annotationTask?"?annotation_task="+encodeURIComponent(state.annotationTask):"");   // 按当前标注任务存、同步到任务自己的 Label Studio 项目
  const guide=await request(guideUrl).catch(()=>({text:""}));
  const guideText=h("textarea",{rows:6,style:"width:100%",placeholder:"例如：\n1. 杂草：一片连在一起的框成一个框，不要逐棵框；\n2. 接地排：只框铜排本体，不框连接线；\n3. 远处看不清（小于 20 像素）的不框；\n4. 图里一个目标都没有选 No target。"},guide.text||"");
  const guidePanel=panel(h("strong",{},"标注规范"+(state.annotationTask?`（标注任务「${state.annotationTask}」）`:"")),
    h("p",{class:"small muted"},"写清楚每个类别框到什么程度。保存后会同步成 Label Studio 的标注说明，标注员打开任务前先看到。规范不统一是分数卡住上不去的头号原因。"),
    guideText,h("div",{class:"actions"},button("保存并同步到 Label Studio",asyncClick(async()=>{
      const r=await request(guideUrl,"PUT",{text:guideText.value});notifyUser("标注规范已保存；"+r.label_studio);}),"primary")));
  return h("div",{},page("标注系统","从已抽取图片提交任务，保留人工复核结果。"),
    annotationTaskPicker(),classesPanel,status,cfgPanel,batchesPanel,reviewPanel,excludedPanel,guidePanel,panel(button("提交所选图片",()=>toolDialog("labels.push")),button("回收标注（选参数）",()=>toolDialog("labels.pull")),button("给已有任务补模型预测",()=>toolDialog("labels.add_predictions"),"",{title:"新训练的模型给 Label Studio 里还没标的任务画上预测框；补完在 Label Studio 的 Create Annotations From Predictions 里能选到它"}),button("按类别重新检查",()=>toolDialog("labels.class_tab"),"",{title:"把标了某个类别（比如杂草）的图集中到 Label Studio 的“LOTA·重查 <类别>”标签页，在那里整体重新看一遍；可只看某个数据集里的图。改完回收标注"}),
    button("导入标注 JSON",()=>toolDialog("labels.import"))),
    rawAnnotations(project));
}
// 标注明细原始数据：几千条 JSON 直接塞进页面也会卡，展开时才取，只显示前 200 条
function rawAnnotations(project){
  const body=h("div",{},empty("展开时加载…"));let loaded=false;
  const box=h("details",{},h("summary",{},"标注明细（原始数据）"),body);
  box.addEventListener("toggle",async()=>{
    if(!box.open||loaded)return;loaded=true;
    try{const all=await request(pathFor(project)+"/annotations"),list=Array.isArray(all)?all:null;
      body.replaceChildren(list&&list.length>200?h("p",{class:"small muted"},"共 "+list.length+" 条，只显示前 200 条"):"",code(list?list.slice(0,200):all));}
    catch(e){loaded=false;body.replaceChildren(h("p",{class:"error"},e.message));}
  });
  return box;
}
async function datasetsPage(){
 return h("div",{},page("数据集版本","发布时核对标注、站点划分和文件哈希。"),
 annotationTaskPicker(),panel(button("发布新版本",()=>toolDialog("dataset.publish"))),code(await request(pathFor()+"/datasets")));
}
async function modelsPage(){
 return h("div",{},page("训练与模型","每个场景独立管理模型版本与发布别名。"),
 annotationTaskPicker(),panel(...["model.register","model.train","model.evaluate","model.alias","model.predict"].map(id=>button(state.tools.find(t=>t.id===id).title,()=>toolDialog(id)))),
 code(await request(pathFor()+"/models")));
}
// 长任务的进度：进度条 + 说明 + 已用时间 + 预计还要多久（工具上报到任务表的 progress）
function jobDuration(sec){
 sec=Math.max(0,Math.round(sec));const hh=Math.floor(sec/3600),mm=Math.floor(sec%3600/60);
 return hh?`${hh} 小时 ${mm} 分`:mm?`${mm} 分`:`${sec} 秒`;
}
function jobProgressView(job){
 if(job.status!=="running")return null;
 const p=job.progress||{},now=Date.now()/1000,started=p.started||job.updated||job.created,parts=[`已运行 ${jobDuration(now-started)}`];
 let bar=null;
 if(p.total){
  const frac=Math.min(1,Math.max(0,(p.done||0)/p.total));
  bar=h("div",{style:"height:8px;background:#e5e7eb;border-radius:4px;overflow:hidden;margin:6px 0;max-width:520px"},
   h("div",{style:`width:${(frac*100).toFixed(1)}%;height:100%;background:#2563eb`}));
  parts.unshift(`${Math.round(frac*100)}%`);
  const spent=(p.at||now)-p.started;
  if(frac>0.01&&frac<1&&spent>30){const left=spent/frac-spent-(now-(p.at||now));
   parts.push(left>0?`预计还要 ${jobDuration(left)}（约 ${new Date((now+left)*1000).toTimeString().slice(0,5)} 完成）`:"快完成了");}
 }
 if(p.steps>1)parts.push(`第 ${p.step_index}/${p.steps} 步`);
 if(p.at&&now-p.at>1800)parts.push(`⚠ ${jobDuration(now-p.at)}没有新进度`);
 return h("div",{class:"small"},bar,p.message?h("div",{},p.message):null,h("div",{class:"muted"},parts.join(" · ")),
  p.stoppable?button(job.stop_requested?"已请求提前结束…":"提前结束（用目前最好的）",asyncClick(async()=>{
   await request(pathFor()+"/jobs/"+job.id+"/control","POST",{command:"stop"});
   notifyUser("已请求提前结束：当前这一组跑完就收尾，结果照常保存");navigate("jobs");})):null);
}
async function jobsPage(){
 const jobs=await request(pathFor()+"/jobs");
 const generation=state.generation;
 if(jobs.some(j=>["queued","running"].includes(j.status)))   // 有运行中的：每 5 秒刷新进度（离开这一页就停）
  setTimeout(()=>{if(state.tab==="jobs"&&state.generation===generation&&!document.querySelector("dialog[open]"))navigate("jobs");},5000);
 return h("div",{},page("任务记录","查看执行步骤与结果，失败任务可从已完成步骤后续跑。运行中的长任务（训练、自动调参、扫描）显示进度和预计完成时间。"),
 button("刷新",()=>navigate("jobs")), ...jobs.map(job=>panel(h("strong",{},job.kind),statusPill(job.status),
 button("查看结果",asyncClick(async()=>openDialog(job.id,code(await request(pathFor()+"/jobs/"+job.id)),true))),
 ...(["queued","paused","failed","interrupted"].includes(job.status)?[button(job.status==="queued"?"暂停":"续跑",asyncClick(async()=>{
 await request(pathFor()+"/jobs/"+job.id+"/control","POST",{command:job.status==="queued"?"pause":"resume"});navigate("jobs");}))]:[]),
 job.kind==="quality.mistakes"&&job.status==="succeeded"?button("查看报告并修改",asyncClick(async()=>{   // 报告在数据集页（能看图、送去 Label Studio 改）
  const full=await request(pathFor()+"/jobs/"+job.id),qa=full.outputs?.result?.qa_id;
  if(!qa)throw Error("这个任务的结果里没有报告编号");
  const t=(full.spec?.steps||[])[0]?.args?.annotation_task||"";
  try{t?localStorage.setItem("lota.annotationTask:"+state.project.id,t):localStorage.removeItem("lota.annotationTask:"+state.project.id);}catch{}
  location.href="/datasets?project="+encodeURIComponent(state.project.id)+"&qa="+encodeURIComponent(qa);}),"primary"):null,
 jobProgressView(job),
 job.error?h("p",{class:"error"},job.error):null)));
}
$("#project-picker").addEventListener("change",()=>initialize($("#project-picker").value));
$("#new-project").onclick=()=>scenarioDialog();
$("#connection-button").onclick=connectionDialog;
initialize();

// 图库清理：移除类别 / 排除 / 恢复 / 删除（删除要二次确认，原图文件默认不删）
function cleanupDialog(project, action) {
  const ids = [...selected(project)];
  const titles = {unconfirm: "移除所选图片的类别", reject: "排除所选图片", restore: "恢复所选图片为待复核", delete: "删除所选图片"};
  if (!ids.length) { openDialog(titles[action], h("p", {}, "还没有勾选图片：先在下面图库里勾选要处理的照片。")); return; }
  const tip = {
    unconfirm: "撤销这些照片的人工确认类别：照片分类器不再从它们学习，分拣结果回到“unknown（待复核）”。照片本身不动。确认错了的话，也可以直接重新“确认所选图片类别”选对的类别，会覆盖旧的。",
    reject: "把这些照片标成“已排除”：不进数据集、不参与训练，但照片还在，随时可以“恢复所选为待复核”。适合拍糊、拍错、和巡检无关的照片。",
    restore: "把这些照片的状态改回“待复核”（撤销排除）。",
    delete: "从本场景彻底删除这些照片：登记、复制件、缩略图、类别、分拣结果、当前标注都会删掉；以后扫描到同样内容的图片也不会再登记回来。已经发布的数据集版本不受影响。",
  }[action];
  const source = h("input", {type: "checkbox"});
  const confirmBox = h("input", {type: "checkbox"});
  const body = h("div", {}, h("p", {}, "已选 " + ids.length + " 张。"), h("p", {class: "small muted"}, tip),
    action === "delete" ? h("div", {},
      h("label", {class: "photo-select"}, source, " 同时删除服务器上的原图文件（不可恢复！原图目录里的文件会被真正删掉）"),
      h("label", {class: "photo-select"}, confirmBox, " 我确认要删除这 " + ids.length + " 张照片")) : null);
  openDialog(titles[action], formContent(body, action === "delete" ? "删除" : "确定", async () => {
    if (action === "delete" && !confirmBox.checked) throw Error("请先勾选“我确认要删除”");
    const [tool, args] = {
      unconfirm: ["curation.unconfirm", {image_ids: ids}],
      reject: ["catalog.reject", {image_ids: ids, decision: "rejected"}],
      restore: ["catalog.reject", {image_ids: ids, decision: "pending"}],
      delete: ["catalog.delete", {image_ids: ids, delete_source: source.checked}],
    }[action];
    const job = await queueTool(tool, args, project);
    const done = await waitJob(project, job, 40);
    dialog.close();
    if (action === "delete") clearSelection();
    const r = done?.outputs?.result || {};
    notifyUser(action === "delete" ? `已删除 ${r.count ?? ids.length} 张` + (r.deleted_sources?.length ? `，连同 ${r.deleted_sources.length} 个原图文件` : "") :
      action === "unconfirm" ? `已移除 ${r.removed ?? 0} 张的类别` : `已处理 ${ids.length} 张`);
    refresh("gallery");
  }));
}

// 批量复核：多选后一次性下结论（确认 / 排除 / 待复核），可统一填检查点、站点、备注；不填的保留每张原来的值
function batchReviewDialog(project) {
  const ids = [...selected(project)];
  if (!ids.length) { openDialog("批量复核", h("p", {}, "还没有勾选图片：先在图库里勾选要复核的照片。")); return; }
  const decision = select([["accepted", "已确认（合格）"], ["rejected", "已排除（不合格）"], ["pending", "待复核（撤销结论）"]], "accepted");
  const checkpoint = textInput("", {placeholder: "不填 = 每张保留原来的检查点"});
  const site = textInput("", {placeholder: "不填 = 每张保留原来的站点"});
  const note = lines("");
  const form = formContent(h("div", {},
    h("p", {}, "已选 " + ids.length + " 张，一次性下同样的复核结论。"),
    h("div", {class: "form-grid"},
      field("复核结论", decision, "已确认 = 合格可用；已排除 = 不进数据集（照片还在，可恢复）；待复核 = 撤销之前的结论"),
      field("检查点（可不填）", checkpoint, "统一改成同一个检查点，如 Site Ground"),
      field("站点（可不填）", site, "统一改成同一个站点编号"),
      field("备注（可不填）", note, "如：拍糊了、角度不对", true))), "提交复核", async () => {
    const job = await queueTool("catalog.reject", {image_ids: ids, decision: decision.value,
      checkpoint: checkpoint.value.trim() || null, site_id: site.value.trim() || null, note: note.value.trim() || null}, project, false);
    const done = await waitJob(project, job, 60);
    dialog.close();
    notifyUser(done ? `已复核 ${ids.length} 张：${{accepted: "已确认", rejected: "已排除", pending: "待复核"}[decision.value]}` : "还在处理中，稍后到“任务记录”查看");
    refresh("gallery");
  });
  openDialog("批量复核所选（" + ids.length + " 张）", form);
}

// 参数定义目录（和新版工作流共用）+ 权重、模型下拉选项；按子项目缓存
const _catalogCache = {};
async function nodeCatalog() {
  const pid = state.project?.id || "";
  if (_catalogCache[pid]) return _catalogCache[pid];
  const [nd, w, ms] = await Promise.all([request("/api/nodes"), request("/api/weights").catch(() => ({weights: []})),
    pid ? request(pathFor() + "/models").catch(() => ({})) : {}]);
  const al = Object.keys(ms.aliases || {}), vs = (ms.models || []).map(m => m.version);
  const models = [...new Set(["production", ...al, ...vs])].map(v => [v, al.includes(v) ? v + "（别名 → " + ms.aliases[v] + "）" : v === "production" ? "production（还没设置）" : v]);
  let phototypes = [];
  try { const t = await request("/api/types/summary"); phototypes = t.types.map(x => [x.key, x.name + " · " + x.key + "（" + x.count + " 张）"]); } catch {}
  return (_catalogCache[pid] = {nodes: nd.nodes || {}, weights: w.weights || [], models, phototypes});
}

// 数据集、训练与模型：迁移到可视化的新页面（大白话、向导、图表）
function _moved(title, desc, href, label, extra = []) {
  return h("div", {}, page(title, desc),
    panel(h("p", {}, desc),
      h("div", {class: "actions"}, h("a", {class: "btn primary", href, style: "text-decoration:none;padding:.55rem 1rem"}, label), ...extra)));
}
async function datasetsPage() {
  return _moved("数据集版本", "数据集管理已升级到可视化页面：每个版本的图片数、框数、训练/验证/测试划分、类别分布、带框样例，一键打包最新标注。", "/datasets", "打开数据集页 →");
}
async function modelsPage() {
  return _moved("训练与模型", "训练与模型已升级为“模型中心”：成绩用大白话和趋势图展示，训练向导只需选 4 个选项，一键设为正式使用、试一试、评估、导出到手机。专业参数在“项目设置”里统一管理。", "/models", "打开模型中心 →",
    [h("a", {class: "btn", href: "/settings", style: "text-decoration:none;padding:.55rem 1rem"}, "项目设置")]);
}
