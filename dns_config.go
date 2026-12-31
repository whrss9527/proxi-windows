package main

import (
	"errors"
	"fmt"
	"net/netip"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"unicode"
)

// DnsConfig 只供订阅使用的代理内核解析域名，不改 Windows 的 DNS 设置。
type DnsConfig struct {
	Enabled          bool        `json:"enabled"`
	Nameservers      []string    `json:"nameservers"`
	Bootstrap        []string    `json:"bootstrap"`
	Fallback         []string    `json:"fallback"`
	FallbackViaProxy bool        `json:"fallback_via_proxy"`
	Policies         []DnsPolicy `json:"policies"`
}

type DnsPolicy struct {
	Domain  string   `json:"domain"`
	Servers []string `json:"servers"`
}

func defaultDnsConfig() DnsConfig {
	return DnsConfig{
		Nameservers:      []string{"https://doh.pub/dns-query", "https://dns.alidns.com/dns-query"},
		Bootstrap:        []string{"223.5.5.5", "119.29.29.29"},
		Fallback:         []string{"https://1.1.1.1/dns-query", "https://dns.google/dns-query"},
		FallbackViaProxy: true,
		Policies:         []DnsPolicy{},
	}
}

func (dns DnsConfig) clone() DnsConfig {
	dns.Nameservers = slices.Clone(dns.Nameservers)
	dns.Bootstrap = slices.Clone(dns.Bootstrap)
	dns.Fallback = slices.Clone(dns.Fallback)
	dns.Policies = slices.Clone(dns.Policies)
	for i := range dns.Policies {
		dns.Policies[i].Servers = slices.Clone(dns.Policies[i].Servers)
	}
	return dns
}

func (dns *DnsConfig) normalize() {
	trim := func(servers []string) {
		for i, server := range servers {
			servers[i] = strings.TrimSpace(server)
		}
	}
	trim(dns.Nameservers)
	trim(dns.Bootstrap)
	trim(dns.Fallback)
	if dns.Fallback == nil {
		dns.Fallback = []string{}
	}
	if dns.Policies == nil {
		dns.Policies = []DnsPolicy{}
	}
	for i := range dns.Policies {
		policy := &dns.Policies[i]
		policy.Domain = strings.ToLower(strings.TrimSpace(policy.Domain))
		if !strings.HasSuffix(policy.Domain, "..") {
			policy.Domain = strings.TrimSuffix(policy.Domain, ".")
		}
		trim(policy.Servers)
	}
}

// 纯 IP（可带端口）、系统 DNS，以及内核支持的带协议地址。主机名必须指定协议。
func validDnsServer(server string, ipOnly bool) bool {
	if ip, err := netip.ParseAddr(server); err == nil {
		return ip.Zone() == ""
	}
	if addr, err := netip.ParseAddrPort(server); err == nil {
		return addr.Port() != 0 && addr.Addr().Zone() == ""
	}
	if strings.HasPrefix(server, "[") && strings.HasSuffix(server, "]") {
		ip, err := netip.ParseAddr(server[1 : len(server)-1])
		return err == nil && ip.Is6() && ip.Zone() == ""
	}
	if ipOnly {
		return false
	}
	if server == "system" || server == "system://" {
		return true
	}
	if strings.ContainsAny(server, ",，\"#") || strings.IndexFunc(server, unicode.IsSpace) >= 0 {
		return false
	}
	endpoint, err := url.Parse(server)
	if err != nil || endpoint.Hostname() == "" || endpoint.User != nil || strings.HasSuffix(endpoint.Host, ":") {
		return false
	}
	switch endpoint.Scheme {
	case "https", "http", "tls", "udp", "tcp", "quic", "dhcp":
	default:
		return false
	}
	if port := endpoint.Port(); port != "" {
		if value, err := strconv.ParseUint(port, 10, 16); err != nil || value == 0 {
			return false
		}
	}
	host := endpoint.Hostname()
	if ip, err := netip.ParseAddr(host); err == nil {
		return ip.Zone() == "" && ip.Is6() == strings.HasPrefix(endpoint.Host, "[")
	}
	return !strings.HasPrefix(endpoint.Host, "[") && ruleDomainPattern.MatchString(strings.ToLower(host))
}

func (dns DnsConfig) validate() error {
	if len(dns.Nameservers) == 0 {
		return errors.New("至少填一个 DNS 服务器")
	}
	if len(dns.Bootstrap) == 0 {
		return errors.New("至少填一个解析 DNS 服务器域名用的 IP")
	}
	for _, server := range dns.Bootstrap {
		if !validDnsServer(server, true) {
			return errors.New("解析 DNS 服务器域名请填写 IP 地址")
		}
	}
	validateServers := func(servers []string) error {
		for i, server := range servers {
			if !validDnsServer(server, false) {
				return fmt.Errorf("第 %d 个 DNS 服务器地址无效，请填写 IP、IP:端口或带协议的地址", i+1)
			}
		}
		return nil
	}
	if err := validateServers(dns.Nameservers); err != nil {
		return err
	}
	if err := validateServers(dns.Fallback); err != nil {
		return fmt.Errorf("备用 DNS：%w", err)
	}
	seen := map[string]bool{}
	for _, policy := range dns.Policies {
		domain := policy.Domain
		host := domain
		if strings.HasPrefix(host, "+.") || strings.HasPrefix(host, "*.") {
			host = host[2:]
		} else {
			host = strings.TrimPrefix(host, ".")
		}
		if !ruleDomainPattern.MatchString(host) {
			return fmt.Errorf("认不出域名「%s」，请只填域名或子域名匹配模式", domain)
		}
		if seen[domain] {
			return fmt.Errorf("「%s」已有 DNS 映射，请编辑现有映射", domain)
		}
		seen[domain] = true
		if len(policy.Servers) == 0 {
			return fmt.Errorf("「%s」没有填 DNS 服务器", domain)
		}
		if err := validateServers(policy.Servers); err != nil {
			return fmt.Errorf("「%s」的%w", domain, err)
		}
	}
	return nil
}
