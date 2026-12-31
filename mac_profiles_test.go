package main

import (
	"encoding/json"
	"reflect"
	"regexp"
	"strings"
	"testing"
)

func TestMacProfilesPreview(t *testing.T) {
	fixture := newSettingsFixture(t, `{"profiles":[{"name":"Office","server":"old.local:8080"}]}`)
	data := `{
		"format":2, "disableOnExit":true,
		"profiles":[
			{"name":"Windows 测试","color":"#2563EB","kind":"http","host":"proxy.local","port":8080,"targets":["system","environment","git","npm"],"bypass":"localhost, 127.0.0.1, *.local, 169.254/16, 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16","noProxy":"localhost,example.org"},
			{"name":"SOCKS","kind":"socks5","host":"::1","port":1080,"targets":["environment"]},
			{"name":"PAC","kind":"pac","pacURL":"https://example.net/proxy.pac"},
			{"name":"office","kind":"http","host":"new.local","port":8888},
			{"name":"PAC","kind":"pac","pacURL":"file:///private/secret"},
			{"name":"密钥","kind":"http","host":"other.local","port":8080,"username":"alice","hasPassword":true},
			{"name":"引擎","kind":"http","engine":true,"port":1080},
			{"name":"错误","kind":"http","host":"x","port":0},
			{"name":"不支持","kind":"http","host":"y","port":80,"targets":["future"]},
			{"name":"凭据","kind":"pac","pacURL":"http://alice:secret@example.org/proxy.pac"},
			{"name":"重复","kind":"socks5","host":"[::1]","port":9999,"targets":[]},
			{"name":"SOCKS","kind":"socks5","host":"localhost","port":1080},
			null
		]
	}`
	status, body := fixture.request(t, "POST", "/api/profiles/mac", data, nil)
	var view macTransfer[Profile]
	if status != 200 || json.Unmarshal(body, &view) != nil || len(view.Profiles) != 3 || len(view.Skipped) != 10 {
		t.Fatalf("预览：%d %s", status, body)
	}
	if strings.Contains(string(body), "alice") || strings.Contains(string(body), "secret") {
		t.Fatal("不应回显凭据")
	}
	first := view.Profiles[0]
	if first.Server != "proxy.local:8080" || first.Color != "#2563eb" || first.NoProxy != "localhost,example.org" || !reflect.DeepEqual(first.ApplyTo, validTargets) {
		t.Fatal(first)
	}
	if !strings.Contains(first.Bypass, "169.254.*;10.*;172.16.*;172.17.*") || !strings.HasSuffix(first.Bypass, "172.31.*;192.168.*") {
		t.Fatal(first.Bypass)
	}
	if view.Profiles[1].Server != "socks5://[::1]:1080" || !view.Profiles[1].Has(targetEnv) || view.Profiles[2].Pac != "https://example.net/proxy.pac" {
		t.Fatal(view.Profiles)
	}
	state := fixture.backend.State()
	if len(state.Config.Profiles) != 1 || state.Config.DisableOnExit || state.Config.Profiles[0].Server != "old.local:8080" {
		t.Fatal("预览改变了本机配置")
	}
	for _, bad := range []string{`{}`, `{"format":3,"profiles":[]}`, `{"format":2,"profiles":null}`, data + "{}"} {
		if status, _ := fixture.request(t, "POST", "/api/profiles/mac", bad, nil); status != 400 {
			t.Errorf("应拒绝无效文件：%s", bad)
		}
	}
}

func TestMacProfilesRoundTrip(t *testing.T) {
	config, err := parseConfig(`{"profiles":[
		{"name":"A","server":"127.0.0.1:7890","apply_to":["env","system","git","npm"]},
		{"name":"B","server":"socks5://[2001:db8::1]:8080","no_proxy":"www.test"},
		{"name":"C","pac":"https://example.org/proxy.pac"},
		{"name":"D","subscription":"https://example.org?secret"},
		{"name":"E","server":"http=a:1080;https=b:1081"},
		{"name":"F","server":"a:1080","pac":"https://example.org/proxy.pac"},
		{"name":"G","pac":"http://user:secret@example.org/proxy.pac"},
		{"name":"H","server":"https://example.org:444"},
		{"name":"I","pac":"https://example.org/a.pac?token=secret"}
	]}`)
	if err != nil {
		t.Fatal(err)
	}
	result := exportMacProfiles(config)
	if len(result.Profiles) != 3 || len(result.Skipped) != 6 {
		t.Fatal(result)
	}
	data, err := json.Marshal(map[string]any{"format": 2, "profiles": result.Profiles})
	if err != nil || strings.Contains(string(data), "secret") || !strings.Contains(string(data), "environment") {
		t.Fatalf("导出错误：%s", data)
	}
	uuid := regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	for _, p := range result.Profiles {
		if !uuid.MatchString(p.ID) {
			t.Fatal("标识不符合 UUID 格式")
		}
	}
	roundTrip, err := importMacProfiles(defaultConfig(), data)
	if err != nil || len(roundTrip.Profiles) != 3 {
		t.Fatalf("重新导入：%v %v", err, roundTrip)
	}
	for i, profile := range roundTrip.Profiles {
		want := config.Profiles[i]
		want.Id = ""
		if !reflect.DeepEqual(profile, want) {
			t.Fatalf("往返不一致：%+v %+v", profile, want)
		}
	}
}

func TestAppendMacProfilesToLatestConfig(t *testing.T) {
	fixture := newSettingsFixture(t, `{"profiles":[{"name":"A","server":"a.local:80"}]}`)
	const path = "/api/profiles/mac/append"
	profiles := []Profile{{Name: "B", Server: "b.local:80", ApplyTo: []string{"system"}}}
	changed := fixture.backend.State().Config.Clone()
	changed.Theme = "dark"
	changed.Profiles = append(changed.Profiles, Profile{Name: "C", Server: "c.local:80"})
	normalizeConfig(changed)
	if err := fixture.backend.SaveConfig(changed); err != nil {
		t.Fatal(err)
	}
	if status, data := fixture.request(t, "POST", path, profiles, nil); status != 200 {
		t.Fatalf("追加失败：%s", data)
	}
	if status, _ := fixture.request(t, "POST", path, profiles, nil); status != 409 {
		t.Fatal("不能覆盖已有的配置")
	}
	config := fixture.backend.State().Config
	if len(config.Profiles) != 3 || config.Profiles[1].Name != "C" || config.Profiles[2].Name != "B" || config.Theme != "dark" {
		t.Fatalf("应保留预览后的设置变化：%+v", config)
	}
}
