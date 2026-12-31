"use strict";

const transferPageSize = 32;

// 浏览器读取用户选中的文件，交给本机服务转换。预览期间不保存、不切换代理。
function openMacProfiles() {
  const view = { mode: "import", preview: null, busy: false, saving: false, error: "", selected: new Set(),
    rows: [], matches: [], page: 0, query: "", skippedLimit: transferPageSize };
  const controller = new AbortController();
  const dialog = openDialog({
    className: "wide transfer-dialog",
    onClose: () => controller.abort(),
    render: () => renderMacProfiles(view),
    onMount: ({ element }) => {
      element.setAttribute("aria-label", "与 Mac 互传代理配置");
      element.addEventListener("input", (event) => {
        if (event.target.matches("[data-mac-search]")) filter(event.target.value);
      });
      element.addEventListener("keydown", (event) => {
        if (event.isComposing || !event.target.matches("[data-mac-search]")) return;
        if (event.key === "Escape" && event.target.value) {
          event.preventDefault();
          event.stopPropagation();
          event.target.value = "";
          filter("");
        } else if (event.key === "ArrowDown") {
          event.preventDefault();
          element.querySelector("[data-mac-index]")?.focus();
        }
      });
      element.addEventListener("change", (event) => {
        const target = event.target;
        if (target.matches("[data-mac-file]") && target.files.length) {
          preview(target.files[0]);
        }
        if (target.matches("[data-mac-index]")) {
          const index = Number(target.dataset.macIndex);
          if (target.checked) view.selected.add(index);
          else view.selected.delete(index);
          updateChoice();
        }
      });
      element.addEventListener("click", (event) => {
        const action = event.target.closest("[data-mac-action]")?.dataset.macAction;
        if (!action || view.saving) return;
        if (action === "close") return dialog.close(false);
        if (view.busy || (action === view.mode && !view.error)) return;
        switch (action) {
          case "select":
            for (const row of view.matches) view.selected.add(row.index);
            updateChoice();
            break;
          case "clear":
            view.selected.clear();
            updateChoice();
            break;
          case "only":
            view.selected = new Set(view.matches.map((row) => row.index));
            updateChoice();
            break;
          case "previous":
          case "next":
            view.page += action === "previous" ? -1 : 1;
            updateRows();
            element.querySelector("[data-mac-index]")?.focus({ preventScroll: true });
            break;
          case "more-skipped":
            view.skippedLimit += transferPageSize;
            setHtml(element.querySelector("[data-mac-skipped]"), skippedRows(view));
            (element.querySelector("[data-mac-action=more-skipped]") || element.querySelector("[data-mac-skipped]")).focus({ preventScroll: true });
            break;
          case "import":
            Object.assign(view, { mode: "import", preview: null, error: "" });
            dialog.render();
            element.querySelector("[data-mac-action=choose]").focus();
            break;
          case "export":
            view.mode = "export";
            preview();
            break;
          case "choose":
            element.querySelector("[data-mac-file]").click();
            break;
          case "submit":
            submit();
            break;
        }
      });
    },
  });
  dialog.element.querySelector("[data-mac-action=choose]").focus();

  // 只替换可见的这一页；筛选、勾选和换页不重建对话框，也不丢掉其他页的勾选。
  function updateRows() {
    const list = dialog.element.querySelector("[data-mac-rows]");
    setHtml(list, transferRows(view));
    list.scrollTop = 0;
    updateChoice();
  }

  function filter(query) {
    view.query = query.trim().toLowerCase();
    view.matches = view.query ? view.rows.filter((row) => row.search.includes(view.query)) : view.rows;
    view.page = 0;
    updateRows();
  }

  function updateChoice() {
    const element = dialog.element;
    const submit = element.querySelector("[data-mac-action=submit]");
    submit.disabled = !view.selected.size;
    submit.textContent = transferLabel(view);
    for (const box of element.querySelectorAll("[data-mac-index]")) box.checked = view.selected.has(Number(box.dataset.macIndex));
    element.querySelector("[data-mac-count]").textContent = selectionSummary(view);
    const select = element.querySelector("[data-mac-action=select]");
    select.textContent = view.query ? "追加匹配项" : "全选";
    select.disabled = !view.matches.length;
    const only = element.querySelector("[data-mac-action=only]");
    only.hidden = !view.query;
    only.disabled = !view.matches.length;
    element.querySelector("[data-mac-action=clear]").disabled = !view.selected.size;
  }

  async function preview(file) {
    view.busy = true;
    view.preview = null;
    view.error = "";
    dialog.render();
    try {
      if (file && file.size > (1 << 20)) throw new Error("文件不能超过 1 MB");
      await saveQueue;
      if (dialog.closed) return;
      view.preview = await api(file ? "POST" : "GET", "/api/profiles/mac", file ? await file.text() : undefined, controller.signal);
      const importing = view.mode === "import";
      view.rows = view.preview.profiles.map((p, index) => {
        const server = importing ? describeServer(p) : p.pacURL || p.kind.toUpperCase() + " · " + joinHostPort(p.host, p.port);
        const targets = targetsText(importing ? p : { apply_to: p.targets.map((item) => item === "environment" ? "env" : item) });
        const detail = server + " · " + targets;
        return { index, name: p.name, detail, search: (p.name + " " + detail).toLowerCase() };
      });
      Object.assign(view, { selected: new Set(view.rows.map((row) => row.index)), matches: view.rows, page: 0, query: "", skippedLimit: transferPageSize });
    } catch (error) {
      view.error = error.message;
    } finally {
      view.busy = false;
      if (!dialog.closed) {
        dialog.render();
        if (view.preview?.profiles.length) updateChoice();
        const focus = dialog.element.querySelector("[data-mac-search], [data-mac-index]") ||
          dialog.element.querySelector("[data-mac-action=choose], [data-mac-action=close]");
        focus?.focus();
      }
    }
  }

  async function submit() {
    if (!view.preview || !view.selected.size) return;
    const profiles = view.preview.profiles.filter((_, i) => view.selected.has(i));
    if (view.mode === "export") {
      const json = JSON.stringify({ format: 2, profiles }, null, 2);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([json], { type: "application/json" }));
      link.download = "Proxi-Mac.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
      dialog.close(true);
      return;
    }
    view.busy = true;
    view.saving = true;
    dialog.dismissible = false;
    dialog.render();
    try {
      await saveQueue;
      const state = await api("POST", "/api/profiles/mac/append", profiles);
      receiveState(state, { force: true });
      dialog.close(true);
      toast(`已导入 ${profiles.length} 个配置，当前代理保持不变`);
    } catch (error) {
      if (error.state) receiveState(error.state, { force: true });
      view.error = error.message;
    } finally {
      view.busy = false;
      dialog.dismissible = true;
      view.saving = false;
      if (!dialog.closed) {
        dialog.render();
        updateChoice();
        dialog.element.querySelector("[role=alert]")?.focus();
      }
    }
  }
}

function transferLabel(view) {
  return `${view.mode === "import" ? "导入" : "导出"}选中项（${view.selected.size}）`;
}

function selectionSummary(view) {
  if (!view.query) return `已选 ${view.selected.size} / ${view.rows.length} 项`;
  const hidden = view.selected.size - view.matches.filter((row) => view.selected.has(row.index)).length;
  return `匹配 ${view.matches.length} 项` + (hidden ? ` · 另有 ${hidden} 项已选` : "");
}

function transferRows(view) {
  const start = view.page * transferPageSize;
  const total = view.matches.length;
  if (!total) return html`<p class="muted">没有匹配的配置，按 Esc 清除搜索。</p>`;
  return html`
    ${view.matches.slice(start, start + transferPageSize).map((row) => html`
      <label class="checkbox transfer-row">
        <input type="checkbox" data-mac-index="${row.index}" ${view.selected.has(row.index) ? raw("checked") : ""} ${view.busy ? raw("disabled") : ""}>
        <span class="checkbox-text">${row.name}<small>${row.detail}</small></span>
      </label>`)}
    ${total > transferPageSize ? html`<div class="transfer-pages">
      <button class="button" data-mac-action="previous" ${!start ? raw("disabled") : ""}>上一页</button>
      <span class="caption">${view.page + 1} / ${Math.ceil(total / transferPageSize)}</span>
      <button class="button" data-mac-action="next" ${start + transferPageSize >= total ? raw("disabled") : ""}>下一页</button>
    </div>` : ""}`;
}

function skippedRows(view) {
  return html`<strong>已跳过 ${view.preview.skipped.length} 项</strong>
    <ul>${view.preview.skipped.slice(0, view.skippedLimit).map((reason) => html`<li>${reason}</li>`)}</ul>
    ${view.skippedLimit < view.preview.skipped.length ? html`<button class="button" data-mac-action="more-skipped">查看更多</button>` : ""}`;
}

function renderMacProfiles(view) {
  const importing = view.mode === "import";
  const off = view.busy ? raw("disabled") : "";
  return html`
    <div class="dialog-body">
      <h2 class="dialog-title">与 Mac 互传代理配置</h2>
      <div class="segmented" role="group" aria-label="传输方向">
        <button data-mac-action="import" aria-pressed="${importing}" ${off}>从 Mac 导入</button>
        <button data-mac-action="export" aria-pressed="${!importing}" ${off}>导出到 Mac</button>
      </div>
      ${importing ? html`
        <p class="muted">选择 Mac 上 <code>~/Library/Application Support/Proxi/config.json</code> 的副本。仅追加选中的配置，同名项会跳过。已开启配置同步时，新增配置也会同步。</p>
        <input type="file" data-mac-file hidden accept=".json,application/json">
        <button class="button" data-mac-action="choose" ${off}>${icon("folder")}选择文件…</button>`
        : html`<p class="muted">导出 Mac 可读的 JSON，只包含选中的代理配置。文件可能含内网地址和 PAC 网址，请妥善保管。已有 Mac 配置时，请合并 profiles 列表，避免覆盖整个文件。</p>`}
      <p class="caption faint">支持 HTTP、SOCKS5 和 PAC。订阅、登录凭据、自动切换及其他设置不参与互传。</p>
      ${view.error ? html`<div class="infobar danger" role="alert" tabindex="-1">${icon("error")}${view.error}</div>` : ""}
      ${view.busy ? html`<div class="chips" role="status"><span class="spinner"></span>正在处理…</div>` : ""}
      ${view.preview ? html`
        <div class="section-title">${importing ? "导入预览" : "导出预览"}</div>
        ${view.rows.length ? html`
          ${view.rows.length > 6 ? html`<input type="search" data-mac-search class="input" aria-label="搜索配置" placeholder="搜索名称、地址或生效范围" spellcheck="false" value="${view.query}" ${off}>` : ""}
          <div class="transfer-tools">
            <span class="caption muted" data-mac-count role="status">${selectionSummary(view)}</span>
            <button class="button" data-mac-action="select" ${off}>全选</button>
            <button class="button" data-mac-action="only" hidden ${off}>只选匹配项</button>
            <button class="button" data-mac-action="clear" ${off}>清空选择</button>
          </div>
          <div data-mac-rows>${transferRows(view)}</div>` : html`<p class="muted">没有可${importing ? "导入" : "导出"}的配置。</p>`}
        ${view.preview.skipped.length ? html`<div class="preview" data-mac-skipped tabindex="-1">${skippedRows(view)}</div>` : ""}
      ` : ""}
    </div>
    <div class="dialog-footer">
      ${view.preview ? html`<button class="button accent" data-mac-action="submit" ${view.busy || !view.selected.size ? raw("disabled") : ""}>${transferLabel(view)}</button>` : ""}
      <button class="button" data-mac-action="close" ${view.saving ? raw("disabled") : ""}>取消</button>
    </div>`;
}
