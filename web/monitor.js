"use strict";

// 两个独立的计数器。物理网卡是请求当时的数值，内核计数器由连接服务每两秒更新。
const monitorBatch = 50;
const monitorNames = new Intl.Collator("zh-CN", { numeric: true });
const monitor = {
  paused: false, frozen: false, search: "", activeOnly: true, sort: "total",
  sample: null, applications: [], rates: null, request: null, error: "",
  limit: monitorBatch, ordered: null, measuring: true,
};

function applicationRates(previous, current) {
  if (!previous?.running || !current.running || current.core_time <= previous.core_time) return [];
  const seconds = (current.core_time - previous.core_time) / 1000;
  const counters = new Map();
  for (const item of previous.connections) counters.set(item.id, item);
  const groups = new Map();
  for (const item of current.connections) {
    const name = item.process || "未识别的应用";
    const key = name.toLowerCase();
    let group = groups.get(key);
    if (!group) {
      group = { name, key, count: 0, upload: 0, download: 0 };
      groups.set(key, group);
    }
    const before = counters.get(item.id);
    group.count++;
    group.download += Math.max(0, item.download - (before?.download || 0));
    group.upload += Math.max(0, item.upload - (before?.upload || 0));
  }
  for (const group of groups.values()) {
    group.download /= seconds;
    group.upload /= seconds;
    group.total = group.download + group.upload;
  }
  return [...groups.values()];
}

function stopMonitor(clear = false) {
  monitor.request?.abort();
  monitor.request = null;
  // 暂停时保留本次画面；恢复时重新取基线，避免把暂停时的流量平均到下一次。
  if (clear) Object.assign(monitor, { sample: null, applications: [], rates: null, error: "", paused: false, frozen: false, ordered: null, limit: monitorBatch, measuring: true });
  else monitor.frozen = true;
}

function toggleMonitorPause() {
  monitor.paused = !monitor.paused;
  if (monitor.paused) stopMonitor();
  else refreshMonitor();
  const button = document.querySelector("[data-action=monitor-pause]");
  button.setAttribute("aria-pressed", String(monitor.paused));
  button.textContent = monitor.paused ? "继续" : "暂停";
  renderMonitorData();
}

async function refreshMonitor() {
  if (app.page !== "monitor" || monitor.paused || document.hidden || monitor.request) return;
  monitor.request = new AbortController();
  const { signal } = monitor.request;
  try {
    const sample = await api("GET", "/api/monitor", undefined, signal);
    if (signal.aborted) return;
    const previous = monitor.frozen ? null : monitor.sample;
    monitor.frozen = false;
    const seconds = (sample.time - previous?.time) / 1000;
    monitor.rates = sample.available && previous?.available && seconds > 0 && sample.received >= previous.received && sample.sent >= previous.sent
      ? { download: (sample.received - previous.received) / seconds, upload: (sample.sent - previous.sent) / seconds } : null;
    if (!previous || sample.core_time !== previous.core_time || sample.running !== previous.running) {
      monitor.measuring = !previous?.running || sample.core_time <= previous.core_time;
      monitor.applications = applicationRates(previous, sample);
    }
    monitor.sample = sample;
    monitor.error = "";
  } catch (error) {
    if (!signal.aborted) monitor.error = error.message;
  } finally {
    if (!signal.aborted) {
      monitor.request = null;
      renderMonitorData();
    }
  }
}

function monitorPage() {
  return html`
    ${pageHeader("网络监控", html`<button class="button" style="margin-left:auto" data-action="monitor-pause" aria-pressed="${monitor.paused}">${monitor.paused ? "继续" : "暂停"}</button>`)}
    <div class="card monitor-metrics" data-monitor-metrics>
      <div><span class="caption muted">${icon("down")}整机下载</span><strong class="numeric" id="monitor-download">—</strong></div>
      <div><span class="caption muted">${icon("up")}整机上传</span><strong class="numeric" id="monitor-upload">—</strong></div>
      <div class="caption muted monitor-state"><span id="monitor-status" role="status"></span><time class="numeric" id="monitor-time"></time></div>
    </div>
    <div class="section-title monitor-heading">应用活动<span class="caption muted">经内置代理内核</span><span class="caption numeric" id="monitor-count"></span></div>
    <div class="monitor-tools">
      <label class="monitor-search">${icon("search")}
        <input id="monitor-search" type="search" class="input" value="${monitor.search}" aria-label="搜索应用或进程" placeholder="搜索应用或进程" aria-keyshortcuts="Control+F" title="搜索应用或进程 (Ctrl+F)" autocomplete="off" spellcheck="false">
      </label>
      <label><input id="monitor-active" type="checkbox" ${monitor.activeOnly ? raw("checked") : ""}>仅显示活动项</label>
      <select id="monitor-sort" class="select" aria-label="排序">
        ${[["total","总活动量"],["download","下载"],["upload","上传"],["count","连接数"],["name","应用名称"]].map(([key, name]) => html`<option value="${key}" ${monitor.sort === key ? raw("selected") : ""}>${name}</option>`)}
      </select>
    </div>
    <div class="card monitor-table" data-monitor-table>
      <table class="numeric" aria-label="应用活动">
        <thead><tr>${[["name","应用 / 进程"],["download","下载"],["upload","上传"],["count","连接数"]].map(([key, name]) => html`
          <th scope="col"><button type="button" data-monitor-sort="${key}">${name}</button></th>`)}
        </tr></thead>
        <tbody></tbody>
      </table>
      <p id="monitor-empty" class="muted" hidden></p>
      <button id="monitor-more" type="button" class="button" hidden>显示更多</button>
    </div>
    <p class="caption muted">整机网速统计物理网卡。应用列表只统计内置代理内核的本机连接，短连接可能未被采到。离开页面或最小化后停止刷新。</p>`;
}

function monitorText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function renderMonitorData() {
  if (app.page !== "monitor") return;
  const {sample, rates, paused, error, frozen} = monitor;
  const status = paused ? "已暂停" : error ? "刷新失败 · 正在重试" : !sample || frozen ? "正在采样…" :
    !sample.available ? "网卡不可用" : rates ? "实时网速" : "正在采样…";
  const label = document.getElementById("monitor-status");
  monitorText(label, status);
  label.classList.toggle("monitor-live", Boolean(rates && !paused && !error && !frozen && sample?.available));
  if (label.title !== error) label.title = error;
  monitorText(document.getElementById("monitor-time"), sample ? new Date(sample.time).toLocaleTimeString() : "");
  for (const key of ["download", "upload"]) {
    monitorText(document.getElementById("monitor-" + key), rates ? formatSpeed(Math.round(rates[key])) : "—");
  }
  renderMonitorTable();
}

// 每份样本只在排序方式变化时重新排序。输入搜索条件和切换活动项只筛选已排好的结果。
function monitorRows(query) {
  const { applications, sort, ordered } = monitor;
  if (ordered?.source !== applications || ordered.sort !== sort) {
    const rows = applications.slice().sort((a,b) =>
      (sort === "name" ? 0 : b[sort] - a[sort]) || monitorNames.compare(a.name, b.name));
    monitor.ordered = {source: applications, sort, rows};
  }
  return monitor.ordered.rows.filter(row => (!monitor.activeOnly || row.total > 0) && row.key.includes(query));
}

function monitorEmptyMessage(query) {
  if (monitor.error && !monitor.sample) return monitor.error;
  if (!monitor.sample) return monitor.paused ? "继续后开始采样" : "正在采样…";
  if (!monitor.sample.running) return "内核未运行，使用订阅配置后可查看应用活动。";
  if (monitor.measuring && !monitor.applications.length) return monitor.paused ? "继续后开始采样" : "正在采样…";
  if (monitor.activeOnly && monitor.applications.some(row => row.key.includes(query))) return "只有空闲应用，关闭「仅显示活动项」即可查看。";
  return query ? "没有匹配的应用或进程" : "当前没有活动的网络进程";
}

function renderMonitorTable() {
  const query = monitor.search.trim().toLowerCase();
  const rows = monitorRows(query);
  const count = Math.min(rows.length, monitor.limit);
  const table = document.querySelector("[data-monitor-table]");
  const tbody = table.querySelector("tbody");
  // 只为可见范围创建行。保留同一应用的 DOM，更新数值或移动行，不替换表头和工具栏。
  const old = new Map();
  for (const tr of tbody.rows) old.set(tr.dataset.process, tr);
  let next = tbody.firstElementChild;
  for (let i = 0; i < count; i++) {
    const row = rows[i];
    let tr = old.get(row.key);
    if (tr) old.delete(row.key);
    else {
      tr = document.createElement("tr");
      tr.dataset.process = row.key;
      setHtml(tr, html`<td title="${row.name}">${icon("window")}<span>${row.name}</span></td><td></td><td></td><td></td>`);
    }
    if (tr.cells[0].title !== row.name) {
      tr.cells[0].title = row.name;
      tr.cells[0].lastElementChild.textContent = row.name;
    }
    monitorText(tr.cells[1], formatSpeed(Math.round(row.download)));
    monitorText(tr.cells[2], formatSpeed(Math.round(row.upload)));
    monitorText(tr.cells[3], String(row.count));
    if (next !== tr) tbody.insertBefore(tr, next);
    next = tr.nextElementSibling;
  }
  for (const tr of old.values()) tr.remove();
  for (const button of table.querySelectorAll("[data-monitor-sort]")) {
    const selected = button.dataset.monitorSort === monitor.sort;
    const value = selected ? (monitor.sort === "name" ? "ascending" : "descending") : "none";
    if (button.parentElement.ariaSort !== value) button.parentElement.ariaSort = value;
  }
  const empty = document.getElementById("monitor-empty");
  if (empty.hidden !== Boolean(count)) empty.hidden = Boolean(count);
  if (!count) monitorText(empty, monitorEmptyMessage(query));
  const more = document.getElementById("monitor-more");
  if (more.hidden !== (count === rows.length)) {
    if (document.activeElement === more) document.getElementById("monitor-search").focus({preventScroll:true});
    more.hidden = count === rows.length;
  }
  monitorText(document.getElementById("monitor-count"), count < rows.length ? `已显示 ${count} / ${rows.length} 项` : `${count} 项`);
}

document.addEventListener("input", ({ target }) => {
  switch (target.id) {
    case "monitor-search": monitor.search = target.value; break;
    case "monitor-active": monitor.activeOnly = target.checked; break;
    case "monitor-sort": monitor.sort = target.value; break;
    default: return;
  }
  monitor.limit = monitorBatch;
  renderMonitorTable();
});

document.addEventListener("click", ({target}) => {
  if (app.page !== "monitor") return;
  const button = target.closest("[data-monitor-sort]");
  if (button) {
    monitor.sort = button.dataset.monitorSort;
    document.getElementById("monitor-sort").value = monitor.sort;
    monitor.limit = monitorBatch;
  } else if (target.id === "monitor-more") monitor.limit += monitorBatch;
  else return;
  renderMonitorTable();
});

document.addEventListener("keydown", event => {
  if (app.page !== "monitor" || topDialog() || event.defaultPrevented || event.isComposing) return;
  if (event.ctrlKey && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "f") {
    event.preventDefault();
    document.getElementById("monitor-search").select();
  }
});
