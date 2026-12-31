"use strict";

// 浏览器读取用户选中的文件，交给本机服务转换。预览期间不保存、不切换代理。
function openMacProfiles() {
  const view = { mode: "import", preview: null, busy: false, error: "", selected: new Set() };
  const dialog = openDialog({
    className: "wide",
    render: () => renderMacProfiles(view),
    onMount: ({ element }) => {
      element.addEventListener("change", (event) => {
        const target = event.target;
        if (target.matches("[data-mac-file]") && target.files.length) {
          preview(target.files[0]);
        }
        if (target.matches("[data-mac-index]")) {
          const index = Number(target.dataset.macIndex);
          if (target.checked) view.selected.add(index);
          else view.selected.delete(index);
          const submit = element.querySelector("[data-mac-action=submit]");
          submit.disabled = !view.selected.size;
          submit.textContent = transferLabel(view);
        }
      });
      element.addEventListener("click", (event) => {
        const action = event.target.closest("[data-mac-action]")?.dataset.macAction;
        if (!action || view.busy) return;
        switch (action) {
          case "close":
            dialog.close(false);
            break;
          case "import":
            Object.assign(view, { mode: "import", preview: null, error: "" });
            dialog.render();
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

  async function preview(file) {
    view.busy = true;
    view.preview = null;
    view.error = "";
    dialog.render();
    try {
      if (file && file.size > (1 << 20)) throw new Error("文件不能超过 1 MB");
      await saveQueue;
      if (dialog.closed) return;
      view.preview = await api(file ? "POST" : "GET", "/api/profiles/mac", file ? await file.text() : undefined);
      view.selected = new Set(view.preview.profiles.map((_, i) => i));
    } catch (error) {
      view.error = error.message;
    } finally {
      view.busy = false;
      if (!dialog.closed) {
        dialog.render();
        dialog.element.querySelector("[data-mac-index], [data-mac-action=choose]")?.focus();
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
      if (!dialog.closed) dialog.render();
    }
  }
}

function transferLabel(view) {
  return `${view.mode === "import" ? "导入" : "导出"}选中项（${view.selected.size}）`;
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
      ${view.error ? html`<div class="infobar danger" role="alert">${icon("error")}${view.error}</div>` : ""}
      ${view.busy ? html`<div class="chips" role="status"><span class="spinner"></span>正在处理…</div>` : ""}
      ${view.preview ? html`
        <div class="section-title">${importing ? "导入预览" : "导出预览"}<span class="caption muted">可选 ${view.preview.profiles.length} 项</span></div>
        ${view.preview.profiles.map((p, i) => html`
          <label class="checkbox transfer-row">
            <input type="checkbox" data-mac-index="${i}" ${view.selected.has(i) ? raw("checked") : ""} ${off}>
            <span class="checkbox-text">${p.name}<small>${importing ? describeServer(p) : (p.pacURL || p.kind.toUpperCase() + " · " + joinHostPort(p.host,p.port))} · ${importing ? targetsText(p) : targetsText({ apply_to: p.targets.map((item) => item === "environment" ? "env" : item) })}</small></span>
          </label>`)}
        ${view.preview.skipped.length ? html`<div class="preview"><strong>已跳过 ${view.preview.skipped.length} 项</strong><ul>${view.preview.skipped.map((reason) => html`<li>${reason}</li>`)}</ul></div>` : ""}
      ` : ""}
    </div>
    <div class="dialog-footer">
      ${view.preview ? html`<button class="button accent" data-mac-action="submit" ${view.busy || !view.selected.size ? raw("disabled") : ""}>${transferLabel(view)}</button>` : ""}
      <button class="button" data-mac-action="close" ${off}>取消</button>
    </div>`;
}
