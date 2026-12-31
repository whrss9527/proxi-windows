package main

import (
	"net/http"
	"time"
)

// 监控窗口只拿用于算速率的计数器，不传连接的目标、路径和分流信息。
type monitorConnection struct {
	ID      string `json:"id"`
	Process string `json:"process"`
	TrafficTotal
}

type monitorSample struct {
	Time        int64               `json:"time"`
	Received    uint64              `json:"received"`
	Sent        uint64              `json:"sent"`
	Available   bool                `json:"available"`
	Running     bool                `json:"running"`
	CoreTime    int64               `json:"core_time"`
	Connections []monitorConnection `json:"connections"`
}

func (service *subscriptionService) Monitor() monitorSample {
	// 仅监控页可见时收到请求。独立读物理网卡，不受托盘网速显示偏好的影响。
	received, sent, ok := readInterfaceTotals()
	sample := monitorSample{Time: time.Now().UnixMilli(), Received: received, Sent: sent, Available: ok, Connections: []monitorConnection{}}
	m := service.connections
	m.mutex.Lock()
	defer m.mutex.Unlock()
	sample.Running = m.running
	sample.CoreTime = m.sampleTime.UnixMilli()
	for _, r := range m.active {
		if !r.Share {
			sample.Connections = append(sample.Connections, monitorConnection{ID: r.Id, Process: r.Process, TrafficTotal: TrafficTotal{Upload: r.Upload, Download: r.Download}})
		}
	}
	return sample
}

func (settings *SettingsServer) handleMonitor(w http.ResponseWriter, r *http.Request) {
	writeJson(w, http.StatusOK, settings.backend.Monitor())
}
