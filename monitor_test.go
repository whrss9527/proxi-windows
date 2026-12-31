package main

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestMonitorSample(t *testing.T) {
	fixture := newSettingsFixture(t, "")
	m := fixture.backend.connections
	m.mutex.Lock()
	m.sampleTime = time.UnixMilli(123456)
	m.running = true
	m.active = []ConnectionRecord{
		{Id: "c1", Process: "app.exe", Host: "private.example", Download: 3000, Upload: 500},
		{Id: "c2", Client: "192.168.0.12", Share: true, Download: 12345},
	}
	m.mutex.Unlock()
	status, body := fixture.request(t, "GET", "/api/monitor", nil, nil)
	var sample monitorSample
	if status != 200 || json.Unmarshal(body, &sample) != nil || sample.CoreTime != 123456 || !sample.Running || len(sample.Connections) != 1 || sample.Connections[0].Download != 3000 || sample.Connections[0].Upload != 500 || strings.Contains(string(body), "private.example") || strings.Contains(string(body), "192.168.0.12") {
		t.Fatalf("监控不应携带目标或共享连接：%s", body)
	}
}
