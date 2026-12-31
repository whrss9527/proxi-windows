"use strict";

// 两个列表独立翻页。连接 id 贯穿筛选、行复用和菜单操作，与当前排序位置无关。
const connectionPages = { active: 0, recent: 0 };
const connectionsPerPage = 40;
let connectionRequest = null;
let connectionPending = null;
let connectionReadError = "";

function leaveConnections() {
  connectionRequest?.abort();
  connectionRequest = null;
  connectionPages.active = connectionPages.recent = 0;
  connectionReadError = "";
  app.connections = null;
}

// 断开、清空或重置后，已经发出的旧查询不能再覆盖操作结果。
async function refreshConnections(fromPoll = false) {
  if (connectionRequest || connectionPending || app.page !== "connections") return;
  const controller = new AbortController();
  connectionRequest = controller;
  try {
    const view = await api("GET", "/api/connections", undefined, controller.signal);
    if (controller.signal.aborted) return;
    receiveConnections(view);
    if (fromPoll) autoCheckExits();
  } catch (error) {
    if (!controller.signal.aborted) {
      connectionReadError = "读取失败，正在重试：" + error.message;
      renderPage();
    }
  } finally {
    if (connectionRequest === controller) connectionRequest = null;
  }
}

function receiveConnections(view) {
  if (app.page !== "connections") return;
  app.connections = view;
  connectionReadError = "";
  renderPage();
}

// 查询出口可能比轮询慢得多，只取本次查询的出口，不回写整份连接列表。
async function checkExit(kind) {
  if (app.exitChecking[kind]) return;
  app.exitChecking[kind] = true;
  updateConnectionExits();
  try {
    const view = await api("POST", "/api/exit/check", { direct: kind === "direct" });
    if (app.connections) app.connections.exit[kind] = view.exit[kind];
  } catch (error) {
    if (error.status !== 0 && error.status !== 403) toast(error.message, "warning", "没有查到出口 IP");
  } finally {
    delete app.exitChecking[kind];
    updateConnectionExits();
  }
}

async function connectionOperation(path, body, successMessage) {
  if (connectionPending) return;
  connectionPending = { path, id: body?.id };
  connectionRequest?.abort();
  connectionRequest = null;
  updateConnectionPage();
  try {
    const view = await api("POST", path, body);
    connectionPending = null;
    receiveConnections(view);
    if (successMessage) toast(successMessage);
  } catch (error) {
    connectionPending = null;
    if (error.status !== 0 && error.status !== 403) toast(error.message, "danger", "操作失败");
    updateConnectionPage();
    if (!app.connections) refreshConnections(true);
  }
}

function connectionSection(list, title) {
  const active = list === "active";
  return html`
    <section data-connections="${list}" aria-label="${title}">
      <div class="section-title">${title}<span class="caption muted numeric" data-count></span>
        <div class="actions">
          <button class="button subtle" data-action="${active ? "connections-close-all" : "connections-clear"}" title="${active ? "断开全部连接，包括筛选结果以外的连接" : "清空全部最近记录"}">
            ${icon(active ? "close" : "trash")}${active ? "全部断开" : "清空"}
          </button>
        </div>
      </div>
      <div class="card connections">
        <div class="connection-list"></div>
        <p class="caption muted" data-empty hidden></p>
        <div class="connections-pager" hidden>
          <button class="button" data-action="connections-page" data-step="-1">上一页</button>
          <span class="caption numeric muted" data-position></span>
          <button class="button" data-action="connections-page" data-step="1">下一页</button>
        </div>
      </div>
    </section>`;
}

function connectionsPage() {
  if (!app.config) return html`${pageHeader("连接")}${configErrorView()}`;
  if (!app.connections) return html`${pageHeader("连接")}<div class="loading"><span class="spinner"></span>${connectionReadError || "正在读取…"}</div>`;
  return html`
    ${pageHeader("连接")}
    <p class="muted" style="margin:-12px 0 16px">出口 IP、流量统计和经内置代理内核的连接。</p>
    <div data-connection-notice></div>
    <div class="section-title">出口 IP</div>
    <div class="card exits">
      <div data-exit-rows></div>
      <p class="caption faint" style="margin:8px 0 0">经节点的出口是网站看到的你的地址，直连的是这台电脑自己的公网地址。打开这一页时经 ip.sb、ipinfo.io、ipapi.co 查询，切换节点后自动重查。</p>
    </div>
    <div data-connection-traffic></div>
    <div class="connections-toolbar">
      <label>${icon("search")}<input class="input" type="search" data-focus="connections-filter" value="${app.connectionsFilter}" placeholder="按域名、程序、设备、规则或节点筛选" aria-label="筛选连接" aria-keyshortcuts="Control+F" title="筛选连接 (Ctrl+F)" spellcheck="false" autocomplete="off"></label>
      <span class="caption muted numeric" data-match-count></span>
    </div>
    <div data-connection-status class="caption muted" role="status"></div>
    <div data-connection-lists>
      ${connectionSection("active", "正在进行的连接")}
      ${connectionSection("recent", "最近的连接")}
    </div>
    <p class="caption faint" style="margin:10px 4px 0">来源是发起连接的程序，共享设备显示 IP。最近的连接最多保留 200 条。点右侧按钮可以设置分流、诊断或断开连接。</p>`;
}

// 出口、流量和列表独立更新，筛选框、翻页和菜单按钮不随采样重建。
function connectionPart(element, content) {
  if (element.lastMarkup !== content.text) {
    setHtml(element, content);
    element.lastMarkup = content.text;
  }
}

function updateConnectionExits() {
  const view = app.connections;
  const exits = document.querySelector("[data-exit-rows]");
  if (!view || !exits) return;
  connectionPart(exits, html`
    ${exitRow({ label: "经节点", kind: "proxy", state: view.exit.proxy, available: view.running, unavailableText: "内核运行后可以查" })}
    ${exitRow({ label: "直连", kind: "direct", state: view.exit.direct, available: true, unavailableText: "" })}`);
}

function updateConnectionPage() {
  const view = app.connections;
  if (!view || !document.querySelector("[data-connection-lists]")) return;
  connectionPart(document.querySelector("[data-connection-notice]"), hasSubscriptions() ? coreNotice("查看连接") : html``);
  updateConnectionExits();
  connectionPart(document.querySelector("[data-connection-traffic]"), trafficView(view));
  document.querySelector("[data-action=traffic-reset]").disabled = Boolean(connectionPending) || !view.traffic.outbounds?.length;
  const status = connectionPending ? (connectionPending.path.endsWith("/close") ? "正在断开…" : "正在处理…") : connectionReadError;
  setConnectionText(document.querySelector("[data-connection-status]"), status);
  updateConnectionLists();
}

// 同一份快照输入多个字符时复用检索文本，快照释放后这些文本也随之释放。
const connectionSearchText = new WeakMap();
// 同一份快照来回修改筛选时复用刚移出的行，不保留上一份快照。
const connectionNodes = { active: new WeakMap(), recent: new WeakMap() };
function filteredConnections(records, query) {
  if (!query) return records;
  return records.filter(record => {
    let entry = connectionSearchText.get(record);
    if (!entry || entry.config !== app.config) {
      const text = [`${record.host}:${record.port}`, record.process, record.client, record.network,
        connectionSource(record), connectionRule(record.rule), record.rule, connectionRoute(record.chains), ...(record.chains || [])].join("\n").toLowerCase();
      entry = {config: app.config, text};
      connectionSearchText.set(record, entry);
    }
    return entry.text.includes(query);
  });
}

function setConnectionText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function changeConnectionPage(button) {
  const section = button.closest("[data-connections]");
  const list = section.dataset.connections;
  connectionPages[list] += Number(button.dataset.step);
  updateConnectionLists();
  section.querySelector("[data-action=connection-menu]")?.focus({preventScroll:true});
  section.scrollIntoView({block:"start"});
}

function updateConnectionLists() {
  const view = app.connections;
  if (!view || !document.querySelector("[data-connection-lists]")) return;
  const query = app.connectionsFilter.trim().toLowerCase();
  const active = filteredConnections(view.active, query);
  const recent = filteredConnections(view.recent, query);
  const total = Math.max(view.active_total || 0, view.active.length);
  const limited = total > view.active.length;
  const hint = limited ? `只筛选最新 ${view.active.length} 条进行中的连接` : query ? `进行中 ${active.length} · 最近 ${recent.length}` : "";
  setConnectionText(document.querySelector("[data-match-count]"), hint);
  updateConnectionSection("active", active, total, query);
  updateConnectionSection("recent", recent, view.recent.length, query);
}

function updateConnectionSection(list, records, total, query) {
  const section = document.querySelector(`[data-connections="${list}"]`);
  const active = list === "active";
  const stopped = active && !app.connections.running;
  const pages = Math.ceil(records.length / connectionsPerPage);
  const page = connectionPages[list] = Math.max(0, Math.min(connectionPages[list], pages - 1));
  const start = page * connectionsPerPage;
  const pager = section.querySelector(".connections-pager");
  pager.hidden = pages <= 1;
  setConnectionText(section.querySelector("[data-position]"), `第 ${page+1} / ${pages} 页`);
  pager.firstElementChild.disabled = !page;
  pager.lastElementChild.disabled = page + 1 >= pages;
  const count = query ? `${records.length} / ${total} 条` : `${total} 条`;
  setConnectionText(section.querySelector("[data-count]"), count);
  section.querySelector(".actions button").disabled = Boolean(connectionPending) || stopped || !total;
  const empty = section.querySelector("[data-empty]");
  empty.hidden = Boolean(records.length && !stopped);
  if (!empty.hidden) {
    setConnectionText(empty, stopped ? "内核没有运行。开启订阅配置或局域网共享后，经内核的连接会列在这里。" :
      query && total ? "没有匹配的连接。" : active ? "现在没有开着的连接。" : "经内核的连接会按时间记在这里：谁访问了什么、走了哪个节点、命中了哪条规则。");
  }
  const parent = section.querySelector(".connection-list");
  const previous = new Map();
  for (const row of parent.children) previous.set(row.dataset.id, row);
  const focus = document.activeElement;
  const focused = parent.contains(focus);
  let next = parent.firstElementChild;
  for (const record of stopped ? [] : records.slice(start, start + connectionsPerPage)) {
    let row = previous.get(record.id);
    if (row) previous.delete(record.id);
    else row = connectionNodes[list].get(record);
    if (!row) {
      row = document.createElement("div");
      row.className = "connection";
      row.dataset.id = record.id;
      setHtml(row, html`
        <div class="connection-main">
          <div class="connection-target"><span class="mono"></span><span class="badge" hidden></span></div>
          <div class="caption muted connection-source"></div>
        </div>
        <div class="connection-side"><div class="connection-route"></div><div class="caption muted numeric"></div></div>
        <button class="button subtle icon-only" data-action="connection-menu" data-list="${list}" data-id="${record.id}" title="更多" aria-label="${record.host} 的更多操作">${icon("more")}</button>`);
    }
    connectionNodes[list].set(record, row);
    updateConnectionRow(row, record, active);
    if (row !== next) parent.insertBefore(row, next);
    next = row.nextElementSibling;
  }
  for (const row of previous.values()) row.remove();
  if (focused && document.activeElement !== focus) {
    const target = focus.isConnected && !focus.disabled ? focus : document.querySelector("[data-focus=connections-filter]");
    target.focus({preventScroll:true});
  }
}

function updateConnectionRow(row, record, active) {
  const target = row.querySelector(".connection-target");
  const address = record.port ? joinHostPort(record.host, record.port) : record.host;
  const title = !record.port || record.port === "80" || record.port === "443" ? record.host : address;
  if (target.firstElementChild.title !== address) {
    target.firstElementChild.title = address;
    row.lastElementChild.setAttribute("aria-label", `${record.host} 的更多操作`);
  }
  setConnectionText(target.firstElementChild, title || "（未知）");
  const hideNetwork = !record.network || record.network === "TCP";
  if (target.lastElementChild.hidden !== hideNetwork) target.lastElementChild.hidden = hideNetwork;
  setConnectionText(target.lastElementChild, record.network || "");
  setConnectionText(row.querySelector(".connection-source"), [connectionSource(record), connectionRule(record.rule)].filter(Boolean).join(" · "));
  const route = row.querySelector(".connection-route");
  const chain = (record.chains || []).slice().reverse().join(" → ");
  if (route.title !== chain) route.title = chain;
  route.classList.toggle("direct", !record.chains?.length || record.chains[0] === "DIRECT");
  setConnectionText(route, connectionRoute(record.chains));
  const duration = active ? durationText(record.start) : "";
  const traffic = `↑ ${formatSize(record.upload)} ↓ ${formatSize(record.download)}${duration ? ` · ${duration}` : ""}`;
  setConnectionText(row.querySelector(".numeric"), active ? traffic : relativeTime(record.start));
  const closing = active && connectionPending?.path.endsWith("/close") && (!connectionPending.id || record.id === connectionPending.id);
  row.lastElementChild.disabled = Boolean(closing);
}
