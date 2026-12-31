package main

import (
	"bytes"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"unicode"
)

// 对应 Mac 版 AppConfig 的 profiles。只交换上游代理，不混入系统设置、内核配置和同步凭据。
type macProfile struct {
	ID          string   `json:"id"`
	Name        string   `json:"name"`
	Color       string   `json:"color"`
	Kind        string   `json:"kind"`
	Host        string   `json:"host"`
	Port        int      `json:"port"`
	PacURL      string   `json:"pacURL"`
	Bypass      string   `json:"bypass"`
	NoProxy     string   `json:"noProxy"`
	Targets     []string `json:"targets"`
	Username    string   `json:"username,omitempty"`
	HasPassword bool     `json:"hasPassword,omitempty"`
	Engine      bool     `json:"engine,omitempty"`
}

type macTransfer[T any] struct {
	Profiles []T      `json:"profiles"`
	Skipped  []string `json:"skipped"`
}

// Mac 的默认例外含 169.254/16 和 172.16.0.0/12。WinINET 用通配符，
// 非整字节的 IPv4 前缀按下一个字节边界精确展开，不能直接扩大到整个网段。
func windowsBypass(text string) (string, error) {
	var values []string
	for _, entry := range strings.FieldsFunc(text, func(r rune) bool { return unicode.IsSpace(r) || r == ',' || r == ';' }) {
		if !strings.Contains(entry, "/") {
			values = append(values, entry)
			continue
		}
		host, mask, _ := strings.Cut(entry, "/")
		if parts := strings.Split(host, "."); len(parts) < 4 && !strings.Contains(host, ":") {
			host += strings.Repeat(".0", 4-len(parts))
		}
		prefix, err := netip.ParsePrefix(host + "/" + mask)
		if err != nil || !prefix.Addr().Is4() || prefix.Bits() == 0 {
			return "", errors.New("有 Windows 无法转换的例外网段")
		}
		octets := prefix.Masked().Addr().As4()
		size := (prefix.Bits() + 7) / 8
		count := 1 << (size*8 - prefix.Bits())
		if len(values)+count > 1024 {
			return "", errors.New("例外网段展开后过多")
		}
		for range count {
			value := strings.Join(strings.Split(netip.AddrFrom4(octets).String(), ".")[:size], ".")
			if size < 4 {
				value += ".*"
			}
			values = append(values, value)
			octets[size-1]++
		}
	}
	return strings.Join(values, ";"), nil
}

// PAC 文件路径和网址中的凭据不随配置跨设备传递。
func portablePAC(address string) bool {
	u, err := url.Parse(address)
	return err == nil && (u.Scheme == "http" || u.Scheme == "https") && u.Hostname() != "" && u.User == nil && u.RawQuery == "" && u.Fragment == ""
}

func (source macProfile) windowsProfile() (Profile, error) {
	var p Profile
	switch {
	case source.Engine:
		return p, errors.New("内置代理引擎由本机管理")
	case source.Username != "" || source.HasPassword:
		return p, errors.New("需要登录，不能迁移钥匙串凭据")
	case len(source.Targets) == 0:
		return p, errors.New("缺少生效范围")
	}
	p.Name = strings.TrimSpace(source.Name)
	p.Color = strings.ToLower(source.Color)
	p.NoProxy = source.NoProxy
	for _, value := range []string{p.Name, p.NoProxy, source.Bypass, source.Host, source.PacURL} {
		if strings.IndexFunc(value, unicode.IsControl) >= 0 {
			return p, errors.New("字段包含控制字符")
		}
	}
	var err error
	p.Bypass, err = windowsBypass(source.Bypass)
	if err != nil {
		return p, err
	}
	for _, target := range source.Targets {
		if target == "environment" {
			target = targetEnv
		}
		if !containsString(validTargets, target) {
			return p, errors.New("不支持此生效范围")
		}
		if !p.Has(target) {
			p.ApplyTo = append(p.ApplyTo, target)
		}
	}
	switch source.Kind {
	case "http", "socks5":
		host := strings.TrimSpace(source.Host)
		if strings.HasPrefix(host, "[") && strings.HasSuffix(host, "]") {
			host = host[1 : len(host)-1]
		}
		if strings.ContainsAny(host, "[];=\\") || strings.IndexFunc(host, unicode.IsSpace) >= 0 || (strings.Contains(host, ":") && net.ParseIP(host) == nil) {
			return p, errors.New("主机地址格式有误")
		}
		p.Server = net.JoinHostPort(host, strconv.Itoa(source.Port))
		if source.Kind == "socks5" {
			p.Server = "socks5://" + p.Server
		}
	case "pac":
		if !portablePAC(source.PacURL) {
			return p, errors.New("PAC 需使用不含登录信息、查询参数或片段的 HTTP 或 HTTPS 网址")
		}
		p.Pac = source.PacURL
	default:
		return p, errors.New("不是 HTTP、SOCKS5 或 PAC 配置")
	}
	if err := validateProfile(&p); err != nil {
		return p, err
	}
	return p, nil
}

func importMacProfiles(config *Config, data []byte) (macTransfer[Profile], error) {
	result := macTransfer[Profile]{Profiles: []Profile{}, Skipped: []string{}}
	var file struct {
		Format   int               `json:"format"`
		Profiles []json.RawMessage `json:"profiles"`
	}
	if err := json.Unmarshal(bytes.TrimPrefix(data, []byte("\xef\xbb\xbf")), &file); err != nil || file.Profiles == nil || file.Format < 1 || file.Format > 2 {
		return result, errors.New("请选择 Mac 版 Proxi 的 config.json（格式 1 或 2）")
	}
	existing := map[string]bool{}
	for _, p := range config.Profiles {
		existing[strings.ToLower(p.Name)] = true
	}
	for i, row := range file.Profiles {
		source := macProfile{Color: profilePalette[(len(config.Profiles)+len(result.Profiles))%len(profilePalette)], Targets: []string{"system"}}
		if err := json.Unmarshal(row, &source); err != nil {
			result.Skipped = append(result.Skipped, fmt.Sprintf("第 %d 项格式有误", i+1))
			continue
		}
		p, err := source.windowsProfile()
		key := strings.ToLower(p.Name)
		if err == nil && existing[key] {
			err = errors.New("已有同名配置")
		}
		if err != nil {
			result.Skipped = append(result.Skipped, fmt.Sprintf("第 %d 项 · %s", i+1, err))
			continue
		}
		existing[key] = true
		result.Profiles = append(result.Profiles, p)
	}
	return result, nil
}

func exportMacProfiles(config *Config) macTransfer[macProfile] {
	result := macTransfer[macProfile]{Profiles: []macProfile{}, Skipped: []string{}}
	for _, p := range config.Profiles {
		out := macProfile{Name: p.Name, Color: p.Color, Kind: p.Kind(), Bypass: p.Bypass, NoProxy: p.NoProxy}
		for _, target := range p.ApplyTo {
			if target == targetEnv {
				target = "environment"
			}
			out.Targets = append(out.Targets, target)
		}
		switch {
		case p.IsSubscription() || p.Kind() == "custom":
			result.Skipped = append(result.Skipped, p.Name+" · 订阅或按协议指定")
			continue
		case p.Pac != "":
			if p.Server != "" || !portablePAC(p.Pac) {
				result.Skipped = append(result.Skipped, p.Name+" · PAC 带备用服务器、本机路径、登录信息或网址参数")
				continue
			}
			out.PacURL = p.Pac
		default:
			scheme, address := splitScheme(p.Server)
			if scheme == "https" || scheme == "socks5h" {
				result.Skipped = append(result.Skipped, p.Name+" · Mac 不支持此协议")
				continue
			}
			if p.Kind() == "socks" {
				out.Kind = "socks5"
			}
			host, port, err := net.SplitHostPort(address)
			if err != nil || strings.ContainsAny(host, "@/;?#\\") {
				result.Skipped = append(result.Skipped, p.Name+" · 无法转换地址")
				continue
			}
			out.Host = host
			out.Port, _ = strconv.Atoi(port)
		}
		// Windows 的配置标识与 Swift UUID 不通用，另建 UUID，避免误关联 Mac 钥匙串。
		var id [16]byte
		_, _ = rand.Read(id[:])
		id[6] = id[6]&0x0f | 0x40
		id[8] = id[8]&0x3f | 0x80
		out.ID = fmt.Sprintf("%x-%x-%x-%x-%x", id[0:4], id[4:6], id[6:8], id[8:10], id[10:16])
		result.Profiles = append(result.Profiles, out)
	}
	return result
}

// 两个方向都只做预览。保存沿用设置页的配置校验与写入流程。
func (settings *SettingsServer) handleMacProfiles(w http.ResponseWriter, r *http.Request) {
	state := settings.backend.State()
	if state.Config == nil || state.ConfigError != "" {
		writeError(w, http.StatusConflict, "请先修复本机配置文件")
		return
	}
	if r.Method == http.MethodGet {
		writeJson(w, http.StatusOK, exportMacProfiles(state.Config))
		return
	}
	data, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1<<20))
	if err != nil {
		writeError(w, http.StatusBadRequest, "无法读取配置，文件不能超过 1 MB")
		return
	}
	preview, err := importMacProfiles(state.Config, data)
	if err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}
	writeJson(w, http.StatusOK, preview)
}

// 只接收选中项。预览后可能已经同步了其他改动，因此在引擎线程上用最新配置追加并校验。
func (engine *Engine) appendMacProfiles(profiles []Profile) error {
	if engine.config == nil || engine.configError != "" || readConfigStamp(engine.paths.Config) != engine.configStamp {
		return errors.New("配置文件有变化或错误，请检查后重新预览")
	}
	if len(profiles) == 0 {
		return errors.New("请先选择要导入的配置")
	}
	for _, p := range profiles {
		if p.Id != "" || p.Rules != "" || p.IsSubscription() || p.Kind() == "custom" || (p.Pac != "" && (p.Server != "" || !portablePAC(p.Pac))) {
			return errors.New("配置不符合互传要求，请重新预览")
		}
	}
	next := engine.config.Clone()
	next.Profiles = append(next.Profiles, profiles...)
	normalizeConfig(next)
	if err := validateConfig(next); err != nil {
		return err
	}
	return engine.SaveConfig(next)
}

func (settings *SettingsServer) handleAppendMacProfiles(w http.ResponseWriter, r *http.Request) {
	var profiles []Profile
	if !decodeJsonBody(w, r, &profiles) {
		return
	}
	settings.respondState(w, r, settings.backend.AppendMacProfiles(profiles))
}
