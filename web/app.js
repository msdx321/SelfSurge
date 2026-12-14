const $ = selector => document.querySelector(selector);
const create = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
};
function icon(id) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + id);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}
const installUrl = url => "surge:///install-module?url=" + encodeURIComponent(url);
const normalize = value => value.normalize("NFKC").toLowerCase().replace(/[-_\s]/g, "");
const plain = text => text.replaceAll("\\n", "\n").trim();

const featured = [
  "Weibo", "Bilibili", "RedPaper", "Zhihu", "YouTube", "Amap", "Taobao", "JD",
  "NeteaseCloudMusic", "Weixin_Official_Accounts", "BaiduNetDisk", "FleaMarket",
  "Keep", "Douyin", "QQMusic", "Spotify", "Tieba", "Himalaya", "DiDi",
].map(name => name + "_remove_ads.sgmodule");
const shortNames = {
  "YouTube_remove_ads.sgmodule": "YouTube 与 YouTube Music",
  "EasyBike_remove_ads.sgmodule": "哈啰",
  "StartUpAds.sgmodule": "通用去广告",
};
const summaries = {
  "Weibo_remove_ads.sgmodule": "首页只留「关注」和「推荐」，过滤开屏和信息流广告。",
  "Bilibili_remove_ads.sgmodule": "过滤信息流与评论广告，可选开启空降助手。",
  "YouTube_remove_ads.sgmodule": "过滤播放广告，可自定义底栏和字幕翻译。",
  "RedPaper_remove_ads.sgmodule": "过滤信息流与开屏广告，移除图片及视频水印。",
  "Zhihu_remove_ads.sgmodule": "过滤首页、回答、评论和网页版横幅广告。",
  "Amap_remove_ads.sgmodule": "过滤开屏、地图搜索和打车页面的推广。",
  "FleaMarket_remove_ads.sgmodule": "过滤开屏、搜索和商品列表广告，保留正常商品推荐。",
  "Taopiaopiao_remove_ads.sgmodule": "过滤开屏、轮播图和首页弹窗。",
};
const search = $("#search");
const source = $("#source");
const mobileFilter = $("#mobile-filter");
const list = $("#modules");
const batchSize = 40;
let catalog = [];
let general;
let filter = "all";
let enabled;
let available;
let current;
let results = [];
let rendered = 0;
const excluded = new Set();

const filters = [
  { id: "all", label: "全部模块", icon: "grid", group: "浏览", matches: () => true },
  { id: "merged", label: "多源整合", icon: "merge", matches: item => item.parts?.length && item.sources.length > 1 },
  { id: "options", label: "可配置参数", icon: "adjust", matches: item => item.arguments },
  { id: "tools", label: "实用工具", icon: "tool", matches: item => !item.category.includes("去广告") },
  { id: "warnings", label: "暂缓安装", icon: "warn", matches: item => item.warnings.length },
  { id: "excludable", label: "可排除应用", icon: "exclude", group: "通用规则", matches: item => item.general_exclusion_key },
  { id: "selected", label: "已勾选", icon: "selected", matches: item => excluded.has(item.general_exclusion_key) },
  { id: "enabled", label: "本机已启用", icon: "pulse", matches: item => enabled?.has(item.file) },
];
const editing = () => filter === "excludable" || filter === "selected";
const titleOf = item => shortNames[item.file] || item.name.replace(/\[墨鱼版\]$/, "").replace(/去广告$/, "").trim() || item.name;
function prepare(item) {
  item.title = titleOf(item);
  item.sources = [...new Set([...item.upstream.split(" / "), ...(item.parts || []).map(part => part.upstream)])];
  item.keywords = normalize([
    item.name, item.title, item.description, item.category, item.file, item.arguments, item.feature,
    item.help, item.notice, item.system, ...item.sources, ...(item.aliases || []), ...(item.alias_names || []),
    ...(item.parts || []).map(p => p.feature),
  ].join(" "));
  return item;
}
function buildFilters() {
  for (const f of filters) {
    if (f.group) $("#filters").append(create("h2", f.group));
    f.button = create("button", "", "filter");
    f.count = create("small");
    f.button.append(icon(f.icon), f.label, f.count);
    f.button.onclick = () => switchFilter(f.id);
    $("#filters").append(f.button);
    f.option = new Option(f.label, f.id);
    mobileFilter.add(f.option);
  }
  mobileFilter.add(new Option("读取本机状态", "device"));
  for (const name of [...new Set(catalog.flatMap(item => item.sources))].sort()) {
    source.add(new Option(name, name));
  }
}

function refreshFilters(filtered) {
  for (const f of filters) {
    f.button.hidden = f.option.hidden = f.id === "enabled" && !enabled;
    f.option.disabled = f.button.hidden;
    f.button.setAttribute("aria-current", String(f.id === filter));
    f.count.textContent = filtered.filter(f.matches).length;
  }
  mobileFilter.value = filter;
}

function switchFilter(value, clear = false) {
  filter = value;
  if (clear) search.value = source.value = "";
  render();
  window.scrollTo(0, 0);
}

function appIcon(item) {
  const badge = create("span", Array.from(item.title)[0], "app-icon");
  badge.setAttribute("aria-hidden", "true");
  if (item.icon?.startsWith("https://")) {
    const image = new Image();
    image.alt = "";
    image.referrerPolicy = "no-referrer";
    image.loading = "lazy";
    image.decoding = "async";
    image.onload = () => image.classList.add("loaded");
    image.onerror = () => image.remove();
    image.src = item.icon;
    badge.append(image);
  }
  return badge;
}

function checkbox(item, detailed = false) {
  const label = create("label", "", "choice");
  const input = create("input");
  const key = item.general_exclusion_key;
  input.type = "checkbox";
  input.value = key;
  input.checked = excluded.has(key);
  input.setAttribute("aria-label", "从通用规则排除" + item.title);
  input.onchange = () => {
    if (input.checked) excluded.add(key);
    else excluded.delete(key);
    updateSelection();
    if (filter === "selected" && !input.checked && !detailed) {
      const row = input.closest("li");
      let next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      results = results.filter(r => r !== item);
      rendered--;
      if (!results.length) render();
      else if (!rendered) {
        more();
        next = list.firstElementChild;
      } else updateCount();
      (next?.querySelector("input") || $("#selected-count")).focus();
    }
  };
  label.append(input);
  if (detailed) label.append(`从通用模块排除相关的 ${item.general_exclusion_rules} 条规则`);
  return label;
}

function updateSelection() {
  $("#tray").hidden = !editing() && excluded.size === 0;
  $("#selected-count").textContent = `已勾选 ${excluded.size} 项`;
  $("#exclude-apps").value = [...excluded].sort().join("|") || "none";
  $("#clear-exclusions").disabled = !excluded.size;
  for (const input of document.querySelectorAll(".choice input")) input.checked = excluded.has(input.value);
  if (filters[0].button) refreshFilters(searchResults());
}

function makeRow(item) {
  const row = $("#row").content.firstElementChild.cloneNode(true);
  const find = selector => row.querySelector(selector);
  const summary = find(".summary");
  const credit = find(".credit");
  const install = find(".import");
  const copy = find(".copy");
  const title = find(".row-title");
  const warning = item.warnings.length > 0;
  row.id = item.file;
  find(".app-icon").replaceWith(appIcon(item));
  title.append(create("span", item.title));
  if (warning) title.append(create("small", "暂缓安装", "warn"));
  else if (enabled?.has(item.file)) title.append(create("small", "已启用", "active"));
  else if (available?.has(item.file)) title.append(create("small", "未启用"));
  const description = warning ? item.warnings[0] : summaries[item.file] || plain(item.description).split("\n")[0];
  const excerpt = find(".row-description");
  if (item.notice) excerpt.append(create("span", item.notice + " · ", "warn"));
  excerpt.append(description);
  summary.onclick = () => showDetails(item);
  summary.setAttribute("aria-label", `查看${item.name}详情，${excerpt.textContent}`);
  if (item.parts?.length && item.sources.length > 1) {
    credit.append(icon("merge"));
    title.append(icon("merge"));
  }
  credit.append(item.sources.length > 2 ? `${item.sources.length} 个来源` : item.sources.join(" + "));
  credit.title = item.sources.join(" + ");
  credit.setAttribute("aria-label", `查看${item.title}的来源，${credit.title}`);
  credit.onclick = () => showDetails(item, true);
  if (warning) {
    install.remove();
  } else if (item.notice) {
    const review = create("button", "详情", "button soft import");
    review.setAttribute("aria-label", "查看" + item.name + "使用限制");
    review.onclick = summary.onclick;
    install.replaceWith(review);
  } else {
    install.href = installUrl(item.url);
    install.setAttribute("aria-label", "导入" + item.name);
  }
  copy.title = "复制订阅地址";
  copy.setAttribute("aria-label", "复制" + item.name + "订阅地址");
  copy.onclick = () => copyText(item.url, "已复制订阅地址");
  if (editing()) find(".row-actions").append(checkbox(item));
  return row;
}

function updateCount() {
  $("#result-count").textContent = `${results.length} 个`;
  $("#more").hidden = rendered >= results.length;
  $("#more").textContent = `显示更多 · 还有 ${results.length - rendered} 个`;
}

function more() {
  const fragment = document.createDocumentFragment();
  for (const item of results.slice(rendered, rendered + batchSize)) {
    fragment.append(makeRow(item));
    rendered++;
  }
  list.append(fragment);
  updateCount();
}

function searchResults() {
  const terms = search.value.trim().split(/\s+/).map(normalize);
  return catalog.filter(item => (!source.value || item.sources.includes(source.value))
    && terms.every(term => item.keywords.includes(term)));
}

function render() {
  $("#clear-search").hidden = !search.value;
  $("kbd").hidden = !!search.value;
  if (!general) return;
  const active = filters.find(f => f.id === filter);
  const filtered = searchResults();
  const home = filter === "all" && !source.value && !search.value.trim();
  results = filtered.filter(item => active.matches(item) && (!home || item !== general));
  $("#heading").textContent = home ? "应用与工具" : search.value.trim() ? "搜索结果" : active.label;
  $("#feature").hidden = !home;
  mobileFilter.options[0].text = home ? "应用与工具" : "全部模块";
  $("#instructions").hidden = !editing();
  $("#tray").hidden = !editing() && !excluded.size;
  refreshFilters(filtered);
  list.replaceChildren();
  rendered = 0;
  const empty = $("#feedback");
  empty.hidden = results.length > 0;
  if (!results.length) {
    const noSelection = filter === "selected" && !excluded.size;
    empty.textContent = noSelection ? "还没有勾选应用" : "没有匹配的模块";
    const reset = create("button", noSelection ? "选择要排除的应用" : "清空筛选", "link");
    reset.onclick = () => switchFilter(noSelection ? "excludable" : "all", true);
    empty.append(reset);
  }
  more();
}

function sourceLink(name, url) {
  const link = create("a", name, "link");
  if (url?.startsWith("https://")) {
    link.href = url;
    link.target = "_blank";
    link.rel = "noreferrer";
    link.append(icon("ext"));
  }
  return link;
}

function showParameters(item, info) {
  const entries = item.arguments.split(",").map(field => {
    const separator = field.indexOf(":");
    return { key: field.slice(0, separator), value: field.slice(separator + 1) };
  });
  const help = plain(item.help || "");
  const hints = help.replace(/。$/, "").split("。");
  const labelled = entries.length === hints.length && entries.every(({ key }, i) => hints[i].startsWith(key + " "));
  const rows = create("dl", "", "parameters");
  for (const [index, { key, value }] of entries.entries()) {
    const row = create("dt");
    const setting = value === "true" ? "开启" : value === "false" ? "关闭" : value ? " " + value : "留空";
    row.append(create("code", key));
    const description = create("dd");
    description.append(create("span", "默认" + setting));
    if (labelled) description.append(create("div", hints[index].slice(key.length + 1)));
    rows.append(row, description);
  }
  info.append(create("h3", "模块参数"));
  if (!labelled && help) info.append(create("p", help));
  if (entries.length > 4) {
    const details = create("details");
    details.append(create("summary", `查看全部 ${entries.length} 项参数`), rows);
    info.append(details);
  } else info.append(rows);
}

function showDetails(item, focusSources = false) {
  current = item;
  const details = $("#details");
  const info = $("#detail-info");
  const date = item.date ? " · " + item.date.split(" ")[0] : "";
  $(".detail-head .app-icon").replaceWith(appIcon(item));
  $("#identity").textContent = item.category + date;
  $("#detail-title").textContent = item.name;
  $("#description").textContent = plain(item.description);
  info.replaceChildren();
  for (const warning of item.warnings) info.append(create("p", warning, "warn"));
  if (item.guide) info.append(sourceLink("上游使用说明", item.guide));

  const requirements = [];
  const sections = item.sections;
  if (item.system) requirements.push("仅限 " + item.system);
  if (item.requirement) requirements.push(item.requirement.replace("CORE_VERSION>=", "Surge Core ≥ "));
  if (sections.MITM) requirements.push("HTTPS 解密");
  if (sections.Script) requirements.push("脚本");
  if (requirements.length) info.append(create("p", requirements.join("　·　"), "fine"));
  if (item.general_exclusion_key) info.append(checkbox(item, true));
  if (item === general) {
    const configure = create("button", "配置排除项", "link");
    configure.onclick = () => {
      details.close();
      switchFilter("excludable", true);
    };
    info.append(configure);
  }
  if (item.arguments) showParameters(item, info);

  const parts = item.parts || [];
  const others = (item.alternatives || []).filter(a => !parts.some(part => part.url === a.url));
  const heading = create("h3", parts.length ? "功能整合" : others.length ? "来源对比" : "模块来源");
  info.append(heading);
  if (item.reason) info.append(create("p", item.reason));
  if (!parts.length) info.append(sourceLink(item.upstream, item.source));
  const sources = parts.length ? [{ upstream: item.upstream, feature: item.feature, url: item.source }, ...parts] : [];
  for (const part of sources) {
    const rules = create("details");
    rules.append(create("summary", `${part.upstream} · ${part.feature}`));
    const links = create("p");
    links.append(sourceLink("查看来源", part.url));
    for (const url of Object.keys(part.reference_scripts || {})) {
      links.append("　", sourceLink("参考脚本", url));
    }
    rules.append(links);
    if (part.rules) rules.append(create("pre", part.rules.join("\n\n")));
    if (part.replaced) {
      rules.append(create("p", "已替换的旧匹配", "fine"), create("pre", part.replaced.join("\n")));
    }
    info.append(rules);
  }
  if (others.length) {
    const otherSources = create("details");
    otherSources.append(create("summary", "对比过的其他版本"));
    for (const alt of others) {
      const entry = create("p");
      entry.append(sourceLink(alt.upstream + " · " + (alt.name || alt.url.split("/").at(-1)), alt.url));
      otherSources.append(entry);
    }
    info.append(otherSources);
  }
  const sectionNames = {
    "Rule": "分流", "Map Local": "本地映射", "URL Rewrite": "URL 重写",
    "Body Rewrite": "内容重写", "Header Rewrite": "请求头重写", "Script": "脚本",
  };
  const counts = Object.entries(sections).filter(([key]) => key !== "MITM")
    .map(([key, value]) => (sectionNames[key] || key) + " " + value);
  info.append(create("p", counts.join("　·　"), "fine"));
  if (item.aliases) info.append(create("p", "兼容旧订阅 " + item.aliases.join("、"), "fine"));

  $("#raw").href = item.url;
  $("#install").hidden = item.warnings.length > 0;
  if (!item.warnings.length) $("#install").href = installUrl(item.url);
  else $("#install").removeAttribute("href");
  $("#copy-url").onclick = () => copyText(item.url, "已复制订阅地址");
  details.showModal();
  const sheet = details.querySelector(".sheet");
  sheet.scrollTop = focusSources ? heading.offsetTop - 28 : 0;
}

let messageTimer;
async function copyText(value, message) {
  try {
    await navigator.clipboard.writeText(value);
    const toast = $("#message");
    clearTimeout(messageTimer);
    (document.querySelector("dialog[open]") || document.body).append(toast);
    toast.textContent = message;
    toast.hidden = false;
    messageTimer = setTimeout(() => { toast.hidden = true; }, 1900);
  } catch {
    $("#copy-text").value = value;
    $("#manual-copy").showModal();
    $("#copy-text").select();
  }
}

function matchStatus(data) {
  if (data.bridge !== "SelfSurge" || ![data.enabled, data.available].every(
    names => Array.isArray(names) && names.every(name => typeof name === "string")
  )) throw new Error("Invalid status");
  const identities = new Map();
  for (const item of catalog) {
    const keys = new Set([item.name, ...(item.alias_names || [])]);
    for (const file of [item.file, ...(item.aliases || [])]) {
      keys.add(file);
      keys.add(file.replace(/\.sgmodule$/, ""));
      keys.add(new URL(file, item.url).href);
    }
    for (const key of keys) {
      if (!identities.has(key)) identities.set(key, new Set());
      identities.get(key).add(item.file);
    }
  }
  const matched = names => new Set(names.flatMap(name => {
    const matches = identities.get(name);
    return matches?.size === 1 ? [...matches] : [];
  }));
  return [matched(data.enabled), matched(data.available)];
}

async function readStatus() {
  const read = $("#read-status");
  const status = $("#surge-status");
  read.disabled = true;
  status.hidden = false;
  status.textContent = "正在读取本机模块…";
  delete status.dataset.state;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  const dialog = $("#device-dialog");
  const abort = () => controller.abort();
  dialog.addEventListener("close", abort);
  try {
    const response = await fetch("./surge-status", {
      cache: "no-store", credentials: "omit", signal: controller.signal,
    });
    if (!response.ok) throw new Error("Status helper unavailable");
    [enabled, available] = matchStatus(await response.json());
    excluded.clear();
    for (const item of catalog) {
      if (enabled.has(item.file) && item.general_exclusion_key) excluded.add(item.general_exclusion_key);
    }
    updateSelection();
    render();
    $("#device-label").textContent = "刷新本机状态";
    $("#review-selection").hidden = false;
    status.dataset.state = "ok";
    status.textContent = `已匹配 ${enabled.size} 个已启用模块，勾选 ${excluded.size} 个可排除的应用。`;
  } catch {
    status.dataset.state = "error";
    status.textContent = "读取失败，已保留原有勾选。请检查本机 Surge 和状态助手是否在运行，或手动选择应用。";
  } finally {
    clearTimeout(timer);
    dialog.removeEventListener("close", abort);
    read.disabled = false;
  }
}

for (const dialog of document.querySelectorAll("dialog")) {
  dialog.querySelector(".close").onclick = () => dialog.close();
  dialog.addEventListener("click", event => {
    if (event.target === dialog) dialog.close();
  });
}
$("#details").addEventListener("close", () => {
  if (filter === "selected" && current && !excluded.has(current.general_exclusion_key)) {
    render();
    $("#selected-count").focus();
  }
});
for (const button of document.querySelectorAll("[data-show]")) {
  button.onclick = () => {
    button.closest("dialog")?.close();
    document.getElementById(button.dataset.show).showModal();
  };
}
$("#read-status").onclick = readStatus;
$("#review-selection").onclick = () => {
  $("#device-dialog").close();
  switchFilter("selected", true);
};
$("#selected-count").onclick = () => switchFilter("selected", true);
$("#general-info").onclick = () => showDetails(general);
$("#configure").onclick = () => switchFilter("excludable", true);
$("#exclude-apps").onclick = event => event.currentTarget.select();
$("#copy-exclusions").onclick = () => copyText($("#exclude-apps").value, "已复制排除参数");
$("#clear-exclusions").onclick = () => {
  excluded.clear();
  updateSelection();
  if (filter === "selected") render();
};
$("#more").onclick = event => {
  const index = rendered;
  more();
  if (event.detail === 0) list.children[index]?.querySelector(".summary").focus();
};
search.oninput = () => switchFilter(filter);
source.onchange = () => switchFilter(filter);
mobileFilter.onchange = () => {
  if (mobileFilter.value === "device") {
    mobileFilter.value = filter;
    $("#device-dialog").showModal();
  } else switchFilter(mobileFilter.value);
};
$("#clear-search").onclick = () => {
  search.value = "";
  switchFilter(filter);
  search.focus();
};
document.addEventListener("keydown", event => {
  if (event.key === "/" && !event.ctrlKey && !event.altKey && !event.metaKey
      && !document.querySelector("dialog[open]") && !event.target.matches("input, select, textarea")) {
    event.preventDefault();
    search.focus();
    search.select();
  }
});

async function loadCatalog() {
  const feedback = $("#feedback");
  feedback.textContent = "正在加载模块目录…";
  $("#read-status").disabled = true;
  try {
    const response = await fetch("./catalog.json");
    if (!response.ok) throw new Error("Catalog unavailable");
    const data = await response.json();
    const rank = file => featured.includes(file) ? featured.indexOf(file) : featured.length;
    catalog = data.map(prepare).sort((a, b) => rank(a.file) - rank(b.file));
    general = catalog.find(item => item.kind === "general");
    $("#general-install").href = installUrl(general.url);
    buildFilters();
    source.disabled = mobileFilter.disabled = false;
    updateSelection();
    render();
    $("#read-status").disabled = false;
  } catch {
    feedback.textContent = "暂时无法加载模块目录，请检查网络。";
    const retry = create("button", "重新加载", "link");
    retry.onclick = loadCatalog;
    feedback.append(retry);
  }
}

loadCatalog();
