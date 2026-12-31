"use strict";

// 两个独立的计数器。物理网卡是请求当时的数值，内核计数器由连接服务每两秒更新。
const monitor = {
  paused: false, frozen: false, search: "", activeOnly: true, sort: "total",
  sample: null, applications: [], rates: null, request: null, error: "",
};

function applicationRates(previous, current) {
  if (!previous?.running || !current.running || current.core_time <= previous.core_time) return [];
  const seconds = (current.core_time - previous.core_time) / 1000;
  const counters = new Map(previous.connections.map((item) => [item.id, item]));
  const groups = new Map();
  for (const item of current.connections) {
    const name = item.process || "未识别的应用";
    const key = name.toLowerCase();
    const group = groups.get(key) || { name, count: 0, upload: 0, download: 0 };
    const before = counters.get(item.id);
    group.count++;
    for (const direction of ["download", "upload"]) {
      group[direction] += Math.max(0, item[direction] - (before?.[direction] || 0)) / seconds;
    }
    group.total = group.download + group.upload;
    groups.set(key, group);
  }
  return [...groups.values()];
}

function stopMonitor(clear = false) {
  monitor.request?.abort();
  monitor.request = null;
  // 暂停时保留本次画面；恢复时重新取基线，避免把暂停时的流量平均到下一次。
  if (clear) Object.assign(monitor, { sample: null, applications: [], rates: null, error: "", paused: false, frozen: false });
  else monitor.frozen = true;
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
    if (!previous || sample.core_time !== previous.core_time || !sample.running) {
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
    <div class="card monitor-metrics" data-monitor-metrics>${monitorMetrics()}</div>
    <div class="section-title">应用活动<span class="caption muted">经内置代理内核</span></div>
    <div class="monitor-tools">
      <input id="monitor-search" type="search" class="input" value="${monitor.search}" aria-label="搜索应用或进程" placeholder="搜索应用或进程" autocomplete="off" spellcheck="false">
      <label><input id="monitor-active" type="checkbox" ${monitor.activeOnly ? raw("checked") : ""}> 仅显示活动项</label>
      <select id="monitor-sort" class="select" aria-label="排序">
        ${[["total","总活动量"],["download","下载"],["upload","上传"]].map(([key, name]) => html`<option value="${key}" ${monitor.sort === key ? raw("selected") : ""}>${name}</option>`)}
      </select>
    </div>
    <div class="card monitor-table" data-monitor-table>${monitorTable()}</div>
    <p class="caption muted">整机网速统计物理网卡。应用列表只统计内置代理内核的本机连接，短连接可能未被采到。离开页面或最小化后停止刷新。</p>`;
}

function monitorMetrics() {
  const when = monitor.sample ? new Date(monitor.sample.time).toLocaleTimeString() : "";
  const status = monitor.paused ? "已暂停" : monitor.sample?.available === false ? "网卡不可用" : monitor.rates ? `最近采样 · ${when}` : "正在采样…";
  return html`
    ${[["download","down","整机下载"],["upload","up","整机上传"]].map(([direction, symbol, title]) => html`
      <div><span class="caption muted">${icon(symbol)}${title}</span>
      <strong class="numeric">${monitor.rates ? formatSpeed(Math.round(monitor.rates[direction])) : "—"}</strong></div>`)}
    <span class="caption muted">${monitor.error || status}</span>`;
}

function monitorTable() {
  const query = monitor.search.trim().toLowerCase();
  const rows = monitor.applications.filter((row) => (!monitor.activeOnly || row.total > 0) && row.name.toLowerCase().includes(query))
    .sort((a, b) => b[monitor.sort] - a[monitor.sort] || a.name.localeCompare(b.name));
  const message = !monitor.sample ? "正在采样…" : !monitor.sample.running ? "内核未运行，使用订阅配置后可查看应用活动。" : query ? "没有匹配的应用或进程" : "当前没有活动的网络进程";
  return html`<table class="numeric">
    <thead><tr><th>应用 / 进程</th><th>下载</th><th>上传</th><th>连接数</th></tr></thead>
    <tbody>${rows.length ? rows.map((row) => html`<tr>
      <td title="${row.name}">${icon("window")}${row.name}</td>
      <td>${formatSpeed(Math.round(row.download))}</td><td>${formatSpeed(Math.round(row.upload))}</td><td>${row.count}</td>
    </tr>`) : html`<tr><td colspan="4" class="muted">${message}</td></tr>`}</tbody>
  </table>`;
}

function renderMonitorData() {
  if (app.page !== "monitor") return;
  setHtml(document.querySelector("[data-monitor-metrics]"), monitorMetrics());
  setHtml(document.querySelector("[data-monitor-table]"), monitorTable());
}

document.addEventListener("input", ({ target }) => {
  switch (target.id) {
    case "monitor-search": monitor.search = target.value; break;
    case "monitor-active": monitor.activeOnly = target.checked; break;
    case "monitor-sort": monitor.sort = target.value; break;
    default: return;
  }
  renderMonitorData();
});
