#!/usr/bin/env python3
"""设置页的浏览器自动化测试（Playwright + Chromium）。

自动编译并启动开发模式的设置服务（系统设置用内存模拟，带假的 HTTP / SOCKS5 代理），
走一遍首次使用、添加和编辑配置、测速、切换、自动切换、常规设置、诊断、深色模式、健康检查等流程。

用法：python3 tools/ui_test.py [截图目录]
截图目录里的 docs_light.png / docs_dark.png / docs_network.png 就是 README 的截图，README 里用的是它们转成的 WebP
（底色是渐变，PNG 要么太大要么有色带）：PIL 的 Image.save(..., quality=92, method=6)。
"""
import hashlib
import http.server
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), "proxi-ui")
os.makedirs(SHOTS, exist_ok=True)

failures = []


def check(condition, message):
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        failures.append(message)


# 订阅由真实的 mihomo 内核代理：PROXI_CORE 指向内核程序时测完整的订阅流程，否则只检查没有内核时的提示。
CORE = os.environ.get("PROXI_CORE", "")

# 模拟 GitHub 的最新发布接口：版本 99.0.0，附件是一段假的程序内容和它的 SHA256SUMS.txt。
FAKE_PROGRAM = b"fake new version " * 4096
# 最新发布接口被访问的次数，用来确认页面确实检查了更新。
release_checks = {"count": 0}


def start_release_server():
    checksum = hashlib.sha256(FAKE_PROGRAM).hexdigest()
    sums = "".join(f"{checksum}  {name}\n" for name in ("Proxi.exe", "Proxi-arm64.exe")).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            base = f"http://127.0.0.1:{self.server.server_port}"
            if self.path == "/releases/latest":
                release_checks["count"] += 1
                assets = [{"name": name, "browser_download_url": f"{base}/download/program", "size": len(FAKE_PROGRAM)} for name in ("Proxi.exe", "Proxi-arm64.exe")]
                assets.append({"name": "SHA256SUMS.txt", "browser_download_url": f"{base}/download/sums", "size": len(sums)})
                body = json.dumps({"tag_name": "v99.0.0", "html_url": f"{base}/release", "published_at": "2026-10-01T00:00:00Z", "body": "- 新功能一\n- 修复二", "assets": assets}).encode()
            elif self.path == "/download/program":
                time.sleep(0.8)
                body = FAKE_PROGRAM
            elif self.path == "/download/sums":
                body = sums
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/releases/latest"


# 模拟查询出口 IP 的接口（ip.sb 的格式）：连接页打开时会查。
exit_checks = {"count": 0}


def start_exit_ip_server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            exit_checks["count"] += 1
            body = json.dumps({"ip": "203.0.113.7", "country_code": "JP", "country": "Japan", "city": "Tokyo", "isp": "Example ISP"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/geoip"


def start_server(directory):
    # 使用已有的公开地理数据时避免测试期间访问外网；没有提供时仍走正常下载流程。
    geo = os.environ.get("PROXI_GEO_DIR", "")
    if geo:
        os.makedirs(os.path.join(directory, "core"), exist_ok=True)
        for name in ("Country.mmdb", "GeoSite.dat"):
            shutil.copyfile(os.path.join(geo, name), os.path.join(directory, "core", name))
    binary = os.path.join(directory, "proxi-dev.exe" if os.name == "nt" else "proxi-dev")
    subprocess.run(["go", "build", "-o", binary, "."], cwd=ROOT, check=True)
    arguments = [binary, "--dev-settings", f"--dir={directory}", f"--release-api={start_release_server()}", f"--exit-ip-api={start_exit_ip_server()}"]
    if CORE:
        arguments.append(f"--core={CORE}")
    # 去掉 OneDrive 的环境变量：配置同步的测试从「没有找到 OneDrive」开始，自己填同步文件夹。
    environment = {key: value for key, value in os.environ.items() if not key.lower().startswith("onedrive") and key != "PROXI_SYNC_DIR"}
    process = subprocess.Popen(arguments, stdout=subprocess.PIPE, text=True, encoding="utf-8", env=environment)
    info = json.loads(process.stdout.readline())
    return process, info


class Api:
    def __init__(self, url):
        self.base = url.split("/?")[0]
        self.token = url.split("token=")[1]

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method, headers={"X-Token": self.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read() or b"null")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# 模拟机场的订阅：3 个能用的节点（开发模式的假 HTTP 代理）和 2 个连不上的节点，带流量信息和机场名。
def start_subscription_server(http_proxy):
    host, port = http_proxy.rsplit(":", 1)
    dead = free_port()
    nodes = [("香港 01", port), ("香港 02", dead), ("日本 01", port), ("美国 01", dead), ("新加坡 01", port)]
    body = ("proxies:\n" + "".join(f"  - {{name: {json.dumps(name, ensure_ascii=False)}, type: http, server: {host}, port: {node_port}}}\n" for name, node_port in nodes)).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("subscription-userinfo", "upload=2147483648; download=6442450944; total=107374182400; expire=1798761600")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%E6%B5%8B%E8%AF%95%E6%9C%BA%E5%9C%BA")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/api/v1/client/subscribe?token=test"


def start_rules_server():
    """小火箭格式的分流规则：两条直接写的规则、一个引用的规则列表、一条内核不支持的规则。"""
    listing = "".join(f"DOMAIN-SUFFIX,site{index}.example\n" for index in range(20)).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/rules.conf":
                body = (f"[General]\nipv6 = false\n\n[Rule]\nDOMAIN-SUFFIX,google.com,Proxy\nDOMAIN-SUFFIX,ads.example.com,Reject\n"
                        f"RULE-SET,http://127.0.0.1:{self.server.server_port}/proxy.list,PROXY\nUSER-AGENT,Instagram*,PROXY\nFINAL,DIRECT\n").encode()
            elif self.path == "/proxy.list":
                body = listing
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/rules.conf"


def wait_until(predicate, timeout=8.0, interval=0.2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def main():
    directory = tempfile.mkdtemp(prefix="proxi-ui-")
    process, info = start_server(directory)
    api = Api(info["url"])
    config_path = info["config"]
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=os.environ.get("PROXI_BROWSER_CHANNEL") or None)
            context = browser.new_context(viewport={"width": 1120, "height": 800}, device_scale_factor=1, locale="zh-CN", permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
            # 接口拒绝非法输入时返回 400 / 409，检查的订阅或规则地址不能用时返回 502，浏览器会把它们记成控制台错误，这是预期行为。
            expected = ("status of 400", "status of 409", "status of 502")
            page.on("console", lambda message: errors.append(f"console: {message.text}") if message.type == "error" and not any(text in message.text for text in expected) else None)
            run_flows(page, api, info, config_path)
            run_experience_flows(page)
            check(not errors, "没有脚本错误" + ("" if not errors else f"：{errors[:3]}"))
            browser.close()
    finally:
        process.terminate()
    print(f"\n截图：{SHOTS}")
    if failures:
        print(f"{len(failures)} 项失败")
        sys.exit(1)
    print("全部通过")


def run_dns_flows(page, config_path):
    """关闭时能编辑映射，开启后可热加载。统一使用本机 DNS 地址。"""
    dns = lambda: read_config(config_path)["dns"]
    switch = 'button[data-setting="dns.enabled"]'
    page.click("[data-action=dns-add]")
    page.fill("#dns-domain", "EXAMPLE.com.")
    page.fill("#dns-servers", "127.0.0.1:0")
    page.click("[data-action=dns-save]")
    check(wait_until(lambda: "无效" in page.inner_text("[data-dns-error]")), "DNS 映射拒绝错误端口")
    check(page.input_value("#dns-domain") == "EXAMPLE.com." and not dns()["policies"], "保存失败保留输入，配置不变")
    page.fill("#dns-servers", "127.0.0.1:5353，\n[::1]:5353")
    page.click("[data-action=dns-save]")
    page.wait_for_selector(".dialog", state="detached")
    check(not dns()["enabled"] and dns()["policies"] == [{"domain": "example.com", "servers": ["127.0.0.1:5353", "[::1]:5353"]}], "关闭时可添加映射，整理域名和多个 DNS 服务器")
    page.click("[data-action=dns-add]")
    page.fill("#dns-domain", "example.COM")
    page.fill("#dns-servers", "system")
    page.click("[data-action=dns-save]")
    check(wait_until(lambda: "已有 DNS 映射" in page.inner_text("[data-dns-error]")), "重复域名提示编辑原映射")
    page.click(".dialog [data-action=dialog-cancel]")
    page.click("[data-action=dns-edit]")
    page.fill("#dns-domain", "+.corp.example")
    page.fill("#dns-servers", "tls://127.0.0.1:853")
    page.click("[data-action=dns-save]")
    page.wait_for_selector(".dialog", state="detached")
    check(dns()["policies"] == [{"domain": "+.corp.example", "servers": ["tls://127.0.0.1:853"]}], "编辑 DNS 映射替换原条目")
    page.click("[data-action=dns-servers]")
    page.fill("#dns-servers", "127.0.0.1")
    page.fill("#dns-fallback", "")
    page.click("[data-action=dns-save]")
    page.wait_for_selector(".dialog", state="detached")
    page.click(switch)
    check(wait_until(lambda: not page.evaluate("app.saving") and dns()["enabled"] and not dns()["fallback"]), "启用自定义 DNS，允许不填备用服务器")
    shot(page, "11c_dns")
    page.click(switch)
    check(wait_until(lambda: not page.evaluate("app.saving") and not dns()["enabled"]), "关闭自定义 DNS")
    page.click("[data-action=dns-servers]")
    page.click("[data-action=dns-reset]")
    page.click("[data-action=dns-save]")
    page.wait_for_selector(".dialog", state="detached")
    check(dns()["nameservers"] == page.evaluate("app.state.defaults.dns.nameservers") and len(dns()["policies"]) == 1, "恢复 DNS 默认服务器保留映射")
    page.click("[data-action=dns-delete]")
    check(wait_until(lambda: not dns()["policies"] and not page.evaluate("app.saving")), "删除 DNS 映射")


def run_mac_flows(page, api):
    sample = {"format": 2, "profiles": [
        {"kind": "http", "name": "办公环境", "host": "test.invalid", "port": 3128, "targets": ["environment", "git"]},
        {"kind": "socks5", "name": "需登录", "host": "::1", "port": 1080, "hasPassword": True},
        {"kind": "pac", "name": "办公脚本", "pacURL": "https://test.invalid/test.pac", "targets": ["system"]},
    ]}
    page.click("[data-action=mac-profiles]")
    batch = {"format": 2, "profiles": [dict(sample["profiles"][0], name=f"Proxy {i:03d}") for i in range(96)]}
    page.set_input_files("[data-mac-file]", {"name": "list.json", "mimeType": "application/json", "buffer": json.dumps(batch).encode()})
    page.wait_for_selector("[data-mac-search]")
    check(page.locator("[data-mac-index]").count() == 32 and "96" in page.inner_text("[data-mac-action=submit]"), "大批配置只排版一页，选择覆盖全部页")
    page.click("[data-mac-action=clear]")
    check(page.is_disabled("[data-mac-action=submit]"), "清空选择后不可提交")
    page.check("[data-mac-index='1']")
    page.click("[data-mac-action=next]")
    page.check("[data-mac-index='33']")
    page.click("[data-mac-action=previous]")
    check(page.is_checked("[data-mac-index='1']") and "2" in page.inner_text("[data-mac-action=submit]"), "跨页保留已选配置")
    search = page.locator("[data-mac-search]")
    search.fill("proxy 09")
    check(page.locator("[data-mac-index]").count() == 6 and "另有 2 项" in page.inner_text("[data-mac-count]"), "按名称筛选时说明匹配项之外仍选中的数量")
    page.click("[data-mac-action=only]")
    check("6" in page.inner_text("[data-mac-action=submit]") and not page.locator("[data-mac-index]:not(:checked)").count(), "只选搜索结果时移除未匹配的隐藏项")
    shot(page, "mac_profiles_search")
    search.fill("unknown.invalid")
    check(page.is_disabled("[data-mac-action=only]"), "搜索为空时不误清已选项")
    search.press("Escape")
    check(search.input_value() == "" and page.locator("[data-mac-index]").count() == 32, "Esc 先清搜索再关闭对话框")
    search.press("ArrowDown")
    check(page.locator("[data-mac-index='0']:focus").count() == 1, "从搜索框按下方向键移到第一行")
    page.click("[data-mac-action=import]")
    check("6" in page.inner_text("[data-mac-action=submit]"), "重复点击当前传输方向不丢失预览")
    page.set_input_files("[data-mac-file]", {"name": "config.json", "mimeType": "application/json", "buffer": json.dumps(sample).encode()})
    page.wait_for_selector("[data-mac-index]")
    check(page.locator("[data-mac-index]").count() == 2 and "需要登录" in page.inner_text(".dialog"), "互传预览列出可导入项并说明跳过原因")
    initial = api.call("GET", "/api/state")["config"]
    check(not initial["profiles"], "预览不修改本机配置")
    page.uncheck("[data-mac-index='1']")
    shot(page, "mac_profiles")
    # 保留导入前的状态请求，等导入完成后再返回。
    held = []
    page.evaluate("clearTimeout(pollTimer)")
    page.route("**/api/state", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/state", timeout=5000):
        page.evaluate("() => { window.oldPoll = refreshState(true); }")
    if not wait_until(lambda: bool(held) or page.wait_for_timeout(20)):
        raise RuntimeError("没有收到导入前的状态请求")
    stale = held[0].fetch()
    page.click("[data-mac-action=submit]")
    page.wait_for_selector(".dialog", state="detached")
    held[0].fulfill(response=stale)
    page.evaluate("window.oldPoll")
    check(page.evaluate("app.config.profiles.length") == 1, "延迟到达的旧状态不会覆盖刚导入的配置")
    saved = api.call("GET", "/api/state")
    check(len(saved["config"]["profiles"]) == 1 and saved["status"]["state"] == "off" and saved["config"]["profiles"][0]["apply_to"] == ["env", "git"], "只追加选中配置，不自动使用")
    page.click("[data-action=mac-profiles]")
    page.click("[data-mac-action=export]")
    page.wait_for_selector("[data-mac-index]")
    with page.expect_download() as file:
        page.click("[data-mac-action=submit]")
    exported = json.loads(file.value.path().read_text(encoding="utf-8"))
    check(set(exported) == {"format", "profiles"} and exported["profiles"][0]["targets"] == ["environment", "git"], "导出文件只含 Mac 配置列表")
    api.call("PUT", "/api/config", initial)
    page.reload()
    page.wait_for_selector(".empty")
    page.click("[data-page=monitor]")
    page.wait_for_selector("[data-monitor-table]")
    check(wait_until(lambda: page.evaluate("Boolean(monitor.sample)")), "网络监控可单独读取整机计数器")
    page.click("[data-action=monitor-pause]")
    check("已暂停" in page.inner_text("[data-monitor-metrics]"), "监控暂停并保留当前画面")
    # 注入固定的两次累计值，检查同名应用合计、速度换算、筛选和排序。
    page.evaluate("""() => {
      const a = {running:true,core_time:1000,connections:[{id:"a",process:"A.exe",upload:512,download:0}]};
      const b = {running:true,core_time:3000,connections:[
        {id:"a",process:"A.exe",upload:1536,download:0},
        {id:"b",process:"A.exe",upload:1024,download:0},
        {id:"c",process:"B.exe",upload:20,download:4096},
        {id:"d",process:"idle.exe",upload:0,download:0},
      ]};
      monitor.applications = applicationRates(a,b);
      renderMonitorData();
    }""")
    check("B.exe" in page.inner_text(".monitor-table tbody tr >> nth=0") and "idle" not in page.inner_text(".monitor-table"), "按总活动量排序，默认隐藏空闲应用")
    page.select_option("#monitor-sort", "upload")
    first = page.inner_text(".monitor-table tbody tr >> nth=0")
    check("A.exe" in first and "1.00 KB/s" in first and "2" in first, "同名进程合并，按上传速度排序")
    page.uncheck("#monitor-active")
    shot(page, "monitor")
    page.fill("#monitor-search", "IDLE")
    check(page.locator(".monitor-table tbody tr").count() == 1 and "idle.exe" in page.inner_text(".monitor-table"), "搜索应用名称忽略大小写")
    page.keyboard.press("Control+f")
    check(page.evaluate("document.activeElement.id === 'monitor-search' && document.activeElement.selectionEnd === 4"), "快捷键聚焦并全选搜索内容")
    page.keyboard.press("Escape")
    check(page.input_value("#monitor-search") == "" and page.locator(".monitor-table tbody tr").count() == 3, "清空搜索后恢复全部应用")
    stable = page.evaluate("""() => {
      const field = document.activeElement;
      const table = document.querySelector("[data-monitor-table]");
      const observer = new MutationObserver(() => {});
      observer.observe(table, {subtree:true, childList:true, attributes:true, characterData:true});
      for (let i=0; i<5; i++) { renderPage({fromPoll:true}); renderMonitorData(); }
      const unchanged = field === document.activeElement && field.isConnected && observer.takeRecords().length === 0;
      observer.disconnect();
      return unchanged;
    }""")
    check(stable, "轮询保留空搜索框焦点，相同样本不改动表格")
    page.focus("[data-monitor-sort=download]")
    page.keyboard.press("Enter")
    check(page.input_value("#monitor-sort") == "download" and page.locator("th[aria-sort=descending] button:focus").count() == 1 and "B.exe" in page.inner_text(".monitor-table tbody tr >> nth=0"), "键盘操作表头同步排序和焦点")
    page.evaluate("""() => {
      const connections = Array.from({length: 110}, (_, i) => ({id:String(i),process:"App"+i+".exe",upload:1,download:110-i}));
      monitor.applications = applicationRates({running:true,core_time:1,connections:[]},{running:true,core_time:1001,connections});
      renderMonitorData();
    }""")
    check(page.locator(".monitor-table tbody tr").count() == 50 and "110" in page.inner_text("#monitor-count"), "应用较多时只渲染第一批")
    page.click("#monitor-more")
    check(page.locator(".monitor-table tbody tr").count() == 100, "按需显示下一批应用")
    page.fill("#monitor-search", "App109")
    check(page.locator(".monitor-table tbody tr").count() == 1 and "App109.exe" in page.inner_text(".monitor-table") and not page.is_visible("#monitor-more"), "搜索包含还未显示的应用")
    page.click("[data-action=monitor-pause]")
    page.click("[data-page=proxies]")
    check(page.evaluate("!monitor.sample && !monitor.request && monitor.applications.length===0"), "离开页面时取消监控请求并释放样本")
    page.click(".choice[data-action=add]")
    page.fill(".dialog [data-field=host]", "127.0.0.1:8080")
    held = []
    page.route("**/api/test", lambda route: held.append(route))
    page.click(".dialog [data-action=dialog-test]")
    check(wait_until(lambda: (page.wait_for_timeout(10) or len(held)) > 0), "测试连接请求已发出")
    page.fill(".dialog [data-field=port]", "8081")
    check(page.is_enabled(".dialog [data-action=dialog-test]") and not page.inner_text(".dialog [data-test-result]"), "编辑地址后可立即重测并清空旧状态")
    held.pop().fulfill(json={"ok": True, "message": "迟到的结果"})
    page.wait_for_timeout(80)
    check("迟到的结果" not in page.inner_text(".dialog") and not page.locator("#blocker").count(), "旧结果不覆盖新输入，取消测试不会误报断开")
    page.unroute("**/api/test")
    page.keyboard.press("Escape")


def check_diagnostic_privacy(page, feedback):
    """恶意配置、日志、原始错误和未知枚举都不能进入可分享摘要或反馈链接。"""
    sample = page.evaluate(r"""() => {
      const {state, config, log, diagnostics} = app;
      const secret = "alice-设备-private.local-203.0.113.8-C:\\Users\\alice-https://user:token@private.local/feed?key=abc";
      try {
        app.state = {...state, platform:"windows", architecture:"arm64", windows_build:26100, version:"2.8.1",
          status:{state:"on", node:secret, profile:secret, health_message:secret}};
        app.config = {profiles:[{name:secret, server:secret, subscription:secret, apply_to:[secret]}]};
        app.diagnostics = {system:{server:secret}, system_error:secret, last_crash:secret, connections:[secret]};
        app.log = "time=0 level=ERROR msg=discard\n" + ("time=203.0.113.8 level=INFO msg=代理内核已启动 node=" + secret + "\n").repeat(198)
          + "time=0 level=ERROR msg=" + secret + "\ntime=0 level=WARN msg=" + secret + "\n";
        const summary = diagnosticsText();
        app.diagnostics = {system:{proxy_enabled:false, pac_enabled:false}};
        const terminal = diagnosticsText();
        const website = diagnoseSummary({url:secret, report:secret, subscription:secret, verdict:{headline:secret}, rows:[
          {id:"direct", outcome:"fail", title:secret, summary:secret, detail:secret},
          {id:"dns", outcome:"pass", title:secret}, {id:"status", outcome:secret}, {id:secret, outcome:"warn"},
        ]});
        const issue = new URL(feedbackURL()).searchParams.get("body");
        Object.assign(app.state, {version:"2.8.1&" + secret, windows_build:secret, architecture:secret});
        return {summary, terminal, website, issue, invalid:systemVersionLine(), invalidURL:new URL(feedbackURL()).searchParams.get("body")};
      } finally {
        Object.assign(app, {state, config, log, diagnostics});
      }
    }""")
    version = "Proxi 2.8.1 · Windows Build 26100 · arm64"
    check(sample["summary"] == version + "\nProxi 状态：已开启 · 系统代理：未知 · PAC：未知\n最近日志（最多 200 行）：信息 198 · 警告 1 · 错误 1\n有意外退出记录", "诊断只保留环境、固定状态和最近 200 行的级别计数")
    check("Proxi 状态：已开启 · 系统代理：关 · PAC：关" in sample["terminal"], "仅命令行开启时仍按实际状态显示系统开关")
    check(sample["website"] == "Proxi 网址诊断（脱敏摘要）\n" + version + "\n域名解析：通过\n直接访问：失败", "网址摘要只用已知检查项和结果，忽略自由文本")
    check(sample["invalid"] == "Proxi 版本未知 · Windows" and version in sample["issue"] and sample["issue"].replace(version, sample["invalid"]) == sample["invalidURL"] and all(s not in sample["issue"] for s in ("alice", "203.0.113.8", "最近日志", "直接访问", "系统代理")), "反馈链接只允许有效的版本、系统和架构")
    opened = []
    def capture(route):
        opened.append(route.request.post_data_json)
        route.fulfill(json={})
    page.route("**/api/open-url", capture)
    try:
        page.evaluate("navigator.clipboard.writeText('未复制')")
        page.click("[data-action=preview-diagnostics]")
        preview = page.text_content(".diagnostic-preview")
        check(page.evaluate("navigator.clipboard.readText()") == "未复制" and not opened, "预览不会写剪贴板或启动反馈")
        page.click("[data-copy-preview]")
        page.wait_for_selector(".diagnostic-preview", state="detached")
        check(page.evaluate("navigator.clipboard.readText()") == preview and not opened, "只复制预览的摘要，不自动发送")
        page.click(".report-actions [data-action=open-url]")
        check(wait_until(lambda: bool(opened) or page.wait_for_timeout(20)) and opened == [{"url": feedback}], "点击反馈后只请求打开版本预填链接")
    finally:
        page.unroute("**/api/open-url")


def check_url_summary(page, info):
    page.click("[data-action=preview-url-summary]")
    summary = page.text_content(".diagnostic-preview")
    check("直接访问" in summary and "经代理访问：通过" in summary and all(secret not in summary for secret in (info["test_url"], info["http_proxy"], "本机代理", "127.0.0.1")), "网址诊断摘要不含网址、地址、原始错误或配置名")
    page.keyboard.press("Escape")
    page.click("[data-action=copy-url-summary]")
    check(wait_until(lambda: page.evaluate("navigator.clipboard.readText()") == summary), "复制网址摘要与预览一致")
    button = page.locator("[data-action=diagnose-action][data-kind=copy_report]")
    check(button.inner_text() == "查看完整报告（含网址）", "完整报告按钮提前说明含网址")
    button.click()
    check(info["test_url"] in page.text_content(".diagnostic-preview") and "请勿公开分享" in page.inner_text(".dialog") and page.locator("[data-close-preview]:focus").count() == 1, "完整报告明确提示隐私风险并默认聚焦关闭")
    page.keyboard.press("Escape")
    check(page.evaluate("navigator.clipboard.readText()") == summary, "取消完整报告不会覆盖已复制的摘要")


def run_profile_flows(page):
    """模拟大量配置，拦截测速请求，检查原始序号、取消和刷新时的焦点。"""
    profiles = [{"id": f"item-{i}", "name": f"线路 {i:03}", "server": f"127.0.0.1:{8000 + i}",
                 "color": "#0a63c4", "apply_to": ["git"] if i % 2 else ["system"]} for i in range(101)]
    profiles[-1]["subscription"] = "https://private.invalid/token-private"
    profiles[-1]["node"] = "日本 01"
    pending = []
    page.route("**/api/test", lambda route: pending.append(route))
    try:
        page.evaluate("""items => {
            clearTimeout(pollTimer);
            app.config.profiles = items;
            app.config.profile_hotkeys = "Alt+Ctrl";
            app.state.status = {...app.state.status, state: "on", profile: "线路 099", applied: ["git"]};
            goto("proxies");
        }""", profiles)
        field = ".profile-query"
        page.wait_for_selector(field)
        check(page.locator(".profile").count() == 24, "长配置列表只绘制第一页")
        page.click("[data-action=profile-current]")
        check(page.locator(".profile.active button:focus").count() == 1, "可定位到末页正在使用的配置")
        page.keyboard.press("Control+f")
        check(page.locator(field + ":focus").count() == 1, "Ctrl+F 聚焦配置搜索框")
        page.fill(field, "token-private")
        check(not page.locator(".profile").count() and page.is_disabled("[data-action=test-all]"), "搜索不匹配订阅密钥，无结果不能误测速")
        page.fill(field, "日本")
        check(page.locator(".profile").get_attribute("data-profile-id") == "item-100", "按订阅节点名搜索所有页")
        page.click("[data-action=test-all]")
        check(page.evaluate("!profileBatch && !app.latency['item-100']") and not pending, "不把当前代理的测速结果记给未启用的订阅")
        page.fill(field, "GIT 8007")
        check(page.locator(".profile").get_attribute("data-profile-id") == "item-7" and
              page.inner_text(".profile kbd") == "Alt+Ctrl+8", "可组合搜索地址和生效范围，快捷键仍按原序号显示")
        page.keyboard.press("ArrowDown")
        check(page.locator(".profile [data-action=use]:focus").count() == 1, "按向下键进入首个匹配项，不自动切换配置")
        page.keyboard.press("Escape")
        check(not page.input_value(field) and page.locator(".profile").count() == 24, "按 Esc 清空搜索并回到第一页")
        page.keyboard.press("PageDown")
        check(page.locator(".profile").first.get_attribute("data-profile-id") == "item-24", "PageDown 可切换配置列表页")
        page.fill(field, "git")
        page.click("[data-action=test-all]")
        page.focus(field)
        page.evaluate("window.savedQuery = document.activeElement")
        check(wait_until(lambda: len(pending) >= 6 or page.wait_for_timeout(20)) and
              page.evaluate("Object.values(app.latency).filter(v => v.running).length === 6"), "首批启动六项测速")
        check(len(pending) == 6 and all(int(r.request.post_data_json["profile"].split()[-1]) % 2 for r in pending), "只测速搜索匹配项，同时最多六个请求")
        pending[0].fulfill(json={"ok": True, "millis": 23})
        page.wait_for_selector(".profile .latency .badge.success")
        check(page.evaluate("document.activeElement === window.savedQuery") and page.input_value(field) == "git", "测速返回时不打断输入或重建搜索框")
        page.click("[data-action=test-all]")
        for route in pending[1:]:
            route.fulfill(json={"ok": True, "millis": 42})
        page.wait_for_timeout(80)
        check(page.evaluate("!profileBatch && !Object.values(app.latency).some(v => v.running)") and len(pending) <= 7,
              "取消测速会终止在途请求并停止排队")
        check(page.locator(".profile .latency .badge.success").count() == 1, "取消后保留已完成的结果")
        check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "紧凑窗口的配置页无需横向滚动")
        page.evaluate("delete window.savedQuery")
        # 用十个任务占满六个并发位置，等待中修改后四项，确保旧队列不会对新地址发起测速。
        pending.clear()
        page.fill(field, "线路 00")
        page.click("[data-action=test-all]")
        check(wait_until(lambda: len(pending) >= 6 or page.wait_for_timeout(20)), "可在取消后重新开始测速")
        page.evaluate("""() => {
            app.config = clone(app.config);
            for (const p of app.config.profiles.slice(6, 10)) p.server = "127.0.0.1:5555";
        }""")
        for route in pending[:6]:
            route.fulfill(json={"ok": True, "millis": 12})
        check(wait_until(lambda: page.evaluate("!profileBatch")) and len(pending) == 6, "配置地址变更时跳过队列中的旧任务")
        page.focus(field)
        page.evaluate("""() => {
            const query = document.activeElement;
            query.setSelectionRange(1, 3);
            window.savedQuery = query;
            app.state.config = clone(app.config);
            receiveState({...app.state, speed: {mode:"core", ready:true, upload:256, download:512}}, {fromPoll:true});
        }""")
        check(page.evaluate("document.activeElement === window.savedQuery") and "512" in page.inner_text(".hero-speed"),
              "实时网速刷新保留搜索框和输入焦点")
        page.evaluate("""() => {
            const state = clone(app.state);
            state.config.profiles.shift();
            receiveState(state, {fromPoll:true});
            delete window.savedQuery;
        }""")
        check(not page.locator('[data-profile-id="item-0"]').count() and
              page.evaluate("document.activeElement.selectionStart === 1 && document.activeElement.selectionEnd === 3"),
              "搜索时同步外部配置变化并保留选区")
        check(page.evaluate("""() => {
            const active = {...app.state.status, profile:"线路 100", node:"日本 01"};
            receiveState({...app.state, status:active}, {fromPoll:true});
            app.latency["item-100"] = {ok:true, millis:38};
            receiveState({...app.state, status:{...active, node:"日本 02"}}, {fromPoll:true});
            return !app.latency["item-100"] && app.latency["item-1"]?.millis === 12;
        }"""), "订阅自动切换节点后只清除订阅的旧延迟")
    finally:
        page.unroute("**/api/test")


def run_connection_flows(page):
    """连接页用固定的两份快照模拟刷新和断开，不依赖内核或公网出口查询。"""
    records = [{"id": f"id-{i}", "host": f"app-{i}.example", "process": f"test{i}.exe", "port": "443",
                "network": "TCP", "chains": ["DIRECT"], "rule": "Match", "upload": 1, "download": i,
                "start": "2026-11-01T00:00:00Z"} for i in range(500)]
    view = {"active": records, "active_total": 531, "recent": records[:200], "running": True, "session": {},
            "traffic": {"outbounds": []}, "exit": {"proxy": {"error": "离线"}, "direct": {"error": "离线"}}}
    close = []
    page.route("**/api/connections", lambda route: route.fulfill(json=view))
    page.route("**/api/connections/close", lambda route: close.append(route))
    try:
        page.click("[data-page=connections]")
        active = "[data-connections=active]"
        recent = "[data-connections=recent]"
        search = "[data-focus=connections-filter]"
        page.wait_for_selector(f"{active} .connection")
        check(page.locator(f"{active} .connection").count() == 40 and "531" in page.inner_text(active), "连接按页展示并说明实际连接总数")
        page.click(f"{recent} [data-step='1']")
        check("app-40.example" in page.inner_text(recent) and "app-0.example" in page.inner_text(active), "最近和进行中的连接独立翻页")
        page.keyboard.press("Control+f")
        kept = page.evaluate("""() => {
            const input = document.activeElement;
            const row = document.querySelector(".connection");
            const next = clone(app.connections);
            next.active[0].download += 10000;
            receiveConnections(next);
            return input.matches("[data-focus=connections-filter]") && document.activeElement === input && row.isConnected && row.innerText.includes("9.8 KB");
        }""")
        check(kept, "刷新流量保留空搜索框焦点和原来的连接行")
        page.fill(search, "TEST499")
        check(page.locator(f"{active} .connection").count() == 1 and "app-499.example" in page.inner_text(active), "搜索覆盖所有收到的连接，忽略程序名大小写")
        page.fill(search, "app-1.example")
        page.click(f"{active} [data-action=connection-menu]")
        # 菜单打开期间列表顺序变化，断开仍应使用原来那条连接的 id。
        page.evaluate("() => { const view = clone(app.connections); view.active.reverse(); receiveConnections(view); }")
        page.click(".menu-item:has-text('断开这条连接')")
        check(wait_until(lambda: bool(close) or page.wait_for_timeout(20)) and close[0].request.post_data_json == {"id": "id-1"}, "刷新重排后断开操作仍指向所选连接")
        check(page.is_disabled(f"{active} [data-action=connection-menu]") and "正在断开" in page.inner_text("[data-connection-status]"), "等待断开时反馈状态并阻止重复操作")
        view["active"] = [r for r in records if r["id"] != "id-1"]
        view["active_total"] -= 1
        close.pop().fulfill(json=view)
        check(wait_until(lambda: page.locator(f"{active} .connection").count() == 0 and "app-1.example" in page.inner_text(recent)), "断开后保留筛选条件和最近记录")
        page.click(f"{recent} [data-action=connection-menu]")
        check(not page.locator(".menu-item:has-text('断开这条连接')").count(), "最近记录菜单没有断开操作")
        page.keyboard.press("Escape")
        check(page.locator(f"{recent} [data-action=connection-menu]:focus").count() == 1, "关闭菜单后焦点回到原来那条记录")
        page.click("[data-page=proxies]")
        check(page.evaluate("!app.connections && !connectionRequest"), "离开连接页释放快照和在途查询")
    finally:
        page.unroute("**/api/connections")
        page.unroute("**/api/connections/close")


def run_node_flows(page):
    """使用模拟节点覆盖跨页筛选、输入法、排序和定位，无需订阅或访问网络。"""
    nodes = [{"name": f"香港 {i:03}", "type": "HTTP", "tested": True, "alive": True, "delay": 1000 - i}
             for i in range(1000)]
    selected = nodes[-1]["name"]
    pattern = "**/api/subscriptions/*/nodes"
    page.route(pattern, lambda route: route.fulfill(json={"nodes": nodes, "selected": selected}))
    try:
        page.evaluate("() => { openNodesDialog(app.config.profiles[0].id); }")
        search = ".dialog [data-focus=node-search]"
        page.wait_for_selector(search)
        check(page.locator(".node").count() == 51 and "1–50 / 1000" in page.inner_text(".node-results"), "千条节点仅挂载当前页和自动选择")
        page.click("[data-action=nodes-current]")
        check(page.locator(".node:focus").get_attribute("data-node") == selected, "可直接定位到未在本页的已选节点")
        page.keyboard.press("Control+f")
        check(page.locator(search + ":focus").count() == 1, "Ctrl+F 从末页返回搜索")
        page.fill(search, "998")
        check(page.locator(".node").count() == 1 and "998" in page.inner_text(".node"), "节点搜索包含当前页之外的结果")
        page.dispatch_event(search, "keydown", {"key": "Escape", "isComposing": True})
        check(page.input_value(search) == "998", "输入法组词期间 Esc 不清空搜索也不关闭对话框")
        page.keyboard.press("Escape")
        check(not page.input_value(search) and page.locator(".node").count() == 51, "Esc 先清空搜索并回第一页")
        page.keyboard.press("PageDown")
        check(page.locator(".node:focus").get_attribute("data-node") == "香港 050", "节点列表 PageDown 聚焦下一页首项")
        page.keyboard.press("ArrowUp")
        check(page.locator(".node:focus").get_attribute("data-node") == "香港 049", "节点列表向上能回到前一页末项")
        page.click("[data-action=nodes-sort]")
        check(page.locator(".node").nth(1).get_attribute("data-node") == selected, "按延迟在全部节点中排序后分页")
        check(page.locator(".dialog-body").evaluate("body => body.scrollWidth <= body.clientWidth"), "节点翻页在小窗口无需横向滚动")
        page.keyboard.press("Escape")
        check(not page.locator(".dialog").count(), "无搜索词时 Esc 关闭节点对话框")
    finally:
        page.unroute(pattern)


def run_experience_flows(page):
    """用独立配置模拟慢操作、保存排队和失败，检查用户能看到的反馈。"""
    process, info = start_server(tempfile.mkdtemp(prefix="proxi-experience-"))
    api = Api(info["url"])
    def request_arrived(queue):
        # 等待网络回调时继续处理浏览器事件，不能只用 Python 的 sleep。
        page.wait_for_timeout(20)
        return len(queue) == 1
    try:
        config = api.call("GET", "/api/state")["config"]
        config["profiles"] = [{"name": "体验走查", "server": info["http_proxy"], "color": "#16a34a", "apply_to": ["system"]}]
        api.call("PUT", "/api/config", config)
        page.set_viewport_size({"width": 1120, "height": 800})
        page.goto(info["url"])
        page.wait_for_selector(".profile")

        pending = []
        page.route("**/api/on", lambda route: pending.append(route))
        page.click(".hero-switch")
        check(wait_until(lambda: request_arrived(pending)), "开启操作提交后立即进入等待状态")
        check(page.is_disabled(".hero-switch") and page.is_disabled(".nav-status .switch"), "处理期间两个代理开关均不能重复点击")
        check("正在开启代理" in page.inner_text(".hero-title"), "慢操作明确显示正在做什么")
        page.evaluate("actions.toggle()")
        check(len(pending) == 1, "重复操作只提交一次请求")
        route = pending.pop()
        route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "本次走查模拟开启失败"}))
        check(wait_until(lambda: not page.is_disabled(".hero-switch")), "操作失败后自动恢复按钮")
        check("操作失败" in page.inner_text("#toasts"), "操作失败有明确反馈")
        page.unroute("**/api/on")
        page.click(".hero-switch")
        check(wait_until(lambda: api.call("GET", "/api/state")["status"]["state"] == "on" and not page.evaluate("app.busy")), "失败后可以重新开启")
        check(page.locator('.toast[data-key="proxy-operation"]').count() == 0, "重试开启后清理已经过时的操作失败提示")

        warning = page.evaluate("""() => {
          const original = app.state.status;
          app.state.status = { ...original, health: 'down', health_message: '走查模拟连接异常' };
          renderNav(); renderPage();
          const result = { title: document.querySelector('.hero-title').textContent, nav: document.querySelector('.nav-status-title').textContent };
          app.state.status = original; renderNav(); renderPage();
          return result;
        }""")
        check(warning["title"] == "代理连接异常" and warning["nav"] == "代理连接异常", "开启设置与连接异常分别表达，主页面和侧栏状态一致")

        page.click("[data-page=general]")
        page.click('button[data-setting="floating_widget.enabled"]')
        check(wait_until(lambda: read_config(info["config"])["floating_widget"]["enabled"]), "悬浮网速按钮可以从设置开启")
        check(page.locator(".floating-preview").count() == 1, "设置里提供悬浮按钮的外观预览")
        page.click('[data-action="reset-floating"]')
        check(wait_until(lambda: not read_config(info["config"])["floating_widget"]["positioned"]), "悬浮位置可以重置")
        page.click('button[data-setting="floating_widget.enabled"]')
        check(wait_until(lambda: not read_config(info["config"])["floating_widget"]["enabled"]), "悬浮按钮可以关闭")
        held = []
        page.route("**/api/config", lambda route: held.append(route))
        page.focus("select[data-setting=notify_seconds]")
        page.select_option("select[data-setting=notify_seconds]", "8")
        check(wait_until(lambda: request_arrived(held)), "第一项修改开始保存")
        page.wait_for_selector('.toast[data-key="config-save"]')
        check("正在保存" in page.inner_text('.toast[data-key="config-save"]'), "保存较慢时页面下方也能看到进度")
        page.focus("select[data-setting=startup_action]")
        page.select_option("select[data-setting=startup_action]", "off")
        first = held.pop(0)
        first.fulfill(response=first.fetch())
        check(wait_until(lambda: request_arrived(held)), "后续修改按顺序保存")
        check(page.evaluate("app.saving") and page.locator("[data-save-status=saving]").count() == 1, "队列没完成时始终显示正在保存")
        check(page.input_value("select[data-setting=startup_action]") == "off", "前一项保存返回不会盖掉后一项的选择")
        check(page.evaluate("document.activeElement.dataset.setting") == "startup_action", "保存和轮询更新后仍保留下拉框焦点")
        page.focus("select[data-setting=settings_window]")
        page.select_option("select[data-setting=settings_window]", "browser")
        second = held.pop(0)
        second.fulfill(response=second.fetch())
        check(wait_until(lambda: request_arrived(held)), "前一项返回时继续修改也会加入保存")
        third = held.pop(0)
        third.fulfill(response=third.fetch())
        check(wait_until(lambda: page.locator("[data-save-status=saved]").count() == 1), "全部完成后明确显示已保存并生效")
        check(page.locator('.toast[data-key="config-save"]').count() == 1 and "已保存" in page.inner_text('.toast[data-key="config-save"]'), "连续修改合并为一条可见的保存结果")
        saved = read_config(info["config"])
        check(saved["notify_seconds"] == 8 and saved["startup_action"] == "off" and saved["settings_window"] == "browser", "快速连续修改三项均完整保存")

        page.focus("select[data-setting=notify_seconds]")
        page.select_option("select[data-setting=notify_seconds]", "3")
        check(wait_until(lambda: request_arrived(held)), "新的修改进入保存状态")
        failed = held.pop()
        failed.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "本次走查模拟保存失败"}))
        check(wait_until(lambda: page.locator("[data-save-status=error]").count() == 1), "保存失败有持续可见的提示")
        check(page.input_value("select[data-setting=notify_seconds]") == "8", "保存失败后显示实际保留的设置")
        page.unroute("**/api/config")
        page.select_option("select[data-setting=notify_seconds]", "3")
        check(wait_until(lambda: page.locator("[data-save-status=saved]").count() == 1), "失败后重试可成功保存")
        check("没有保存" not in page.inner_text("#toasts"), "保存重试成功后不再保留旧的失败提示")
        page.click("[data-action=set-theme][data-value=dark]")
        check(wait_until(lambda: page.evaluate("!app.saving")), "主题保存完成")
        check(page.evaluate("document.activeElement.dataset.value") == "dark", "保存后主题按钮焦点仍在选择的选项")
        check(page.locator('.toast[data-key="config-save"]').evaluate("element => { const r = element.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }"), "滚动到设置页面下方时保存结果仍在可见区域")
        shot(page, "17_saved_feedback")

        page.set_viewport_size({"width": 720, "height": 640})
        for name in ["proxies", "network", "general", "system", "about"]:
            page.click(f"[data-page={name}]")
            check(not page.evaluate("document.documentElement.scrollWidth > innerWidth"), f"紧凑窗口的 {name} 页面无需横向滚动")
        run_connection_flows(page)
        run_node_flows(page)
        run_profile_flows(page)
    finally:
        page.unroute("**/api/on")
        page.unroute("**/api/config")
        process.terminate()


def shot(page, name):
    time.sleep(0.3)
    page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))


def read_config(path):
    # Windows 替换文件时读取可能短暂被拒绝；不吞掉 JSON 错误，半份配置仍会让测试失败。
    for attempt in range(8):
        try:
            with open(path, encoding="utf-8-sig") as source:
                text = source.read()
            break
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.01)
    return json.loads("\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//")))


def run_flows(page, api, info, config_path):
    # ---------- 首次使用 ----------
    page.goto(info["url"])
    page.wait_for_selector(".empty")
    check("token" not in page.url, "token 从地址栏移除")
    check(page.title() == "Proxi 设置", "窗口标题与程序查找设置窗口用的标题一致")
    check(page.locator(".choice").count() == 4, "空状态提供四种添加方式（含机场订阅）")
    shot(page, "01_empty")
    run_mac_flows(page, api)

    # ---------- 自动检测并添加 ----------
    page.click(".choice[data-action=detect]")
    page.wait_for_selector(".dialog [data-action=detect-add]", timeout=10000)
    check(page.locator(".dialog [data-action=detect-add]").count() == 2, "检测到假的 HTTP 和 SOCKS5 代理")
    check("dev-http-proxy" in page.inner_text(".dialog .setting >> nth=0"), "HTTP 代理排在前面")
    shot(page, "02_detect")
    page.click(".dialog .setting:has-text('dev-http-proxy') [data-action=detect-add]")
    page.wait_for_selector(".dialog [data-field=name]")
    check(page.input_value(".dialog [data-field=port]") == info["http_proxy"].split(":")[1], "检测结果预填到编辑框")
    check(page.is_checked(".dialog [data-field=useAfterSave]"), "首次添加默认保存后立即使用")
    page.click(".dialog [data-action=dialog-save]")
    page.wait_for_selector(".profile.active", timeout=10000)
    state = api.call("GET", "/api/state")
    check(state["status"]["state"] == "on", "保存后代理已开启")
    system = api.call("GET", "/api/dev/system")
    check(system["system"]["proxy_enabled"] and system["system"]["server"] == info["http_proxy"], "系统代理指向检测到的地址")
    check(len(read_config(config_path)["profiles"]) == 1, "配置写入配置文件")

    # ---------- 手动添加：校验 ----------
    page.click(".section-title [data-action=add]")
    page.wait_for_selector(".dialog [data-field=name]")
    page.click(".dialog [data-action=dialog-save]")
    check("起个名字" in page.inner_text(".dialog [data-error=name]"), "名称为空时提示")
    check("地址" in page.inner_text(".dialog [data-error=host]"), "地址为空时提示")
    page.fill(".dialog [data-field=name]", state["config"]["profiles"][0]["name"])
    check("同名" in page.inner_text(".dialog [data-error=name]"), "同名配置提示")
    page.fill(".dialog [data-field=name]", "公司代理")
    page.fill(".dialog [data-field=host]", "http://10.0.0.1:8080")
    check(page.input_value(".dialog [data-field=host]") == "10.0.0.1" and page.input_value(".dialog [data-field=port]") == "8080", "粘贴完整地址自动拆成主机和端口")
    page.fill(".dialog [data-field=port]", "99999")
    check("65535" in page.inner_text(".dialog [data-error=port]"), "端口超出范围时提示")
    page.fill(".dialog [data-field=port]", "8080")
    page.check(".dialog input[data-target=git]")
    page.click(".dialog [data-kind=socks]")
    page.check(".dialog input[data-target=npm]")
    check("npm" in page.inner_text(".dialog [data-error=targets]"), "SOCKS5 勾选 npm 时提示")
    page.uncheck(".dialog input[data-target=npm]")
    page.click(".dialog [data-kind=http]")
    page.click(".dialog [data-color='#2563eb']")
    page.wait_for_selector(".dialog .preview li")
    # 预览在改动后 250 毫秒刷新，之前的预览可能还在。
    check(wait_until(lambda: "git" in page.inner_text(".dialog .preview"), timeout=5), "预览列出 git 的修改")
    shot(page, "03_editor")
    page.click(".dialog [data-action=dialog-save]")
    page.wait_for_selector(".dialog", state="detached")

    # ---------- PAC ----------
    page.click(".section-title [data-action=add]")
    page.wait_for_selector(".dialog [data-field=name]")
    page.click(".dialog [data-kind=pac]")
    page.fill(".dialog [data-field=name]", "学校 PAC")
    page.fill(".dialog [data-field=pac]", "http://127.0.0.1:9/proxy.pac")
    page.check(".dialog input[data-target=env]")
    page.click(".dialog [data-action=dialog-save]")
    check("PAC" in page.inner_text(".dialog [data-error=targets]"), "PAC 勾选环境变量又没填代理服务器时提示")
    page.uncheck(".dialog input[data-target=env]")
    page.click(".dialog [data-action=dialog-save]")
    page.wait_for_selector(".dialog", state="detached")
    check(page.locator(".profile").count() == 3, "列表里有 3 个配置")

    # ---------- 测速 ----------
    page.click("[data-page=general]")
    page.wait_for_selector("#test-url")
    page.fill("#test-url", info["test_url"])
    page.press("#test-url", "Enter")
    check(wait_until(lambda: read_config(config_path)["test_url"] == info["test_url"]), "输入框按回车后保存")
    page.click("[data-page=proxies]")
    page.wait_for_selector("[data-action=test-all]")
    page.click("[data-action=test-all]")
    check(wait_until(lambda: page.locator(".profile .badge.success").count() >= 1, timeout=12), "测速显示延迟")

    # ---------- 切换、菜单 ----------
    page.click(".profile [data-action=use] >> nth=0")
    check(wait_until(lambda: api.call("GET", "/api/state")["status"]["profile"] == "公司代理"), "点「使用」切换配置")
    check(api.call("GET", "/api/dev/system")["git"]["http_proxy"] == "http://10.0.0.1:8080", "切换后 git 代理已设置")
    page.click(".profile [data-action=profile-menu] >> nth=2")
    page.click(".menu-item:has-text('上移')")
    check(wait_until(lambda: read_config(config_path)["profiles"][1]["name"] == "学校 PAC"), "上移后顺序改变")
    page.click(".profile [data-action=profile-menu] >> nth=1")
    page.click(".menu-item:has-text('复制一份')")
    page.wait_for_selector(".dialog [data-field=name]")
    check(page.input_value(".dialog [data-field=name]").endswith("副本"), "复制一份时名称带「副本」")
    page.click(".dialog [data-action=dialog-save]")
    page.wait_for_selector(".dialog", state="detached")
    page.click(".profile [data-action=profile-menu] >> nth=3")
    page.click(".menu-item:has-text('删除')")
    page.click(".dialog [data-dialog-result=yes]")
    check(wait_until(lambda: len(read_config(config_path)["profiles"]) == 3), "删除配置")
    shot(page, "04_home")

    # ---------- 编辑正在使用的配置并重命名 ----------
    active = page.locator(".profile.active [data-action=edit]")
    active.click()
    page.wait_for_selector(".dialog [data-field=name]")
    page.fill(".dialog [data-field=name]", "公司")
    page.click(".dialog [data-action=dialog-save]")
    page.wait_for_selector(".dialog", state="detached")
    check(wait_until(lambda: api.call("GET", "/api/state")["status"]["profile"] == "公司"), "重命名正在使用的配置后仍处于开启状态")

    # ---------- 自动切换 ----------
    page.click("[data-page=network]")
    page.wait_for_selector(".network")
    check(page.get_attribute("#network-privacy", "data-reading") == "false" and page.locator("[data-action=quick-rule][data-match=ssid]").count() == 0, "自动切换关闭时不显示未读取的 Wi-Fi 名称，并说明原因")
    page.click("[data-action=add-rule]")
    page.wait_for_selector(".dialog #rule-value")
    page.click(".dialog [data-match=ssid]")
    page.fill(".dialog #rule-value", "Home-WiFi")
    page.select_option(".dialog #rule-action", "off")
    page.click(".dialog [data-action=rule-save]")
    page.wait_for_selector(".dialog", state="detached")
    config = read_config(config_path)
    check(config["auto_switch"]["enabled"] and config["auto_switch"]["rules"][0]["action"] == "off", "添加第一条规则后自动开启自动切换")
    check(wait_until(lambda: page.get_attribute("#network-privacy", "data-reading") == "true"), "启用 Wi-Fi 条件后说明名称读取及 Windows 位置提示")
    check(wait_until(lambda: api.call("GET", "/api/state")["status"]["state"] == "off"), "开启自动切换后按当前网络立即生效（家里关闭代理）")
    page.click("[data-action=add-rule]")
    page.wait_for_selector(".dialog #rule-value")
    page.click(".dialog [data-match=dns_suffix]")
    page.fill(".dialog #rule-value", "corp.example.com")
    page.select_option(".dialog #rule-action", "use:公司")
    page.click(".dialog [data-action=rule-save]")
    page.wait_for_selector(".dialog", state="detached")
    api.call("POST", "/api/dev/network", {"ssids": [], "adapters": [{"name": "以太网", "dns_suffix": "corp.example.com", "gateway": "10.1.0.1", "gateway_mac": "00-1a-2b-3c-4d-5e"}]})
    state = api.call("GET", "/api/state")
    check(state["status"]["state"] == "on" and state["status"]["profile"] == "公司", "网络变化后按规则切换到公司代理")
    check(state["auto_switch"]["match_index"] == 1, "当前网络匹配第 2 条规则")
    notices = api.call("GET", "/api/dev/notices")
    check(any("已切换到「公司」" in notice["title"] for notice in notices), "自动切换时发出通知")
    page.wait_for_selector(".rule.matched")
    shot(page, "05_network")
    page.fill("#rule-1-value", "")
    page.press("#rule-1-value", "Enter")
    page.wait_for_selector(".toast.danger")
    check(read_config(config_path)["auto_switch"]["rules"][1]["value"] == "corp.example.com", "规则的值清空时拒绝保存并提示")

    # 按网卡：连上没有默认网关的 VPN 网卡时关闭代理（VPN 自己管路由）；WSL 这类虚拟网卡出现不算网络变化。
    cafe = {"ssids": ["Cafe-WiFi"], "adapters": [{"name": "WLAN", "gateway": "192.168.9.1", "gateway_mac": "a4-91-b1-0c-99-01", "wireless": True}]}
    with_vpn = {**cafe, "interfaces": [{"name": "WLAN", "description": "Intel(R) Wi-Fi 6 AX201"}, {"name": "公司 VPN", "description": "WireGuard Tunnel"}]}
    api.call("POST", "/api/dev/network", with_vpn)
    check(wait_until(lambda: page.locator(".network-chip:has-text('公司 VPN')").count() == 1), "列出没有默认网关的网卡（VPN）")
    page.click(".network-chip:has-text('公司 VPN')")
    page.wait_for_selector(".dialog #rule-value")
    check(page.input_value(".dialog #rule-value") == "公司 VPN" and page.locator(".dialog [data-match=adapter][aria-pressed=true]").count() == 1, "点 VPN 网卡时按网卡添加规则")
    page.fill(".dialog #rule-value", "wireguard")
    page.select_option(".dialog #rule-action", "off")
    page.click(".dialog [data-action=rule-save]")
    page.wait_for_selector(".dialog", state="detached")
    rule = read_config(config_path)["auto_switch"]["rules"][-1]
    check(rule["match"] == "adapter" and rule["value"] == "wireguard" and rule["action"] == "off", "网卡规则写入配置")
    check(page.locator(".rule >> nth=-1").inner_text().count("包含") == 1, "网卡规则写成「包含」")
    api.call("POST", "/api/dev/network", with_vpn)
    check(wait_until(lambda: api.call("GET", "/api/state")["status"]["state"] == "off"), "连上规则里的 VPN 网卡后按规则关闭代理")
    check(api.call("GET", "/api/state")["auto_switch"]["match_index"] == len(read_config(config_path)["auto_switch"]["rules"]) - 1, "当前网络匹配网卡规则")
    api.call("POST", "/api/use", {"name": "公司"})
    with_wsl = {**with_vpn, "interfaces": with_vpn["interfaces"] + [{"name": "vEthernet (WSL)", "description": "Hyper-V Virtual Ethernet Adapter"}]}
    api.call("POST", "/api/dev/network", with_wsl)
    check(api.call("GET", "/api/state")["status"]["state"] == "on", "其他虚拟网卡出现时不覆盖手动的选择")
    config = api.call("GET", "/api/state")["config"]
    config["auto_switch"]["rules"] = [item for item in config["auto_switch"]["rules"] if item["match"] != "adapter"]
    api.call("PUT", "/api/config", config)
    api.call("POST", "/api/dev/network", {"ssids": [], "adapters": [{"name": "以太网", "dns_suffix": "corp.example.com", "gateway": "10.1.0.1", "gateway_mac": "00-1a-2b-3c-4d-5e"}]})
    check(api.call("GET", "/api/state")["status"]["profile"] == "公司", "回到公司网络")

    # ---------- 常规 ----------
    page.click("[data-page=general]")
    page.wait_for_selector(".hotkey-recorder")
    page.select_option("select[data-setting=notify_level]", "errors")
    check(wait_until(lambda: read_config(config_path)["notify_level"] == "errors"), "下拉框修改立即保存")
    page.click(".hotkey-recorder")
    page.keyboard.press("Control+Shift+K")
    check(wait_until(lambda: read_config(config_path)["hotkey"] == "Ctrl+Shift+K"), "录制快捷键")
    page.select_option("select[data-setting=profile_hotkeys]", "Ctrl+Alt")
    check(wait_until(lambda: read_config(config_path)["profile_hotkeys"] == "Ctrl+Alt"), "按数字切换配置的修饰键")
    page.click("button.switch[data-setting=disable_on_exit]")
    check(wait_until(lambda: read_config(config_path)["disable_on_exit"] is True), "开关类设置立即保存")
    page.click("button.switch[data-action=autostart]")
    check(wait_until(lambda: api.call("GET", "/api/state")["autostart"]), "开机自启")
    check(page.input_value("select[data-setting=speed_display]") == "system", "默认显示系统网络总速度")
    shot(page, "06_general")
    # 实时网速：显示在开关卡片上，选「不显示」时隐藏。
    page.click("[data-page=proxies]")
    check(wait_until(lambda: page.locator(".hero-speed").count() == 1 and "↓" in page.inner_text(".hero-speed"), timeout=10), "开关卡片上显示实时网速")
    page.click("[data-page=general]")
    page.select_option("select[data-setting=speed_display]", "none")
    check(wait_until(lambda: read_config(config_path)["speed_display"] == "none"), "修改网速的显示方式")
    page.click("[data-page=proxies]")
    check(wait_until(lambda: page.locator(".hero-speed").count() == 0, timeout=10), "不显示网速时开关卡片上没有网速")
    api.call("PUT", "/api/config", {**api.call("GET", "/api/state")["config"], "speed_display": "system"})
    check(wait_until(lambda: page.evaluate("app.config.speed_display") == "system", timeout=6), "页面同步到网速设置的修改")
    page.click("[data-page=general]")

    # ---------- 系统集成 ----------
    page.click("[data-page=system]")
    page.wait_for_selector("button.switch[data-setting=url_links]")
    check(page.get_attribute("button.switch[data-setting=url_links]", "aria-checked") == "true", "网页链接默认开启")
    check("现在由「clash-verge」处理" in page.inner_text(".page"), "说明 clash:// 链接现在由哪个程序处理")
    page.click("[data-action=take-over-clash-links]")
    check(wait_until(lambda: "由 Proxi 处理" in page.inner_text(".page") and page.locator("[data-action=take-over-clash-links]").count() == 0), "改由 Proxi 处理一键导入")
    shot(page, "07_system")
    page.click("button.switch[data-setting=url_links]")
    check(wait_until(lambda: read_config(config_path)["url_links"] is False), "关闭网页链接")
    check(wait_until(lambda: "机场网站的一键导入" not in page.inner_text(".page")), "关闭网页链接时不再显示一键导入")
    page.click("button.switch[data-setting=url_links]")
    check(wait_until(lambda: read_config(config_path)["url_links"] is True), "重新开启网页链接")
    # 商店应用：显示已允许的个数，在对话框里勾选后保存（Windows 上要管理员确认），也可以一键全部允许。
    check(wait_until(lambda: "已允许 1 / 4 个" in page.inner_text(".page")), "列出商店应用和已允许的个数")
    page.click("[data-action=loopback-choose]")
    page.wait_for_selector(".dialog [data-loopback-sid]")
    page.fill(".dialog [data-focus=loopback-search]", "net")
    check(page.locator(".dialog [data-loopback-sid]").count() == 1, "搜索商店应用")
    page.check(".dialog [data-loopback-sid='S-1-15-2-1002']")
    page.fill(".dialog [data-focus=loopback-search]", "")
    check(page.locator(".dialog [data-loopback-sid]").count() == 4 and "已选 2 个" in page.inner_text(".dialog"), "清空搜索后勾选的还在")
    shot(page, "08_loopback")
    page.click(".dialog [data-action=loopback-save]")
    page.wait_for_selector(".dialog", state="detached")
    check(wait_until(lambda: "已允许 2 / 4 个" in page.inner_text(".page")), "保存勾选的商店应用")
    loopback = api.call("GET", "/api/loopback")["apps"]
    check([item["name"] for item in loopback if item["exempt"]] == ["Netflix", "Xbox"], "允许的是勾选的应用")
    page.click("[data-action=loopback-all]")
    check(wait_until(lambda: "已允许 4 / 4 个" in page.inner_text(".page") and page.locator("[data-action=loopback-all]").count() == 0), "一键允许全部商店应用")
    # WSL：一键设置成镜像网络 + 自动代理，提示重启 WSL，重启后显示已设置。
    page.wait_for_selector("[data-action=wsl-setup]")
    check("Ubuntu" in page.inner_text(".page") and not api.call("GET", "/api/wsl")["mirrored"], "列出 WSL 发行版，还没有设置")
    page.click("[data-action=wsl-setup]")
    page.wait_for_selector("[data-action=wsl-restart]")
    wsl = api.call("GET", "/api/wsl")
    check(wsl["mirrored"] and wsl["auto_proxy"] and wsl["restart"], "设置 WSL 使用镜像网络和自动代理，等待重启")
    page.click("[data-action=wsl-restart]")
    check(wait_until(lambda: page.locator("[data-action=wsl-reset]").count() == 1 and "使用镜像网络" in page.inner_text(".page")), "重启 WSL 后显示已设置")
    check(not api.call("GET", "/api/wsl")["restart"], "重启后不再提示重启")
    # 撤销：恢复默认的 NAT 网络，同样要重启 WSL。
    page.click("[data-action=wsl-reset]")
    check(wait_until(lambda: "已恢复 WSL 默认的网络设置" in page.inner_text(".page")), "撤销后提示重启 WSL")
    wsl = api.call("GET", "/api/wsl")
    check(not wsl["mirrored"] and wsl["restart"], "撤销 WSL 的镜像网络设置")
    page.click("[data-action=wsl-restart]")
    check(wait_until(lambda: page.locator("[data-action=wsl-setup]").count() == 1), "撤销并重启后可以重新设置")
    # WinHTTP：代理关着时不能设；开启 HTTP 代理后设为当前代理，诊断里也能看到，再改回直连。
    before = api.call("GET", "/api/state")
    http_profile = next(profile["name"] for profile in before["config"]["profiles"] if profile.get("server") == info["http_proxy"])
    api.call("POST", "/api/off")
    check(wait_until(lambda: page.locator("[data-action=winhttp-proxy][disabled]").count() == 1 and "开启代理后可以设为当前代理" in page.inner_text(".page")), "代理关着时不能设 WinHTTP")
    api.call("POST", "/api/use", {"name": http_profile})
    check(wait_until(lambda: page.locator("[data-action=winhttp-proxy]:not([disabled])").count() == 1), "开启 HTTP 代理后可以设 WinHTTP")
    page.click("[data-action=winhttp-proxy]")
    check(wait_until(lambda: page.locator(".badge:has-text('正在使用当前代理')").count() == 1), "WinHTTP 设为当前代理")
    check(api.call("GET", "/api/winhttp")["proxy"] == info["http_proxy"] and api.call("GET", "/api/diagnostics")["winhttp"] == info["http_proxy"], "WinHTTP 用的是当前代理，诊断里能看到")
    page.click("[data-action=winhttp-direct]")
    check(wait_until(lambda: api.call("GET", "/api/winhttp")["proxy"] == "" and page.locator("[data-action=winhttp-direct]").count() == 0), "WinHTTP 改回直连")
    if before["status"]["state"] != "on":
        api.call("POST", "/api/off")
    elif before["status"]["profile"] != http_profile:
        api.call("POST", "/api/use", {"name": before["status"]["profile"]})
    page.click("[data-page=general]")

    # ---------- 配置文件被手动修改 ----------
    config = read_config(config_path)
    config["profiles"][0]["name"] = "手改的名字"
    config["auto_switch"]["rules"] = [rule for rule in config["auto_switch"]["rules"] if rule["action"] == "off"]
    time.sleep(1.1)
    with open(config_path, "w", encoding="utf-8") as file:
        json.dump(config, file, ensure_ascii=False)
    page.click("[data-page=proxies]")
    check(wait_until(lambda: "手改的名字" in page.inner_text("#page"), timeout=6), "手动修改配置文件后页面自动更新")
    with open(config_path, "w", encoding="utf-8") as file:
        file.write('{"profiles": [ ')
    check(wait_until(lambda: page.locator(".infobar.warning").count() > 0 and "修改前的配置" in page.inner_text("#page"), timeout=6), "配置文件有错误时提示并继续使用原来的配置")
    with open(config_path, "w", encoding="utf-8") as file:
        json.dump(config, file, ensure_ascii=False)
    check(wait_until(lambda: "修改前的配置" not in page.inner_text("#page"), timeout=6), "错误修正后提示消失")

    # ---------- 其他程序设置的代理 ----------
    api.call("POST", "/api/dev/external", {"server": "192.168.1.9:3128"})
    check(wait_until(lambda: "其他程序" in page.inner_text(".hero"), timeout=5), "识别其他程序设置的系统代理")
    page.click("[data-action=save-external]")
    page.wait_for_selector(".dialog [data-field=name]")
    check(page.input_value(".dialog [data-field=name]") == "原有代理" and page.input_value(".dialog [data-field=host]") == "192.168.1.9" and page.input_value(".dialog [data-field=port]") == "3128", "其他程序设置的代理可以一键保存为配置")
    page.click(".dialog [data-action=dialog-cancel]")
    page.wait_for_selector(".dialog", state="detached")
    page.click(".hero-switch")
    check(wait_until(lambda: api.call("GET", "/api/state")["status"]["state"] == "off"), "点开关关闭其他程序的代理")

    # ---------- 健康检查 ----------
    page.click(".profile:has-text('手改的名字') [data-action=use]")
    check(wait_until(lambda: api.call("GET", "/api/state")["status"]["state"] == "on"), "开启检测到的本机代理")

    # ---------- 守护系统代理 ----------
    page.click("[data-page=general]")
    page.click("button.switch[data-setting=guard_proxy]")
    check(wait_until(lambda: read_config(config_path).get("guard_proxy") is True), "开启守护系统代理")
    guarded = api.call("GET", "/api/dev/system")["system"]["server"]
    api.call("POST", "/api/dev/external", {"server": "192.168.1.9:3128"})
    check(wait_until(lambda: api.call("GET", "/api/dev/system")["system"]["server"] == guarded, timeout=6), "其他程序改掉系统代理后自动改回")
    check(any(notice["title"] == "已改回系统代理" and "192.168.1.9:3128" in notice["text"] for notice in api.call("GET", "/api/dev/notices")), "改回系统代理时通知")
    page.click("button.switch[data-setting=guard_proxy]")
    check(wait_until(lambda: read_config(config_path).get("guard_proxy") is False), "关闭守护系统代理")
    page.click("[data-page=proxies]")

    # ---------- 终端命令 ----------
    page.click("[data-action=terminal-menu]")
    check(page.locator(".menu .menu-item").count() == 3, "终端命令菜单有 PowerShell、命令提示符、Bash 三项")
    page.click(".menu-item:has-text('PowerShell')")
    page.wait_for_selector(".toast:has-text('PowerShell')")
    copied = page.evaluate("navigator.clipboard.readText()")
    check(copied.startswith("$env:HTTP_PROXY='http://" + info["http_proxy"] + "'"), "复制的 PowerShell 命令包含代理地址")
    api.call("POST", "/api/dev/proxy", {"running": False})
    check(wait_until(lambda: page.locator(".hero-switch.warn").count() == 1, timeout=8), "代理软件退出后提示连不上")
    api.call("POST", "/api/dev/proxy", {"running": True})
    check(wait_until(lambda: page.locator(".hero-switch.warn").count() == 0, timeout=8), "代理软件恢复后提示消失")

    # ---------- 诊断、关于 ----------
    with open(os.path.join(info["dir"], "crash-previous.log"), "w", encoding="utf-8") as file:
        file.write("panic: 测试崩溃\n\ngoroutine 1 [running]:\nmain.main()\n")
    page.click("[data-page=diagnostics]")
    page.wait_for_selector(".kv")
    check(info["http_proxy"] in page.inner_text(".kv >> nth=0"), "诊断页显示系统代理地址")
    check("测试崩溃" in page.inner_text(".log.crash"), "诊断页显示上次意外退出的记录")
    check("level=" in page.inner_text("#log"), "诊断页显示日志")
    page.click("[data-action=copy-diagnostics]")
    report = page.evaluate("navigator.clipboard.readText()")
    check("最近日志" in report and "系统代理" in report and info["http_proxy"] not in report and "测试崩溃" not in report and "公司代理" not in report, "复制的诊断信息保留状态，隐去地址、名称与崩溃原文")
    feedback = page.get_attribute(".report-actions [data-action=open-url]", "data-url")
    check("/issues/new?body=" in feedback and state["version"] in feedback and info["http_proxy"] not in feedback, "反馈问题只预填版本与系统")
    shot(page, "diagnostic_report")
    check_diagnostic_privacy(page, feedback)
    page.click("[data-action=clear-all]")
    page.click(".dialog [data-dialog-result=yes]")
    check(wait_until(lambda: not api.call("GET", "/api/dev/system")["system"]["proxy_enabled"]), "清除所有代理设置")
    page.click("[data-page=about]")
    page.wait_for_selector(".about-hero")
    check(state["version"] in page.inner_text(".about-hero"), "关于页显示版本号")
    # 请我喝杯咖啡：窗口够宽时赞赏码在关于卡片右边，点一下放大。
    check(wait_until(lambda: page.evaluate("document.querySelector('.donate-image img').naturalWidth") == 720), "关于页显示赞赏码")
    # 卡片进场的动画错开了一点时间，等动画结束再比较位置。
    def donate_beside_hero():
        hero, donate = page.locator(".about-hero").bounding_box(), page.locator(".donate-card").bounding_box()
        return donate["x"] > hero["x"] + hero["width"] and abs(donate["y"] - hero["y"]) < 2
    check(wait_until(donate_beside_hero, timeout=3), "窗口够宽时赞赏码在右边")
    page.click("[data-action=donate-enlarge]")
    page.wait_for_selector(".dialog.donate-dialog img")
    check(page.evaluate("document.querySelector('.donate-dialog img').getBoundingClientRect().width") > 380, "点赞赏码放大显示")
    page.click(".dialog.donate-dialog [data-dialog-result]")
    page.wait_for_selector(".dialog", state="detached")
    page.click("button.switch[data-setting=check_updates]")
    check(wait_until(lambda: read_config(config_path)["check_updates"] is False), "关闭自动检查更新")
    page.click("button.switch[data-setting=check_updates]")
    check(wait_until(lambda: read_config(config_path)["check_updates"] is True), "重新开启自动检查更新")

    # ---------- 程序请求切换页面、地址里带页面 ----------
    page.click("[data-page=proxies]")
    api.call("POST", "/api/dev/navigate", {"page": "general"})
    check(wait_until(lambda: page.evaluate("app.page") == "general", timeout=6), "点击托盘通知时设置页切到对应页面")
    other = page.context.new_page()
    other.goto(info["url"] + "#network")
    other.wait_for_selector(".network")
    check(other.evaluate("location.hash") == "#network" and "token" not in other.url, "带 #页面 打开时直接显示该页")
    other.close()

    # ---------- 文档截图与深色模式 ----------
    test_base = info["test_url"].rsplit("/", 1)[0]
    docs_config = {
        "test_url": info["test_url"],
        "profile_hotkeys": "Ctrl+Alt",
        "auto_switch": {
            "enabled": True,
            "rules": [
                {"match": "ssid", "value": "Office-5G", "action": "use", "profile": "公司代理"},
                {"match": "dns_suffix", "value": "corp.example.com", "action": "use", "profile": "公司代理"},
                {"match": "ssid", "value": "Home-WiFi", "action": "off"},
            ],
            "default_action": "keep",
        },
        "profiles": [
            {"name": "本机代理", "server": info["http_proxy"], "apply_to": ["system", "env", "git"]},
            {"name": "公司代理", "server": "10.0.0.1:8080", "apply_to": ["system"], "color": "#2563eb"},
            {"name": "学校 PAC", "pac": f"{test_base}/proxy.pac", "apply_to": ["system"], "color": "#7c3aed"},
            {"name": "SOCKS5 备用", "server": f"socks5://{info['socks_proxy']}", "apply_to": ["system"], "color": "#ea580c"},
        ],
    }
    api.call("PUT", "/api/config", docs_config)
    api.call("POST", "/api/dev/network", {"ssids": ["Home-WiFi"], "adapters": [{"name": "WLAN", "dns_suffix": "lan", "gateway": "192.168.1.1", "gateway_mac": "a4-91-b1-0c-22-9e", "wireless": True}]})
    api.call("POST", "/api/use", {"name": "本机代理"})
    page.reload()
    page.wait_for_selector(".nav-item")
    page.click("[data-page=proxies]")
    page.wait_for_selector(".profile")
    for name in ["本机代理", "学校 PAC", "SOCKS5 备用"]:
        page.click(f".profile:has-text('{name}') [data-action=profile-menu]")
        page.click(".menu-item:has-text('测速')")
    check(wait_until(lambda: page.locator(".profile .badge.success").count() == 3, timeout=12), "逐个测速")
    page.mouse.move(0, 0)
    shot(page, "docs_light")
    page.click("[data-page=network]")
    page.wait_for_selector(".rule")
    page.mouse.move(0, 0)
    shot(page, "docs_network")
    page.click("[data-page=general]")
    page.click("[data-action=set-theme][data-value=dark]")
    check(wait_until(lambda: page.evaluate("document.documentElement.dataset.theme") == "dark"), "切换到深色主题")
    check(page.get_attribute("#favicon", "href") == "/assets/brand.ico" and page.locator(".brand img[src='/assets/brand.svg']").count() == 1, "应用标识与窗口图标不随代理状态改变")
    page.click("[data-action=set-tray-icon][data-value=toggle]")
    check(wait_until(lambda: read_config(config_path).get("tray_icon") == "toggle"), "托盘可以选择按配置颜色显示开关")
    page.click("[data-action=set-tray-icon][data-value=brand]")
    check(wait_until(lambda: read_config(config_path).get("tray_icon") == "brand"), "托盘可以选择应用图标与状态角标")
    check(page.input_value("select[data-setting=tray_click]") == "settings", "默认单击托盘打开设置")
    for value, hint in [("toggle", "开关代理"), ("menu", "显示菜单"), ("settings", "打开设置")]:
        page.select_option("select[data-setting=tray_click]", value)
        check(wait_until(lambda: read_config(config_path).get("tray_click") == value), f"保存单击动作：{hint}")
        page.click("[data-page=proxies]")
        check(page.inner_text("[data-tray-click-hint]").startswith("单击托盘图标" + hint), f"操作提示跟随单击动作：{hint}")
        page.click("[data-page=general]")
    shot(page, "16_icon_settings_dark")
    page.click("[data-page=proxies]")
    for name in ["本机代理", "学校 PAC", "SOCKS5 备用"]:
        page.click(f".profile:has-text('{name}') [data-action=profile-menu]")
        page.click(".menu-item:has-text('测速')")
    wait_until(lambda: page.locator(".profile .badge.success").count() == 3, timeout=12)
    page.mouse.move(0, 0)
    shot(page, "docs_dark")

    # ---------- 机场订阅 ----------
    config = api.call("GET", "/api/state")["config"]
    config["core"]["port"] = free_port()
    api.call("PUT", "/api/config", config)
    # 等页面同步到新的端口：页面保存配置时发送的是它手里的整份配置。
    check(wait_until(lambda: page.evaluate("app.config.core.port") == config["core"]["port"], timeout=6), "页面同步到内核端口的修改")
    subscription_url = start_subscription_server(info["http_proxy"])
    page.click("[data-page=proxies]")
    page.click(".section-title [data-action=add]")
    page.click(".dialog [data-kind=subscription]")
    page.click(".dialog [data-action=dialog-save]")
    check("订阅地址" in page.inner_text(".dialog [data-error=subscription]"), "订阅地址为空时提示")
    page.fill(".dialog [data-field=subscription]", subscription_url)
    page.click(".dialog [data-action=dialog-test]")
    check(wait_until(lambda: "5 个节点" in page.inner_text(".dialog [data-check-result]"), timeout=10), "检查订阅显示节点数")
    check("已用 8.0 GB / 100 GB" in page.inner_text(".dialog [data-check-result]"), "检查订阅显示流量和到期时间")
    check(page.input_value(".dialog [data-field=name]") == "测试机场", "没填名字时用机场给的名字")
    # 本机的订阅文件：file:// 地址也能检查；不完整的路径提示写法。
    subscription_file = os.path.join(tempfile.mkdtemp(prefix="proxi-sub-"), "我的节点.yaml")
    with open(subscription_file, "wb") as output:
        output.write(urllib.request.urlopen(subscription_url, timeout=5).read())
    page.fill(".dialog [data-field=subscription]", "sub.yaml")
    page.click(".dialog [data-action=dialog-test]")
    check(wait_until(lambda: "完整的路径" in page.inner_text(".dialog [data-error=subscription]"), timeout=3), "订阅地址不完整时提示本机文件的写法")
    page.fill(".dialog [data-field=subscription]", pathlib.Path(subscription_file).as_uri())
    page.click(".dialog [data-action=dialog-test]")
    check(wait_until(lambda: "5 个节点" in page.inner_text(".dialog [data-check-result]") and "已用" not in page.inner_text(".dialog [data-check-result]"), timeout=10), "检查本机的订阅文件")
    check(page.input_value(".dialog [data-field=name]") == "测试机场", "已经有名字时不用文件名")
    page.fill(".dialog [data-field=subscription]", subscription_url)
    # 分流：默认按规则分流，用的规则集在「分流规则」页设置（所有订阅配置共用，默认是内置的国内直连）。
    check(page.get_attribute(".dialog [data-mode=rule]", "aria-pressed") == "true" and "现在是：国内直连" in page.inner_text(".dialog"), "默认按规则分流，说明用的规则集")
    page.click(".dialog [data-mode=global]")
    check(page.get_attribute(".dialog [data-mode=global]", "aria-pressed") == "true" and "所有网站都经过节点" in page.inner_text(".dialog"), "可以选全局代理")
    page.click(".dialog [data-mode=rule]")
    page.click(".dialog [data-action=dialog-save]")
    page.wait_for_selector(".dialog", state="detached", timeout=20000)
    saved = next(profile for profile in read_config(config_path)["profiles"] if profile["name"] == "测试机场")
    check(saved["subscription"] == subscription_url and saved["mode"] == "rule" and "rules" not in saved, "订阅配置写入配置文件")
    card = ".profile:has-text('测试机场')"
    check(wait_until(lambda: "按规则分流 · 国内直连" in page.inner_text(card), timeout=10), "列表显示分流方式和启用的规则集")

    # 机场网站的一键导入：打开添加订阅的对话框，填好地址和名字并立即检查；已经添加过的订阅只提示。
    api.call("POST", "/api/dev/navigate", {"page": "proxies", "action": "import-subscription", "argument": json.dumps({"url": subscription_url, "name": "测试机场"})})
    check(wait_until(lambda: "已经添加过这个订阅" in page.inner_text("body"), timeout=6), "导入已经添加过的订阅时提示")
    imported_url = subscription_url + "&from=import"
    api.call("POST", "/api/dev/navigate", {"page": "proxies", "action": "import-subscription", "argument": json.dumps({"url": imported_url, "name": "导入的机场"})})
    page.wait_for_selector(".dialog [data-field=subscription]", timeout=6000)
    check(page.input_value(".dialog [data-field=subscription]") == imported_url and page.input_value(".dialog [data-field=name]") == "导入的机场", "一键导入填好订阅地址和名字")
    check(wait_until(lambda: "5 个节点" in page.inner_text(".dialog [data-check-result]"), timeout=10), "一键导入时立即检查订阅")
    page.click(".dialog [data-action=dialog-cancel]")
    page.wait_for_selector(".dialog", state="detached")

    # ---------- 分流规则 ----------
    # 规则集：默认是内置的国内直连；粘贴地址添加（小火箭的完整配置转换后并入，纯列表交给内核），改去向、停用、调顺序、删除，
    # 规则库一键添加。自定义规则和「其余流量」也在这一页。
    rule_sets = lambda: read_config(config_path).get("rule_sets", [])
    rules_url = start_rules_server()
    list_url = rules_url.replace("rules.conf", "proxy.list")
    page.click("[data-page=rules]")
    page.wait_for_selector(".rule-sets")
    check(rule_sets() == [{"name": "国内直连", "url": "builtin://china-direct", "policy": "direct"}] and "内置" in page.inner_text(".rule-set-list"), "默认的规则集是内置的国内直连")
    page.fill("[data-focus=rule-set-url]", "ftp://rules.example.com/a.list")
    page.press("[data-focus=rule-set-url]", "Enter")
    check("http:// 或 https://" in page.inner_text("[data-rule-set-error]"), "规则地址不对时提示")
    page.fill("[data-focus=rule-set-url]", rules_url)
    page.press("[data-focus=rule-set-url]", "Enter")
    check(wait_until(lambda: rule_sets()[1:] == [{"name": "rules", "url": rules_url}]), "粘贴地址添加规则集，没填名字时用文件名")
    check(wait_until(lambda: page.input_value("[data-focus=rule-set-url]") == "" and not page.evaluate("app.saving")), "添加后清空输入框")
    conf_row = ".rule-set:has-text('rules.conf')"
    check(wait_until(lambda: "22 条" in page.inner_text(conf_row), timeout=15), "有订阅配置时后台下载规则集，完整配置转换后显示规则数")
    check("完整配置" in page.inner_text(conf_row) and "引用 1 个规则列表" in page.inner_text(conf_row) and "1 条内核不支持" in page.inner_text(conf_row), "说明加载方式、引用的列表和跳过的规则")
    check(page.input_value("select[data-rule-set-policy='1']") == "", "完整配置默认按文件里的策略")
    check("按「rules」里的 FINAL：直连" in page.inner_text("#page"), "「其余流量」跟随规则文件时说明用的是哪个 FINAL")
    page.fill("[data-focus=rule-set-url]", rules_url)
    page.press("[data-focus=rule-set-url]", "Enter")
    check("已经添加过了" in page.inner_text("[data-rule-set-error]"), "同一个地址不能添加两次")
    page.fill("[data-focus=rule-set-name]", "代理列表")
    page.fill("[data-focus=rule-set-url]", list_url)
    page.select_option("[data-focus=rule-set-policy]", "direct")
    page.click("[data-action=add-rule-set]")
    check(wait_until(lambda: rule_sets()[2:] == [{"name": "代理列表", "url": list_url, "policy": "direct"}]), "填名字和去向添加纯规则列表")
    list_row = ".rule-set:has-text('代理列表')"
    check(wait_until(lambda: "20 条" in page.inner_text(list_row), timeout=15) and "规则列表" in page.inner_text(list_row), "纯规则列表交给内核加载，显示规则数")
    page.select_option("select[data-rule-set-policy='1']", "proxy")
    check(wait_until(lambda: rule_sets()[1].get("policy") == "proxy"), "完整配置可以改成统一的去向")
    check(wait_until(lambda: "现在没有完整配置写了 FINAL" in page.inner_text("#page")), "改了去向的完整配置不再提供 FINAL")
    page.select_option("select[data-rule-set-policy='1']", "")
    check(wait_until(lambda: "policy" not in rule_sets()[1]), "改回按文件里的策略")
    page.click("[data-action=rule-set-toggle][data-index='2']")
    check(wait_until(lambda: rule_sets()[2].get("disabled") is True), "停用规则集")
    check(wait_until(lambda: page.locator("select[data-rule-set-policy='2'][disabled]").count() == 1 and "已停用" not in page.inner_text(list_row)), "停用的规则集不能改去向，下载过的规则还在")
    page.click("[data-action=rule-set-menu][data-index='2']")
    page.click(".menu-item:has-text('上移')")
    check(wait_until(lambda: [item["name"] for item in rule_sets()] == ["国内直连", "代理列表", "rules"]), "调整规则集的顺序")
    page.select_option("select[data-final-policy]", "reject")
    check(wait_until(lambda: read_config(config_path).get("final_policy") == "reject"), "设置其余流量的去向")
    page.select_option("select[data-final-policy]", "")
    check(wait_until(lambda: read_config(config_path).get("final_policy") == ""), "其余流量改回跟随规则文件")
    page.click("[data-action=rule-set-menu][data-index='0']")
    check(page.locator(".menu-item:has-text('复制地址')").count() == 0, "内置的规则集没有地址可复制")
    page.click(".menu-item:has-text('删除规则集')")
    check(wait_until(lambda: [item["name"] for item in rule_sets()] == ["代理列表", "rules"]), "删除规则集")
    # 规则库：按分类列出，已经添加的标出来；添加后排在最后，带上默认的去向。
    page.click("[data-action=rule-library]")
    page.wait_for_selector(".dialog .library-list")
    check(page.locator(".dialog .library-category").count() >= 5 and "blackmatrix7" in page.inner_text(".dialog"), "规则库按分类列出公开规则")
    page.fill(".dialog [data-focus=library-search]", "netflix")
    check(wait_until(lambda: page.locator(".dialog .library-entry").count() == 1 and "Netflix" in page.inner_text(".dialog .library-list")), "在规则库里搜索")
    page.fill(".dialog [data-focus=library-search]", "")
    china = ".dialog [data-library-url='builtin://china-direct']"
    check(wait_until(lambda: "添加" in page.inner_text(china) and "已添加" not in page.inner_text(china)), "删掉的规则集可以从规则库加回来")
    page.click(china)
    check(wait_until(lambda: rule_sets()[-1] == {"name": "国内直连", "url": "builtin://china-direct", "policy": "direct"}), "从规则库添加，带上默认的去向")
    check(wait_until(lambda: "已添加" in page.inner_text(china)), "添加后规则库里标出已添加")
    page.mouse.move(0, 0)
    shot(page, "11b_rule_library")
    page.click(".dialog [data-action=dialog-cancel]")
    page.wait_for_selector(".dialog", state="detached")
    page.click("[data-action=rule-sets-update-all]")
    check(wait_until(lambda: "更新了 1 个规则集" in page.inner_text(".toasts"), timeout=15), "全部更新：重新下载启用的规则集")
    page.click(f"{conf_row} [data-action=rule-set-update]")
    check(wait_until(lambda: "「rules」已更新" in page.inner_text(".toasts"), timeout=15), "重新下载一个规则集")
    check(wait_until(lambda: "按规则分流 · 2 个规则集" in page.evaluate("modeText({mode: 'rule'})")), "启用了几个规则集时说明个数")
    page.mouse.move(0, 0)
    page.evaluate("document.getElementById('toasts').replaceChildren()")
    page.evaluate("document.getElementById('main').scrollTop = 0")
    shot(page, "11_rules")

    # 自定义规则：在分流规则页；输入会整理成域名，已有的域名改去向。
    page.fill("[data-focus=custom-rule-value]", "youtube")
    page.press("[data-focus=custom-rule-value]", "Enter")
    check("认不出「youtube」" in page.inner_text("[data-custom-rule-error]"), "自定义规则认不出的输入给出提示")
    page.fill("[data-focus=custom-rule-value]", "https://www.YouTube.com/watch?v=1")
    page.press("[data-focus=custom-rule-value]", "Enter")
    custom_rules = lambda: read_config(config_path).get("custom_rules", [])
    check(wait_until(lambda: custom_rules() == [{"value": "www.youtube.com", "policy": "proxy"}]), "添加自定义规则，网址整理成域名")
    check(wait_until(lambda: page.input_value("[data-focus=custom-rule-value]") == "" and not page.evaluate("app.saving")), "添加自定义规则后清空输入框")
    page.fill("[data-focus=custom-rule-value]", "10.1.2.3/8")
    page.select_option("[data-focus=custom-rule-policy]", "direct")
    page.click("[data-action=add-custom-rule]")
    check(wait_until(lambda: len(custom_rules()) == 2 and custom_rules()[1] == {"value": "10.0.0.0/8", "policy": "direct"}), "IP 段的自定义规则")
    page.select_option("select[data-custom-rule='0']", "reject")
    check(wait_until(lambda: custom_rules()[0]["policy"] == "reject"), "修改自定义规则的去向")
    page.click("[data-action=custom-rule-toggle][data-index='1']")
    check(wait_until(lambda: custom_rules()[1].get("disabled") is True), "停用自定义规则")
    page.click("[data-action=custom-rule-delete][data-index='1']")
    check(wait_until(lambda: len(custom_rules()) == 1), "删除自定义规则")
    # 按程序分流：选「程序」后可以从正在运行的程序里选。
    page.select_option("[data-focus=custom-rule-type]", "program")
    check(wait_until(lambda: page.locator("#running-programs option").count() == 5), "列出正在运行的程序供选择")
    check("程序名" in page.get_attribute("[data-focus=custom-rule-value]", "placeholder"), "选程序时输入框提示填程序名")
    page.fill("[data-focus=custom-rule-value]", "Telegram.exe")
    page.select_option("[data-focus=custom-rule-policy]", "direct")
    page.click("[data-action=add-custom-rule]")
    check(wait_until(lambda: len(custom_rules()) == 2 and custom_rules()[1] == {"type": "program", "value": "Telegram.exe", "policy": "direct"}), "添加按程序分流的规则")
    check(wait_until(lambda: "程序" in page.inner_text(".custom-rule-list")), "程序规则在列表里标出来")
    page.fill("[data-focus=custom-rule-value]", "a,b")
    # 保存的结果回来时页面会重绘（开着内核时要等内核重新加载，可能正好在输入的时候），正在输入的框不能丢掉焦点。
    page.evaluate("renderPage()")
    page.keyboard.press("Enter")
    check(wait_until(lambda: "写得不对" in page.inner_text("[data-custom-rule-error]")), "程序名不对时给出提示（页面重绘后焦点还在输入框）")
    page.evaluate("renderPage()")
    check("写得不对" in page.inner_text("[data-custom-rule-error]"), "页面随状态刷新后提示还在")
    page.fill("[data-focus=custom-rule-value]", "")
    page.select_option("[data-focus=custom-rule-type]", "")
    run_dns_flows(page, config_path)
    # 策略组：有订阅配置时代理页才显示；名字不能用内核保留的，自定义规则、规则集和其余流量可以指向它，改名后跟着改。
    policy_groups = lambda: read_config(config_path).get("policy_groups", [])
    page.click("[data-page=proxies]")
    page.wait_for_selector(".policy-groups")
    check("还没有策略组" in page.inner_text(".policy-groups"), "没有策略组时说明它的用处")
    page.click("[data-action=group-add]")
    page.wait_for_selector(".dialog #group-name")
    page.click(".dialog [data-action=group-save]")
    check("请填写策略组的名字" in page.inner_text(".dialog"), "策略组没填名字时提示")
    page.fill(".dialog #group-name", "direct")
    page.click(".dialog [data-action=group-save]")
    check(wait_until(lambda: "内核保留的名字" in page.inner_text(".dialog")), "策略组不能用内核保留的名字")
    page.fill(".dialog #group-name", "流媒体")
    page.fill(".dialog #group-filter", "港|日本")
    page.click(".dialog [data-group-type=fallback]")
    check("坏了自动换下一个" in page.inner_text(".dialog"), "说明策略组的类型")
    check(page.input_value(".dialog #group-name") == "流媒体" and page.input_value(".dialog #group-filter") == "港|日本", "切换类型时填好的内容还在")
    page.click(".dialog [data-group-type=select]")
    page.click(".dialog [data-action=group-save]")
    page.wait_for_selector(".dialog", state="detached", timeout=10000)
    check(wait_until(lambda: policy_groups() == [{"name": "流媒体", "type": "select", "filter": "港|日本"}]), "添加策略组写入配置文件")
    check(wait_until(lambda: "流媒体" in page.inner_text(".policy-groups") and page.locator(".policy-groups select[data-group-select]").count() == 1), "手动选择的组可以选节点")
    page.click("[data-page=rules]")
    page.wait_for_selector(".rule-sets")
    page.click("[data-action=rule-set-toggle][data-index='0']")
    check(wait_until(lambda: "disabled" not in rule_sets()[0] and page.locator("select[data-rule-set-policy='0'][disabled]").count() == 0), "重新启用规则集")
    page.select_option("select[data-rule-set-policy='0']", "group:流媒体")
    check(wait_until(lambda: rule_sets()[0].get("policy") == "group:流媒体"), "规则集可以指向策略组")
    page.fill("[data-focus=custom-rule-value]", "netflix.com")
    page.select_option("[data-focus=custom-rule-policy]", "group:流媒体")
    page.click("[data-action=add-custom-rule]")
    check(wait_until(lambda: {"value": "netflix.com", "policy": "group:流媒体"} in custom_rules()), "自定义规则可以指向策略组")
    check(wait_until(lambda: "netflix.com 走「流媒体」" in page.inner_text(".toasts")), "添加时说明走哪个策略组")
    page.click("[data-page=proxies]")
    page.click("[data-action=group-edit][data-index='0']")
    page.wait_for_selector(".dialog #group-filter")
    page.fill(".dialog #group-filter", "[港")
    page.click(".dialog [data-action=group-save]")
    check(wait_until(lambda: "不是正确的正则表达式" in page.inner_text(".dialog")), "筛选写错时说明")
    page.fill(".dialog #group-filter", "港|日本")
    page.fill(".dialog #group-name", "视频")
    page.click(".dialog [data-action=group-save]")
    page.wait_for_selector(".dialog", state="detached", timeout=10000)
    check(wait_until(lambda: policy_groups()[0]["name"] == "视频" and {"value": "netflix.com", "policy": "group:视频"} in custom_rules() and rule_sets()[0].get("policy") == "group:视频"), "策略组改名后指向它的规则和规则集跟着改")
    # TUN 模式：在常规页的代理内核里开关，没开订阅配置时说明什么时候生效。
    page.click("[data-page=general]")
    page.wait_for_selector("button.switch[data-setting='tun.enabled']")
    check("不认系统代理的程序" in page.inner_text(".page"), "说明 TUN 模式的作用")
    page.click("button.switch[data-setting='tun.enabled']")
    check(wait_until(lambda: read_config(config_path)["tun"]["enabled"] is True), "开启 TUN 模式")
    check(wait_until(lambda: "开启订阅配置后生效" in page.inner_text(".page")), "没开订阅配置时说明 TUN 什么时候生效")
    page.click("button.switch[data-setting='tun.enabled']")
    check(wait_until(lambda: read_config(config_path)["tun"]["enabled"] is False), "关闭 TUN 模式")
    # 按流量计费的网络上暂停每天的自动更新，默认开启；换到这样的网络时标出来。
    check(page.get_attribute("button.switch[data-setting=pause_on_metered]", "aria-checked") == "true", "默认在按流量计费的网络上暂停自动更新")
    network = api.call("GET", "/api/state")["network"]
    api.call("POST", "/api/dev/network", {**network, "metered": True})
    check(wait_until(lambda: "现在是按流量计费的网络，已暂停" in page.inner_text(".page")), "按流量计费的网络上说明已暂停自动更新")
    page.click("button.switch[data-setting=pause_on_metered]")
    check(wait_until(lambda: read_config(config_path)["pause_on_metered"] is False and "已暂停" not in page.inner_text(".page")), "可以关掉暂停")
    page.click("button.switch[data-setting=pause_on_metered]")
    check(wait_until(lambda: read_config(config_path)["pause_on_metered"] is True), "重新开启暂停")
    api.call("POST", "/api/dev/network", {**network, "metered": False})
    page.click("[data-page=proxies]")
    if CORE:
        check(wait_until(lambda: "5 个节点" in page.inner_text(card), timeout=10), "保存后下载订阅，列表显示节点数和流量")
        page.click(f"{card} [data-action=nodes]")
        page.wait_for_selector(".dialog .node", timeout=10000)
        check(page.locator(".dialog .node").count() == 6, "节点对话框列出自动选择和全部节点")
        page.click(".dialog [data-action=nodes-test]")
        check(wait_until(lambda: page.locator(".dialog .node .badge.success").count() == 3 and page.locator(".dialog .node .badge.danger").count() == 2, timeout=20), "测速后标出能用和超时的节点")
        page.click(".dialog [data-action=nodes-sort]")
        check(page.locator(".dialog .node").nth(4).locator(".badge").inner_text() == "超时", "按延迟排序时连不上的节点排在后面")
        page.fill(".dialog [data-focus=node-search]", "日本")
        check(page.locator(".dialog .node").count() == 1, "搜索节点")
        page.keyboard.press("ArrowDown")
        check(page.locator(".dialog .node:focus").count() == 1, "搜索后方向键定位到匹配节点")
        page.keyboard.press("Enter")
        check(wait_until(lambda: page.locator(".dialog .node[aria-pressed=true]:has-text('日本 01')").count() == 1), "选中节点")
        check(wait_until(lambda: next(p for p in read_config(config_path)["profiles"] if p["name"] == "测试机场").get("node") == "日本 01"), "选中的节点写入配置文件")
        page.click(".dialog [data-action=nodes-use]")
        check(wait_until(lambda: "订阅 · 日本 01" in page.inner_text(".hero"), timeout=10), "开启后显示在用的节点")
        system = api.call("GET", "/api/dev/system")
        check(system["system"]["server"] == f"127.0.0.1:{config['core']['port']}", "系统代理指向内核的端口")
        page.mouse.move(0, 0)
        shot(page, "10_subscription")

        # 连接页：经内核的连接列出来源、命中的规则、走的出口和流量，可以筛选、断开；按出口累计流量；打开时查出口 IP。
        test_host = info["test_url"].split("/")[2]
        tunnel = socket.create_connection(("127.0.0.1", config["core"]["port"]), timeout=5)
        tunnel.sendall(f"CONNECT {test_host} HTTP/1.1\r\nHost: {test_host}\r\n\r\n".encode())
        check(b" 200 " in tunnel.recv(1024), "经内核建立隧道")
        tunnel.sendall(f"GET /{info['test_url'].split('/', 3)[3]} HTTP/1.1\r\nHost: {test_host}\r\n\r\n".encode())
        tunnel.recv(4096)
        checks = exit_checks["count"]
        page.click("[data-page=connections]")
        page.wait_for_selector(".exits")
        check(wait_until(lambda: page.inner_text(".exits").count("203.0.113.7") == 2, timeout=15), "打开连接页时查经节点和直连的出口 IP")
        check(exit_checks["count"] >= checks + 2 and "日本" in page.inner_text(".exits"), "出口的国家显示中文名")
        check("按分流规则直连了" in page.inner_text(".exits"), "查询按规则直连时说明看到的是本机的出口")
        active = ".connections >> nth=0"
        check(wait_until(lambda: test_host in page.inner_text(active), timeout=10), "正在进行的连接列出经内核的连接")
        row = f"{active} >> .connection:has-text('{test_host}')"
        # 隧道是这个测试程序（Python）开的，内核查到的程序名是解释器的文件名。
        program = os.path.basename(os.path.realpath(sys.executable))
        check("直连" in page.inner_text(row) and program in page.inner_text(row) and "IPCIDR" in page.inner_text(row), f"连接显示发起它的程序（{program}）、命中的规则和走的出口")
        check(wait_until(lambda: "直连" in page.inner_text(".traffic-list"), timeout=10), "按出口累计流量")
        page.fill("[data-focus=connections-filter]", "no-such-host.example")
        check(wait_until(lambda: "没有匹配的连接" in page.inner_text(active)), "筛选连接")
        page.fill("[data-focus=connections-filter]", test_host)
        check(wait_until(lambda: page.locator(f"{active} >> .connection").count() >= 1), "按地址筛选")
        page.mouse.move(0, 0)
        page.evaluate("document.getElementById('toasts').replaceChildren()")
        shot(page, "14_connections")
        page.click(f"{row} [data-action=connection-menu]")
        check(page.locator(".menu-item:has-text('走节点')").count() >= 1 and page.locator(".menu-item:has-text('诊断')").count() == 1, "连接的菜单里可以添加规则、诊断")
        page.click(".menu-item:has-text('断开这条连接')")
        tunnel.settimeout(5)
        try:
            closed = tunnel.recv(1) == b""
        except OSError:
            closed = True
        check(closed, "断开连接后隧道关掉")
        tunnel.close()
        check(wait_until(lambda: test_host in page.inner_text(".connections >> nth=1")), "断开的连接留在最近的连接里")
        page.fill("[data-focus=connections-filter]", "")
        page.click("[data-action=traffic-reset]")
        page.click(".dialog [data-dialog-result=yes]")
        check(wait_until(lambda: page.locator(".traffic-list").count() == 0 and "流量统计已清零" in page.inner_text(".toasts")), "清零流量统计")
        page.click("[data-action=connections-clear]")
        check(wait_until(lambda: "经内核的连接会按时间记在这里" in page.inner_text(".connections >> nth=1")), "清空最近的连接")
        page.click("[data-page=proxies]")
        page.click(".hero [data-action=nodes]")
        page.wait_for_selector(".dialog .node")
        page.click(".dialog .node[data-node='']")
        check(wait_until(lambda: page.locator(".dialog .node[data-node=''][aria-pressed=true]").count() == 1), "改为自动选择")
        page.click(".dialog [data-action=nodes-mode][data-value=global]")
        check(wait_until(lambda: next(p for p in read_config(config_path)["profiles"] if p["name"] == "测试机场")["mode"] == "global"), "在节点对话框里切换到全局代理")
        check(wait_until(lambda: page.get_attribute(".dialog [data-action=nodes-mode][data-value=global]", "aria-pressed") == "true"), "节点对话框显示当前的分流方式")
        page.click(".dialog [data-action=dialog-cancel]")
        check(wait_until(lambda: "（自动选择）" in page.inner_text(".hero") and "全局代理" in page.inner_text(".hero"), timeout=10), "自动选择时显示它选中的节点和分流方式")
        page.click("[data-page=rules]")
        check(wait_until(lambda: "「测试机场」现在是全局代理" in page.inner_text("#page")), "全局代理时分流规则页提醒规则集不生效")
        page.click("[data-action=rules-mode-rule]")
        check(wait_until(lambda: next(p for p in read_config(config_path)["profiles"] if p["name"] == "测试机场")["mode"] == "rule" and "现在是全局代理" not in page.inner_text("#page"), timeout=10), "在分流规则页切回按规则分流")
        page.click("[data-page=proxies]")
        check(wait_until(lambda: "按规则分流 · 3 个规则集" in page.inner_text(".hero"), timeout=10), "开关卡片显示分流方式和启用的规则集")
        page.click(f"{card} [data-action=profile-menu]")
        page.click(".menu-item:has-text('切换到全局代理')")
        check(wait_until(lambda: "全局代理" in page.inner_text(".hero"), timeout=10), "从菜单切换到全局代理")
        page.click(f"{card} [data-action=profile-menu]")
        page.click(".menu-item:has-text('切换到按规则分流')")
        check(wait_until(lambda: "按规则分流 · 3 个规则集" in page.inner_text(".hero"), timeout=10), "从菜单切回按规则分流")
        page.click(f"{card} [data-action=profile-menu]")
        page.click(".menu-item:has-text('更新分流规则')")
        check(wait_until(lambda: "分流规则已更新" in page.inner_text("body"), timeout=10), "从菜单更新分流规则")
        # 策略组的候选来自正在使用的订阅：跟随节点、自动选择、直连，加上筛出来的节点（带延迟）。
        picker = ".policy-groups select[data-group-select='视频']"
        check(wait_until(lambda: page.locator(f"{picker} option").count() == 6, timeout=10), "手动选择的组列出三个特殊候选和筛出来的三个节点")
        check("跟随节点：" in page.locator(f"{picker} option[value='']").inner_text() and "ms" in page.locator(f"{picker} option[value='日本 01']").inner_text(), "跟随节点时显示实际在用的节点，节点带延迟")
        page.select_option(picker, "日本 01")
        check(wait_until(lambda: policy_groups()[0].get("node") == "日本 01"), "给策略组选的节点写入配置文件")
        check(wait_until(lambda: page.input_value(picker) == "日本 01" and page.locator(f"{picker}[disabled]").count() == 0), "切换后下拉框显示选中的节点")
        page.click("[data-action=group-add]")
        page.wait_for_selector(".dialog #group-name")
        check(wait_until(lambda: "全部 5 个节点" in page.inner_text(".dialog [data-group-preview]"), timeout=10), "没有筛选时预览全部节点")
        page.fill(".dialog #group-name", "新加坡")
        page.fill(".dialog #group-filter", "SINGAPORE|新加坡")
        check(wait_until(lambda: "筛选到 1 个节点：新加坡 01" in page.inner_text(".dialog [data-group-preview]")), "预览筛选到的节点（不区分大小写）")
        page.mouse.move(0, 0)
        page.evaluate("document.getElementById('toasts').replaceChildren()")
        shot(page, "10c_group_editor")
        page.fill(".dialog #group-filter", "火星")
        check(wait_until(lambda: "一个节点都没筛到" in page.inner_text(".dialog [data-group-preview]")), "一个都没筛到时提醒")
        page.fill(".dialog #group-filter", "新加坡")
        page.click(".dialog [data-group-type=url-test]")
        page.click(".dialog [data-action=group-save]")
        page.wait_for_selector(".dialog", state="detached", timeout=10000)
        check(wait_until(lambda: "现在用 新加坡 01" in page.inner_text(".policy-groups"), timeout=15), "自动挑选的组显示在用的节点")
        page.mouse.move(0, 0)
        page.evaluate("document.getElementById('toasts').replaceChildren()")
        page.evaluate("document.querySelector('.policy-groups').scrollIntoView({block: 'center'})")
        shot(page, "10b_policy_groups")
        page.click("[data-action=group-menu][data-index='1']")
        page.click(".menu-item:has-text('上移')")
        check(wait_until(lambda: [group["name"] for group in policy_groups()] == ["新加坡", "视频"]), "调整策略组的顺序")
        page.click("[data-action=group-menu][data-index='0']")
        page.click(".menu-item:has-text('删除策略组')")
        page.click(".dialog [data-dialog-result=yes]")
        check(wait_until(lambda: [group["name"] for group in policy_groups()] == ["视频"]), "删除策略组")
        page.click("[data-page=general]")
        page.wait_for_selector("#core-port")
        check("运行中" in page.inner_text(".card:has(#core-port)"), "常规页显示内核在运行")
        page.click("[data-page=proxies]")
        api.call("POST", "/api/use", {"name": "本机代理"})
    else:
        check(wait_until(lambda: "mihomo 内核" in page.inner_text("#page")), "没有内核时提示需要内核")
        page.click("[data-page=connections]")
        page.wait_for_selector(".exits")
        check(wait_until(lambda: "203.0.113.7" in page.inner_text(".exits"), timeout=10) and "内核运行后可以查" in page.inner_text(".exits"), "内核没有运行时只查直连的出口")
        check("内核没有运行" in page.inner_text(".connections >> nth=0"), "内核没有运行时说明连接从哪来")
        page.click("[data-page=proxies]")
    # 删除策略组：指向它的规则改为走节点。
    page.click("[data-page=proxies]")
    page.click("[data-action=group-menu][data-index='0']")
    page.click(".menu-item:has-text('删除策略组')")
    check(wait_until(lambda: "1 条自定义规则、1 个规则集会改为走节点" in page.inner_text(".dialog")), "删除前说明指向它的规则会怎样")
    page.click(".dialog [data-dialog-result=yes]")
    check(wait_until(lambda: policy_groups() == [] and {"value": "netflix.com", "policy": "proxy"} in custom_rules() and rule_sets()[0].get("policy") == "proxy"), "删除策略组后指向它的规则和规则集改为走节点")

    # ---------- 局域网共享 ----------
    page.click("[data-page=share]")
    page.wait_for_selector("#share-port")
    check("未开启" in page.inner_text("#page"), "局域网共享默认关闭")
    share_config = lambda: read_config(config_path).get("share", {})
    page.fill("#share-port", "80")
    page.press("#share-port", "Enter")
    check(wait_until(lambda: "1024~65535" in page.inner_text("#page")), "共享端口太小时提示")
    page.fill("#share-port", str(config["core"]["port"]))
    page.press("#share-port", "Enter")
    port_problem = f"不能和代理内核的端口 {config['core']['port']} 相同"
    check(wait_until(lambda: port_problem in page.inner_text("#page")), "共享端口不能和内核的端口相同")
    share_port = free_port()
    page.fill("#share-port", str(share_port))
    page.press("#share-port", "Enter")
    check(wait_until(lambda: share_config().get("port") == share_port and not page.evaluate("app.saving")), "修改共享端口写入配置文件")
    check(port_problem not in page.inner_text("#page"), "改对后提示消失")
    page.fill("#share-allowed", "192.168.1.20, ps5")
    page.press("#share-allowed", "Enter")
    check(wait_until(lambda: "认不出这些地址：ps5" in page.inner_text("#page")), "允许的设备认不出时提示")
    page.fill("#share-allowed", "192.168.1.20，192.168.2.0/24")
    page.press("#share-allowed", "Enter")
    check(wait_until(lambda: share_config().get("allowed") == "192.168.1.20，192.168.2.0/24"), "允许的设备写入配置文件")
    # 上一次保存的结果回来时页面会重绘，输入框换成新的：刚全选的文字要仍然选着，按删除键才删得掉。
    page.focus("#share-allowed")
    page.evaluate("document.getElementById('share-allowed').select()")
    page.evaluate("renderPage()")
    page.keyboard.press("Delete")
    page.press("#share-allowed", "Enter")
    check(wait_until(lambda: share_config().get("allowed") == ""), "清空允许的设备：局域网里的设备都能用（全选后页面重绘过）")
    if CORE:
        page.click("[data-action=share-toggle]")
        check(wait_until(lambda: f"正在监听端口 {share_port}" in page.inner_text("#page"), timeout=15), "开启共享后内核监听共享端口")
        check(share_config().get("enabled") is True, "共享的开关写入配置文件")
        check(info["http_proxy"] in page.inner_text(".card:has([data-action=share-toggle])"), "本机用其他代理时共享的流量转发给它")
        page.click("[data-action=share-test]")
        check(wait_until(lambda: "共享入口和上游都通" in page.inner_text("#page"), timeout=15), "经共享端口测试")
        # 设备连上来：开着的连接出现在「正在使用的设备」里，关掉后留在「最近的连接」里。
        test_host = info["test_url"].split("/")[2]
        tunnel = socket.create_connection(("127.0.0.1", share_port), timeout=5)
        tunnel.sendall(f"CONNECT {test_host} HTTP/1.1\r\nHost: {test_host}\r\n\r\n".encode())
        check(b" 200 " in tunnel.recv(1024), "经共享入口建立隧道")
        check(wait_until(lambda: "127.0.0.1" in page.inner_text(".share-list >> nth=0"), timeout=10), "正在使用的设备列出连上来的设备")
        tunnel.close()
        check(wait_until(lambda: page.locator(".share-connection").count() > 0 and test_host in page.inner_text(".share-connections"), timeout=10), "最近的连接列出访问的地址")
        check("直连" in page.inner_text(".share-connections"), "最近的连接显示走的出口")
        page.click(".share-connection [data-action=share-rule-menu] >> nth=0")
        check(page.locator(".menu-item").count() == 4 and "走节点" in page.inner_text(".menu") and "诊断" in page.inner_text(".menu"), "最近的连接可以一键添加自定义规则或者诊断")
        page.keyboard.press("Escape")
        check("正在保持唤醒" in page.inner_text("#page"), "共享期间保持唤醒")
        api.call("POST", "/api/dev/battery", {"on_battery": True})
        check(wait_until(lambda: "用电池供电，已暂停" in page.inner_text("#page"), timeout=6), "用电池时暂停保持唤醒")
        page.click("[data-setting='share.keep_awake_on_battery']")
        check(wait_until(lambda: "正在保持唤醒" in page.inner_text("#page"), timeout=6) and share_config().get("keep_awake_on_battery") is True, "设置了用电池时也保持")
        api.call("POST", "/api/dev/battery", {"on_battery": False})
        page.click("[data-action=share-firewall]")
        check(wait_until(lambda: "已允许通过 Windows 防火墙" in page.inner_text(".toasts")), "允许通过 Windows 防火墙")
        check(api.call("GET", "/api/dev/firewall")["allowed"] == 1, "放行防火墙的请求交给了程序")
        page.click("[data-page=proxies]")
        check(wait_until(lambda: page.locator(".share-banner").count() == 1 and info["http_proxy"] in page.inner_text(".share-banner")), "代理页显示局域网共享的状态")
        page.click(".share-banner")
        page.wait_for_selector("#share-port")
        if page.locator("#share-address").count():
            page.click("[data-action=copy-share-address]")
            check(page.evaluate("navigator.clipboard.readText()").endswith(f":{share_port}"), "复制设备上要填的地址")
        else:
            check("没有连上局域网" in page.inner_text("#page"), "没有局域网地址时说明")
        page.mouse.move(0, 0)
        page.evaluate("document.getElementById('main').scrollTop = 0")
        page.evaluate("document.getElementById('toasts').replaceChildren()")
        shot(page, "12_share")
        page.click("[data-action=share-clear]")
        check(wait_until(lambda: page.locator(".share-connection").count() == 0), "清空最近的连接")
        page.click("[data-action=share-toggle]")
        check(wait_until(lambda: share_config().get("enabled") is False and "未开启" in page.inner_text("#page"), timeout=10), "关闭共享")
    else:
        check("局域网共享需要 mihomo 内核" in page.inner_text("#page"), "没有内核时共享页提示需要内核")
        page.click("[data-action=share-toggle]")
        check(wait_until(lambda: "局域网共享没有打开" in page.inner_text(".toasts")), "没有内核时开不了共享")

    # ---------- 网址诊断 ----------
    page.click("[data-page=diagnose]")
    page.wait_for_selector("#diagnose-url")
    page.click("[data-action=diagnose-start]")
    check(wait_until(lambda: "请填写网址" in page.inner_text("#page")), "没填网址时提示")
    page.fill("#diagnose-url", "not a url")
    page.press("#diagnose-url", "Enter")
    check(wait_until(lambda: "认不出这个网址" in page.inner_text("#page")), "认不出的网址时提示")
    page.fill("#diagnose-url", info["test_url"])
    page.press("#diagnose-url", "Enter")
    check(wait_until(lambda: page.locator("#diagnose-headline").count() == 1, timeout=30), "诊断完成后给出结论")
    check(page.inner_text("#diagnose-headline") == "链路正常", "经本机代理访问正常时链路正常")
    check("「本机代理」" in page.inner_text("[data-row=status]") and page.locator("[data-row=dns].skipped").count() == 1 and page.locator("[data-row=proxied].pass").count() == 1 and page.locator("[data-row=node].skipped").count() == 1, "逐项显示检查结果")
    page.mouse.move(0, 0)
    page.evaluate("document.getElementById('toasts').replaceChildren()")
    shot(page, "13_diagnose")
    check_url_summary(page, info)
    page.click("[data-action=diagnose-action][data-kind=copy_report]")
    page.click("[data-copy-preview]")
    page.wait_for_selector(".diagnostic-preview", state="detached")
    check(page.evaluate("navigator.clipboard.readText()") == page.evaluate("app.diagnoseJob.report"), "只有再次明确选择复制才会写入完整报告")
    check(wait_until(lambda: "Proxi 网址诊断" in page.evaluate("navigator.clipboard.readText()")), "复制诊断报告")
    serial = page.evaluate("app.diagnoseJob.serial")
    page.click("[data-action=diagnose-action][data-kind=flush_dns]")
    check(wait_until(lambda: api.call("GET", "/api/dev/dns")["flushes"] == 1 and "已清除 DNS 缓存" in page.inner_text("#toasts")), "结论里可以清除 DNS 缓存")
    check(wait_until(lambda: page.evaluate("app.diagnoseJob.serial") > serial and not page.evaluate("app.diagnoseJob.running") and page.inner_text("#diagnose-headline") == "链路正常", timeout=30), "清除 DNS 缓存后再诊断一次")
    page.click("[data-action=diagnose-perspective][data-value=device]")
    page.click("[data-action=diagnose-start]")
    check(wait_until(lambda: page.locator("#diagnose-headline").count() == 1 and page.inner_text("#diagnose-headline") == "共享入口没在监听", timeout=30), "从设备的视角看，没开共享时说明")
    page.click("[data-action=diagnose-action][data-kind=open_share]")
    check(wait_until(lambda: page.locator("#share-port").count() == 1), "结论里的按钮打开局域网共享页")
    # 命令行的「diagnose 网址」：打开的设置页切到网址诊断并立即诊断。
    api.call("POST", "/api/dev/navigate", {"page": "diagnose", "action": "diagnose", "argument": json.dumps({"url": info["test_url"], "perspective": "pc"})})
    check(wait_until(lambda: page.locator("#diagnose-url").count() == 1 and page.input_value("#diagnose-url") == info["test_url"] and page.locator("#diagnose-headline").count() == 1 and page.inner_text("#diagnose-headline") == "链路正常", timeout=30), "程序请求诊断网址时立即诊断")

    # ---------- 配置同步 ----------
    run_sync_flows(page, api, config_path)

    # ---------- 程序内更新（模拟的发布，开发模式只下载校验、不替换程序） ----------
    # 托盘菜单的「检查更新」：已经打开的设置窗口切到「关于」页并立即检查。
    api.call("POST", "/api/dev/navigate", {"page": "about", "action": "check-update"})
    check(wait_until(lambda: page.locator("[data-action=install-update]").count() == 1, timeout=10), "托盘菜单「检查更新」让打开的设置窗口切到关于页并检查")
    check("99.0.0" in page.inner_text(".infobar") and "新功能一" in page.inner_text(".infobar"), "检查更新显示新版本和更新内容")
    check(page.locator(".nav-item[data-page=about] .nav-badge").count() == 1, "有新版本时导航的「关于」带提示点")
    check((api.call("GET", "/api/state").get("update") or {}).get("latest") == "99.0.0", "记下检查发现的新版本，托盘菜单据此显示版本号")
    # 为「检查更新」新打开的设置窗口也立即检查。用 window.open 打开：与独立设置窗口一样，页面可以自己关闭窗口。
    checks = release_checks["count"]
    with page.expect_popup() as popup:
        page.evaluate(f"window.open({json.dumps(info['url'] + '#about')})")
    updater = popup.value
    updater.wait_for_selector(".about-hero")
    check(wait_until(lambda: release_checks["count"] > checks, timeout=10), "为「检查更新」打开的设置窗口立即检查")
    updater.wait_for_selector("[data-action=install-update]", timeout=10000)
    # 系统通知上的「立即更新」：程序请求页面直接安装，和点「一键更新」走同一个操作。
    updater.evaluate("runRequestedAction('install-update')")
    check(wait_until(lambda: updater.locator(".progress").count() == 1, timeout=3), "下载时显示进度")
    check(wait_until(lambda: updater.is_closed() or "正在重新启动" in updater.inner_text("#page"), timeout=10), "下载校验完成后提示正在重新启动")
    downloaded = os.path.join(info["dir"], "update.download")
    check(os.path.exists(downloaded) and open(downloaded, "rb").read() == FAKE_PROGRAM, "下载的新版本通过校验")
    try:
        if not updater.is_closed():
            updater.wait_for_event("close", timeout=6000)
    except Exception:
        pass
    check(updater.is_closed(), "更新完成后自动关闭旧的设置窗口")

    # ---------- Windows 高对比度主题 ----------
    contrast = page.context.browser.new_context(viewport={"width": 1120, "height": 800}, locale="zh-CN", forced_colors="active")
    high = contrast.new_page()
    high.goto(info["url"])
    high.wait_for_selector(".hero-switch")
    background = high.eval_on_selector(".hero-switch", "element => getComputedStyle(element).backgroundColor")
    marker = high.eval_on_selector(".profile-marker", "element => getComputedStyle(element).backgroundColor")
    check(background not in ("rgba(0, 0, 0, 0)", "transparent") and marker not in ("rgba(0, 0, 0, 0)", "transparent"), "高对比度主题下开关和配置颜色仍然可见")
    contrast.close()

    # ---------- 窄窗口与页面失效 ----------
    page.set_viewport_size({"width": 760, "height": 640})
    check(page.locator(".nav-item span").first.is_hidden(), "窗口较窄时导航只显示图标")
    page.reload()
    page.wait_for_selector(".nav-item")
    check(page.locator(".blocker").count() == 0, "刷新页面后仍可使用")
    other = page.context.new_page()
    other.goto(info["url"].split("?")[0] + "?token=wrong")
    other.wait_for_selector(".blocker")
    check("失效" in other.inner_text(".blocker"), "旧的链接显示已失效")
    other.close()


def read_sync_file(folder):
    path = os.path.join(folder, "config.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except ValueError:
        return None


def write_sync_file(folder, device, config):
    """模拟另一台电脑写入同步文件：先写临时文件再改名。"""
    updated = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".%09dZ" % (time.time_ns() % 1_000_000_000)
    temporary = os.path.join(folder, ".other.tmp")
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump({"format": 1, "updated": updated, "device": device, "config": config}, file, ensure_ascii=False)
    os.replace(temporary, os.path.join(folder, "config.json"))


def run_sync_flows(page, api, config_path):
    folder = os.path.join(tempfile.mkdtemp(prefix="proxi-sync-"), "Proxi")
    page.click("[data-page=sync]")
    page.wait_for_selector("#sync-folder")
    check(page.locator(".nav-item[data-page=sync]").count() == 1 and "没有找到 OneDrive" in page.inner_text("#page"), "配置同步页：没有 OneDrive 时提示填文件夹")

    # 填了相对路径：不开启，提示原因。
    page.fill("#sync-folder", "Proxi")
    page.click("button.switch[data-action=sync-toggle]")
    check(wait_until(lambda: "完整的路径" in page.inner_text("#toasts")), "同步文件夹填相对路径时提示")
    check(not read_config(config_path)["sync"]["enabled"], "填错时不开启同步")
    page.evaluate("document.getElementById('toasts').replaceChildren()")

    # 开启：同步文件夹是空的，把这台电脑的配置写上去。
    page.fill("#sync-folder", folder)
    page.click("button.switch[data-action=sync-toggle]")
    check(wait_until(lambda: api.call("GET", "/api/state")["sync"]["state"] == "synced"), "开启配置同步")
    state = api.call("GET", "/api/state")
    this = state["sync"]["this"]
    written = read_sync_file(folder)
    check(written is not None and written["device"] == this and len(written["config"]["profiles"]) == len(state["config"]["profiles"]), "开启后把这台电脑的配置写进同步文件夹")
    check(all(key not in written["config"] for key in ("core", "tun", "share", "editor", "sync")), "内核、TUN、局域网共享、编辑器和同步本身不写进同步文件")
    config = read_config(config_path)
    check(config["sync"] == {"enabled": True, "folder": folder}, "同步设置写进配置文件")
    check(wait_until(lambda: "已同步" in page.inner_text("#page") and "这台电脑" in page.inner_text("#page")), "页面显示已同步和最近一次改动来自这台电脑")
    check(page.locator("#sync-folder").count() == 0 and folder in page.inner_text("#page"), "开启后显示同步文件夹的位置")
    page.mouse.move(0, 0)
    page.evaluate("document.getElementById('toasts').replaceChildren()")
    shot(page, "15_sync")

    # 另一台电脑改了配置：几秒内收到，本机的设置不变。
    remote = written["config"]
    first = remote["profiles"][0]["name"]
    remote["profiles"][0]["name"] = "同步来的名字"
    remote["notify_seconds"] = 15
    core_port = config["core"]["port"]
    write_sync_file(folder, "另一台电脑", remote)
    check(wait_until(lambda: read_config(config_path)["profiles"][0]["name"] == "同步来的名字", timeout=8), "收到另一台电脑的改动")
    config = read_config(config_path)
    check(config["notify_seconds"] == 15 and config["core"]["port"] == core_port and config["sync"]["enabled"], "收到的改动不影响本机的设置")
    check(wait_until(lambda: "「另一台电脑」" in page.inner_text("#page"), timeout=6), "页面显示最近一次改动来自另一台电脑")

    # 本机改了配置：写进同步文件夹。
    page.click("[data-page=general]")
    page.select_option("select[data-setting=notify_seconds]", "8")
    check(wait_until(lambda: (read_sync_file(folder) or {}).get("device") == this and read_sync_file(folder)["config"]["notify_seconds"] == 8, timeout=8), "本机的改动写进同步文件夹")
    # 只改本机的设置（编辑器）：不写同步文件。
    before = read_sync_file(folder)
    page.fill("#editor", "code")
    page.press("#editor", "Enter")
    check(wait_until(lambda: read_config(config_path)["editor"] == "code"), "修改编辑器")
    time.sleep(3)
    check(read_sync_file(folder)["updated"] == before["updated"], "只改本机的设置时不写同步文件")

    # 「恢复默认设置」只恢复常规页的设置：规则、局域网共享和同步都保留。
    rules_before = config["custom_rules"]
    page.click("[data-action=reset-settings]")
    page.click(".dialog [data-dialog-result=yes]")
    check(wait_until(lambda: read_config(config_path)["notify_seconds"] != 8), "恢复默认设置")
    config = read_config(config_path)
    check(config["custom_rules"] == rules_before and config["sync"]["enabled"] and config["editor"] == "", "恢复默认设置不影响规则和同步")
    check(config["tray_click"] == "settings", "恢复默认设置后单击托盘打开设置")

    # 立即同步、打开文件夹。
    page.click("[data-page=sync]")
    page.click("[data-action=sync-now]")
    check(wait_until(lambda: "一致" in page.inner_text("#toasts")), "立即同步")
    page.click("[data-action=sync-open]")
    time.sleep(0.5)
    check(page.locator(".toast.danger").count() == 0, "打开同步文件夹")

    # 关闭：同步文件留着。
    page.click("button.switch[data-action=sync-toggle]")
    page.click(".dialog [data-dialog-result=yes]")
    check(wait_until(lambda: not read_config(config_path)["sync"]["enabled"]), "关闭配置同步")
    check(read_sync_file(folder) is not None, "关闭后同步文件夹里的文件留着")
    check(wait_until(lambda: page.locator("#sync-folder").count() == 1 and page.input_value("#sync-folder") == folder), "关闭后可以换文件夹")

    # 同步文件夹里已经有不一样的配置：先问怎么处理，选合并。
    remote = read_sync_file(folder)["config"]
    remote["profiles"].append({"id": "premote1", "name": "另一台电脑的配置", "color": "#16a34a", "server": "10.8.8.8:3128", "pac": "", "bypass": "", "no_proxy": "", "apply_to": ["system"]})
    remote["profiles"] = [profile for profile in remote["profiles"] if profile["name"] != "同步来的名字"]
    write_sync_file(folder, "另一台电脑", remote)
    page.click("button.switch[data-action=sync-toggle]")
    page.wait_for_selector("#sync-pending")
    check("来自「另一台电脑」" in page.inner_text("#sync-pending") and page.locator("#sync-pending .choice").count() == 3, "同步文件夹里已有配置时让用户选择怎么处理")
    check(not read_config(config_path)["sync"]["enabled"], "选择之前不开启")
    page.mouse.move(0, 0)
    page.evaluate("document.getElementById('toasts').replaceChildren()")
    shot(page, "15b_sync_pending")
    page.click("#sync-pending .choice[data-choice=merge]")
    check(wait_until(lambda: read_config(config_path)["sync"]["enabled"]), "选择合并后开启")
    names = [profile["name"] for profile in read_config(config_path)["profiles"]]
    check("另一台电脑的配置" in names and "同步来的名字" in names, "合并后两边的配置都在")
    check(wait_until(lambda: read_sync_file(folder)["device"] == this and len(read_sync_file(folder)["config"]["profiles"]) == len(names)), "合并的结果写进同步文件夹")
    # 同步文件在请求返回之前就写好了，页面要等返回的状态到了才重绘。
    check(wait_until(lambda: page.locator("#sync-pending").count() == 0), "选择后不再提示")

    # 恢复：关闭同步，配置名字改回来，免得影响后面的测试。
    api.call("POST", "/api/sync/disable")
    config = api.call("GET", "/api/state")["config"]
    config["profiles"] = [profile for profile in config["profiles"] if profile["name"] != "另一台电脑的配置"]
    for profile in config["profiles"]:
        if profile["name"] == "同步来的名字":
            profile["name"] = first
    api.call("PUT", "/api/config", config)
    page.click("[data-page=proxies]")


if __name__ == "__main__":
    main()
