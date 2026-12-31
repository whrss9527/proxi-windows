package main

import (
	"encoding/binary"
	"encoding/json"
	"net"
	"net/http"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestDnsConfig(t *testing.T) {
	old, err := parseConfig("{}")
	if err != nil || old.Dns.Enabled || len(old.Dns.Nameservers) == 0 || old.Dns.Policies == nil {
		t.Fatalf("旧配置应保持关闭并补齐默认服务器：%+v %v", old, err)
	}
	config, err := parseConfig(`{"dns":{"enabled":true,"policies":[
		{"domain":" EXAMPLE.com. ","servers":[" 10.0.0.53:5353 ","[::1]:53"]},
		{"domain":"+.example.com","servers":["tls://dns.example.com:853"]},
		{"domain":"*.example.com","servers":["https://dns.example.com/dns-query"]}
	]}}`)
	if err != nil {
		t.Fatal(err)
	}
	if policy := config.Dns.Policies[0]; policy.Domain != "example.com" || policy.Servers[0] != "10.0.0.53:5353" {
		t.Fatalf("域名或服务器没有整理：%+v", policy)
	}
	copied := config.Clone()
	copied.Dns.Policies[0].Servers[0] = "127.0.0.1"
	copied.Dns.Nameservers[0] = "127.0.0.1"
	text, err := json.Marshal(config)
	if err != nil {
		t.Fatal(err)
	}
	saved, err := parseConfig(string(text))
	if err != nil || !reflect.DeepEqual(saved.Dns, config.Dns) || saved.Dns.Policies[0].Servers[0] != "10.0.0.53:5353" || saved.Dns.Nameservers[0] != old.Dns.Nameservers[0] {
		t.Errorf("保存或修改副本不应影响原映射：%+v %v", saved, err)
	}
	for _, text := range []string{
		`{"policies":[{"domain":"EXAMPLE.COM.","servers":["system"]},{"domain":"example.com","servers":["10.0.0.53"]}]}`,
		`{"policies":[{"domain":"example.com","servers":[]}]}`,
		`{"policies":[{"domain":"example.com","servers":["10.0.0.53","bad"]}]}`,
		`{"nameservers":[]}`, `{"bootstrap":[]}`, `{"bootstrap":["https://dns.example.com"]}`, `{"fallback":["bad"]}`,
	} {
		if _, err := parseConfig(`{"dns":` + text + `}`); err == nil {
			t.Errorf("应拒绝 %s", text)
		}
	}
	for _, domain := range []string{"", "+.", "*.", "https://example.com", "example.com/path", "example..com", "example.com..", "*.example..com", "*..com", "foo+bar"} {
		if _, err := parseConfig(`{"dns":{"policies":[{"domain":"` + domain + `","servers":["system"]}]}}`); err == nil {
			t.Errorf("应拒绝域名 %q", domain)
		}
	}
	for _, server := range []string{"", "127.0.0.1:0", "10.0.0.53:65536", "10.0.0.53:abc", "[::1]:bad", "https://", "https:///dns-query", "tls://dns.test:70000", "ftp://dns.test", "https://dns.test:", "tcp://bad host", "https://dns.test/#foo"} {
		if validDnsServer(server, false) {
			t.Errorf("应拒绝服务器 %q", server)
		}
	}
	for _, server := range []string{"223.5.5.5", "10.0.0.53:5353", "::1", "[::1]:5353", "https://dns.test/dns-query", "tls://dns.test:853", "udp://127.0.0.1:53", "system", "dhcp://en0", "quic://[::1]:853"} {
		if !validDnsServer(server, false) {
			t.Errorf("应接受服务器 %q", server)
		}
	}
}

func TestDnsCoreSettings(t *testing.T) {
	fixture, core, _ := newSubscriptionFixture(t, subscriptionTestConfig)
	engine := fixture.engine
	recordTestSubscription(t, engine, engine.Config().FindProfile("机场"))
	config := engine.Config().Clone()
	config.Dns.Enabled = true
	config.Dns.Policies = []DnsPolicy{{Domain: "+.corp.example", Servers: []string{"10.0.0.53", "10.0.0.54:5353"}}}
	config.Dns.Fallback = []string{"::1"}
	if err := engine.SaveConfig(config); err != nil {
		t.Fatal(err)
	}
	settings := core.last()
	parse := func() *coreDns {
		t.Helper()
		var doc coreConfigFile
		if err := json.Unmarshal(coreConfigText(settings, "127.0.0.1:9090", "test"), &doc); err != nil {
			t.Fatal(err)
		}
		return doc.Dns
	}
	if dns := parse(); dns == nil || dns.EnhancedMode != "" || !reflect.DeepEqual(dns.NameserverPolicy["+.corp.example"], config.Dns.Policies[0].Servers) ||
		!reflect.DeepEqual(dns.Fallback, []string{"[::1]#" + coreTopGroup}) || dns.FallbackFilter["geoip"] != false {
		t.Fatalf("未生成域名映射或备用 DNS：%+v", dns)
	}
	settings.Tun = true
	settings.GeoReady = true
	settings.Dns.FallbackViaProxy = false
	if dns := parse(); dns.EnhancedMode != "fake-ip" || len(dns.FakeIpFilter) == 0 || len(dns.NameserverPolicy) != 1 || dns.Fallback[0] != "::1" || dns.FallbackFilter["geoip"] != true {
		t.Errorf("TUN 应保留原设置并使用自定义映射：%+v", dns)
	}
	settings.Dns.Enabled = false
	if dns := parse(); dns.EnhancedMode != "fake-ip" || len(dns.NameserverPolicy) > 0 || len(dns.Fallback) > 0 {
		t.Errorf("关闭后应恢复 TUN 默认 DNS：%+v", dns)
	}
	settings.Tun = false
	if parse() != nil {
		t.Error("没开 TUN 和自定义 DNS 时继续使用系统 DNS")
	}
}

// 用两个本机 UDP 服务回答不同的 A 记录，验证真实内核的精确、后缀和一级子域名匹配。
func testDnsServer(t *testing.T, last byte) string {
	t.Helper()
	conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { conn.Close() })
	go func() {
		buf := make([]byte, 1500)
		for {
			n, addr, err := conn.ReadFrom(buf)
			if err != nil {
				return
			}
			end := 12
			for end < n && buf[end] != 0 {
				end += int(buf[end]) + 1
			}
			end += 5
			if end > n || binary.BigEndian.Uint32(buf[end-4:end]) != 0x00010001 {
				continue
			}
			// 保留查询 ID 和问题，附一条零 TTL 的 A 记录，忽略客户端的 EDNS 扩展。
			copy(buf[2:12], []byte{0x81, 0x80, 0, 1, 0, 1, 0, 0, 0, 0})
			reply := append(buf[:end], 0xc0, 0x0c, 0, 1, 0, 1, 0, 0, 0, 0, 0, 4, 203, 0, 113, last)
			_, _ = conn.WriteTo(reply, addr)
		}
	}()
	return conn.LocalAddr().String()
}

func TestDnsMappingWithMihomo(t *testing.T) {
	binary := requireCoreBinary(t)
	dir := t.TempDir()
	port, err := freeProxyPort()
	if err != nil {
		t.Fatal(err)
	}
	if err := writeSubscriptionFile(dir, "pa", []byte("proxies:\n  - {name: a, type: http, server: 127.0.0.1, port: 1}\n")); err != nil {
		t.Fatal(err)
	}
	dns := defaultDnsConfig()
	dns.Enabled = true
	dns.Nameservers = []string{testDnsServer(t, 11)}
	dns.Fallback = nil
	mapped := testDnsServer(t, 22)
	for _, pattern := range []string{"exact.test", "+.suffix.test", "*.single.test"} {
		dns.Policies = append(dns.Policies, DnsPolicy{Domain: pattern, Servers: []string{mapped}})
	}
	settings := CoreSettings{Binary: binary, Dir: dir, Port: port, Dns: dns, Active: "pa", Mode: "rule",
		TestUrl: "http://127.0.0.1:1/", Subscriptions: []CoreSubscription{{Id: "pa", Revision: "1"}}}
	core := newCore(nil)
	defer core.Stop()
	if err := core.Wait(core.Sync(settings), 30*time.Second); err != nil {
		t.Fatal(err)
	}
	for _, domain := range []string{"exact.test", "a.exact.test", "suffix.test", "a.b.suffix.test", "a.single.test", "single.test", "a.b.single.test", "unmapped.test"} {
		var response struct{ Answer []struct{ Data string } }
		if err := core.request(http.MethodGet, "/dns/query?name="+domain+"&type=A", nil, &response, 5*time.Second); err != nil {
			t.Fatal(err)
		}
		want := "203.0.113.11"
		if domain == "exact.test" || strings.HasSuffix(domain, "suffix.test") || domain == "a.single.test" {
			want = "203.0.113.22"
		}
		if len(response.Answer) != 1 || response.Answer[0].Data != want {
			t.Errorf("解析 %s 应得到 %s，实际应答 %+v", domain, want, response)
		}
	}
}
