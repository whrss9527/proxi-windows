"use strict";

// 代理页只显示当前页，保留原序号和配置 id，筛选不改变快捷键或菜单操作的目标。
const profileView = { query: "", page: 0, expanded: false };
const profilesPerPage = 24;
let profileBatch = null;

function matchingProfiles() {
  const words = profileView.query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const matches = [];
  (app.config?.profiles || []).forEach((profile, index) => {
    if (words.length) {
      // 仅索引列表里显示的名称、类型、地址和范围，不搜索订阅链接或凭据字段。
      const text = [profile.name, describeServer(profile), targetsText(profile)].join(" ").toLowerCase();
      if (!words.every(word => text.includes(word))) return;
    }
    matches.push({ profile, index });
  });
  return matches;
}

function profileBatchLabel() {
  if (profileBatch) return `取消测速 ${profileBatch.done}/${profileBatch.total}`;
  return profileView.query.trim() ? "测速匹配项" : "全部测速";
}

function profileResults(matches) {
  const total = matches.length;
  const pages = Math.ceil(total / profilesPerPage);
  profileView.page = Math.max(0, Math.min(profileView.page, pages - 1));
  const start = profileView.page * profilesPerPage;
  const visible = matches.slice(start, start + profilesPerPage);
  const current = app.state.status.state === "on" ? findProfile(app.state.status.profile) : null;
  const outside = current && !visible.some(({profile}) => profile.id === current.id);
  return html`
    <div class="profile-summary" ${app.config.profiles.length < 6 && !profileView.expanded ? raw("hidden") : ""}>
      <span class="caption muted numeric" role="status">${pages > 1 ? `${start + 1}–${start + visible.length} / ${total}` : profileView.query.trim() ? `匹配 ${total} / ${app.config.profiles.length}` : `共 ${total} 个配置`}</span>
      ${outside ? html`<button class="button subtle" data-action="profile-current" title="清空搜索并定位正在使用的配置">${icon("check")}定位当前</button>` : ""}
      ${pages > 1 ? html`<div class="profile-pages">
        <button class="button subtle" data-action="profile-page" data-step="-1" ${!start ? raw("disabled") : ""}>上一页</button>
        <button class="button subtle" data-action="profile-page" data-step="1" ${profileView.page + 1 >= pages ? raw("disabled") : ""}>下一页</button>
      </div>` : ""}
    </div>
    <div class="stack">${visible.map(({ profile, index }) => profileRow(profile, index))}</div>
    ${total ? "" : html`<div class="card profile-empty">没有匹配的配置。<button class="button" data-action="profile-clear">清空搜索</button></div>`}`;
}

function profileBrowser() {
  const matches = matchingProfiles();
  return html`
    <div class="section-title profile-heading">代理配置
      <div class="actions">
        <button class="button subtle" data-action="test-all" ${!matches.length && !profileBatch ? raw("disabled") : ""}>${icon("gauge")}<span>${profileBatchLabel()}</span></button>
        <button class="button subtle" data-action="detect">${icon("search")}检测本机代理</button>
        <button class="button accent" data-action="add">${icon("plus")}添加</button>
      </div>
    </div>
    <input type="search" class="input profile-query" data-focus="profile-query" placeholder="搜索名称、地址、节点或生效范围 · Ctrl+F"
      aria-label="搜索代理配置" aria-keyshortcuts="Control+F" spellcheck="false" autocomplete="off" maxlength="200"
      value="${profileView.query}" ${app.config.profiles.length < 6 && !profileView.expanded ? raw("hidden") : ""}>
    <div data-profile-results>${profileResults(matches)}</div>`;
}

function updateProfileTestButton(disabled = false) {
  const button = document.querySelector("[data-action=test-all]");
  if (!button) return;
  button.disabled = !profileBatch && disabled;
  const label = button.querySelector("span");
  const text = profileBatchLabel();
  if (label.textContent !== text) label.textContent = text;
}

function refreshProfileList(page, focusId) {
  const list = document.querySelector("[data-profile-results]");
  if (!list) return;
  const matches = matchingProfiles();
  profileView.page = page;
  setHtml(list, profileResults(matches));
  updateProfileTestButton(!matches.length);
  if (focusId !== undefined) {
    const target = focusId ? list.querySelector(`[data-profile-id="${CSS.escape(focusId)}"]`) : list.querySelector(".profile");
    target?.querySelector("button:enabled")?.focus();
    if (focusId) target?.scrollIntoView({ block: "center" });
    else document.querySelector(".profile-query").scrollIntoView({ block: "start" });
  }
}

function clearProfileQuery(locate = false) {
  const input = document.querySelector(".profile-query");
  if (!input) return;
  profileView.query = input.value = "";
  if (locate) {
    const index = app.config.profiles.findIndex(p => p.name === app.state.status.profile);
    if (index >= 0) {
      refreshProfileList(Math.floor(index / profilesPerPage), app.config.profiles[index].id);
      return;
    }
  }
  refreshProfileList(0);
  input.focus();
}

document.addEventListener("input", event => {
  if (!event.target.matches(".profile-query")) return;
  profileView.query = event.target.value;
  profileView.expanded = true;
  refreshProfileList(0);
});

document.addEventListener("keydown", event => {
  if (app.page !== "proxies" || topDialog() || event.isComposing || event.altKey || event.shiftKey || event.metaKey || event.defaultPrevented) return;
  const input = document.querySelector(".profile-query");
  if (!input) return;
  if (event.ctrlKey && event.key.toLowerCase() === "f") {
    event.preventDefault();
    closeMenu();
    profileView.expanded = true;
    input.hidden = false;
    document.querySelector(".profile-summary").hidden = false;
    input.focus();
    input.select();
    input.scrollIntoView({block:"nearest"});
  } else if (!event.ctrlKey && event.key === "Escape" && input.value) {
    event.preventDefault();
    clearProfileQuery();
  } else if (!event.ctrlKey && event.target === input && event.key === "ArrowDown") {
    event.preventDefault();
    document.querySelector(".profile button:enabled")?.focus();
  } else if (!event.ctrlKey && (event.target === input || event.target.closest(".profile")) && ["PageDown", "PageUp"].includes(event.key)) {
    const step = event.key === "PageDown" ? 1 : -1;
    const button = document.querySelector(`[data-action=profile-page][data-step="${step}"]:enabled`);
    if (button) {
      event.preventDefault();
      button.click();
    }
  }
});

function updateProfileSpeed() {
  const target = document.querySelector("[data-profile-speed]");
  if (target) setHtml(target, speedView());
}

// 测速只更新可见行的徽标、当前配置的状态和批次进度，保留搜索输入框及菜单。
function showProfileLatency(profile) {
  if (app.page !== "proxies") return;
  const badge = document.querySelector(`[data-profile-id="${CSS.escape(profile.id)}"] .latency`);
  if (badge) setHtml(badge, latencyBadge(profile));
  const health = document.querySelector(".hero-health");
  const status = app.state.status;
  if (health && status.state === "on" && status.profile === profile.name) {
    setHtml(health, profileHealth(profile, status));
  }
}

async function testProfile(profile, batch = null) {
  // 所有订阅共用一个本机端口，只有当前启用的订阅能通过这个端口测速。
  const status = app.state.status;
  if (profile.subscription && (status.state !== "on" || status.profile !== profile.name)) {
    if (!batch) toast("请先启用该订阅配置再测速", "info");
    else batch.inactive++;
    return null;
  }
  const id = profile.id;
  app.latency[id]?.controller?.abort();
  const controller = new AbortController();
  app.latency[id] = { running: true, controller, batch };
  showProfileLatency(profile);
  let result;
  try {
    result = await api("POST", "/api/test", { profile: profile.name }, controller.signal);
  } catch (error) {
    if (error.status === 409 && app.latency[id]?.controller === controller) {
      delete app.latency[id];
      showProfileLatency(profile);
      if (!batch) toast(error.message, "info");
      return null;
    }
    result = { ok: false, message: error.message };
  }
  if (controller.signal.aborted || app.latency[id]?.controller !== controller) return null;
  app.latency[id] = result;
  showProfileLatency(profile);
  return result;
}

function cancelProfileBatch() {
  const batch = profileBatch;
  profileBatch = null;
  for (const profile of batch.items) {
    const pending = app.latency[profile.id];
    if (pending?.batch !== batch) continue;
    pending.controller.abort();
    delete app.latency[profile.id];
    showProfileLatency(profile);
  }
  updateProfileTestButton(!matchingProfiles().length);
  toast(`已完成 ${batch.done} / ${batch.total} 项`, "info", "已取消测速");
}

// 开始时固定筛选范围，最多同时测试六项。等待期间若改过地址、节点或测速网址则跳过旧任务。
async function testAllProfiles() {
  if (profileBatch) return cancelProfileBatch();
  const items = matchingProfiles().map(item => item.profile);
  if (!items.length) return;
  const batch = { items, total: items.length, done: 0, passed: 0, skipped: 0, inactive: 0, url: app.config.test_url };
  profileBatch = batch;
  updateProfileTestButton();
  let index = 0;
  let source, byId;
  async function worker() {
    while (profileBatch === batch && index < items.length) {
      const profile = items[index++];
      if (source !== app.config) {
        source = app.config;
        byId = new Map((source?.profiles || []).map(p => [p.id, p]));
      }
      const current = byId.get(profile.id);
      let result;
      if (current && source.test_url === batch.url && (current === profile || configJson(current) === configJson(profile))) {
        result = await testProfile(profile, batch);
      }
      if (profileBatch !== batch) return;
      if (!result) batch.skipped++;
      else if (result.ok) batch.passed++;
      batch.done++;
      updateProfileTestButton();
    }
  }
  await Promise.all(Array.from({length: Math.min(6, items.length)}, worker));
  if (profileBatch !== batch) return;
  profileBatch = null;
  updateProfileTestButton(!matchingProfiles().length);
  if (batch.inactive === batch.total) {
    toast("请先启用要测速的订阅配置", "info", "未测速");
    return;
  }
  const reason = batch.inactive ? `（未启用的订阅 ${batch.inactive} 个）` : "";
  const skipped = batch.skipped ? `，${batch.skipped} 个已跳过` : "";
  toast(`${batch.passed} 个可用，${batch.total - batch.passed - batch.skipped} 个失败${skipped}${reason}`,
    batch.passed === batch.total ? "success" : "warning", "测速完成");
}
