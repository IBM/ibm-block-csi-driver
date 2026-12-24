/**
 * Copyright 2024 IBM Corp.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package device_connectivity

import (
	"context"
	"path/filepath"
	"strings"

	"github.com/ibm/ibm-block-csi-driver/node/logger"
	"github.com/ibm/ibm-block-csi-driver/node/pkg/driver/executer"
	"github.com/ibm/ibm-block-csi-driver/node/pkg/driver/mount"
)

const (
	nvmeTransportTCP   = "tcp"
	defaultNvmeTcpPort = "4420"
)

type OsDeviceConnectivityNvmeOTcp struct {
	Executer          executer.ExecuterInterface
	KeyedGater        *executer.KeyedGater
	HelperScsiGeneric OsDeviceConnectivityHelperScsiGenericInterface
}

func NewOsDeviceConnectivityNvmeOTcp(executer executer.ExecuterInterface, KeyedGater *executer.KeyedGater, Mounter *mount.Mounter, clean_scsi_device bool) OsDeviceConnectivityInterface {
	return &OsDeviceConnectivityNvmeOTcp{
		Executer:          executer,
		KeyedGater:        KeyedGater,
		HelperScsiGeneric: NewOsDeviceConnectivityHelperScsiGeneric(executer, KeyedGater, Mounter, clean_scsi_device),
	}
}

// EnsureLogin performs NVMe-oF over TCP discovery and connect for each target IP endpoint.
// Each target IP is one path. Connects every target IP that is not live yet, so the number of
// paths is set by the IPs in the host's portset. Logs error if 0 paths result,
// warning if not all target IPs are live.
func (r *OsDeviceConnectivityNvmeOTcp) EnsureLogin(ctx context.Context, ipsByArrayInitiator map[string][]string) {
	if len(ipsByArrayInitiator) == 0 {
		logger.Warningf("NVMe-oTCP EnsureLogin: no array target IPs in publish context, skipping")
		return
	}

	targetIPs := r.extractTargetIPs(ipsByArrayInitiator)
	if len(targetIPs) == 0 {
		logger.Warningf("NVMe-oTCP EnsureLogin: no valid target IPs extracted, skipping")
		return
	}

	requiredPaths := len(targetIPs)
	logger.Debugf("NVMe-oTCP EnsureLogin: array target IPs: %v, required live paths: %d", targetIPs, requiredPaths)

	liveTraddrs := r.getLiveTraddrs()
	logger.Debugf("NVMe-oTCP EnsureLogin: live target addresses: %v", liveTraddrs)

	currentPaths := 0
	for _, ip := range targetIPs {
		if liveTraddrs[ip] {
			currentPaths++
		}
	}
	logger.Infof("NVMe-oTCP EnsureLogin: current live paths=%d required=%d", currentPaths, requiredPaths)

	if currentPaths >= requiredPaths {
		logger.Infof("NVMe-oTCP EnsureLogin: already at required path count (%d), skipping connect", requiredPaths)
		return
	}

	for _, targetIP := range targetIPs {
		if liveTraddrs[targetIP] {
			logger.Debugf("NVMe-oTCP EnsureLogin: path already live for target IP %s, skipping", targetIP)
			continue
		}

		subNqn, err := r.discoverSubNqn(ctx, targetIP, defaultNvmeTcpPort)
		if err != nil {
			logger.Debugf("NVMe-oTCP EnsureLogin: discover error for target IP %s: %v", targetIP, err)
			continue
		}
		if subNqn == "" {
			logger.Debugf("NVMe-oTCP EnsureLogin: no subnqn found for target IP %s, skipping", targetIP)
			continue
		}

		logger.Infof("NVMe-oTCP EnsureLogin: connecting NQN=%s targetIP=%s port=%s", subNqn, targetIP, defaultNvmeTcpPort)
		r.nvmeConnect(ctx, targetIP, defaultNvmeTcpPort, subNqn)
	}

	// Re-read to get kernel-confirmed final count (nvmeConnect may have failed silently).
	finalLiveTraddrs := r.getLiveTraddrs()
	finalPathCount := 0
	for _, ip := range targetIPs {
		if finalLiveTraddrs[ip] {
			finalPathCount++
		}
	}
	logger.Infof("NVMe-oTCP EnsureLogin: final live paths=%d required=%d", finalPathCount, requiredPaths)

	if finalPathCount == 0 {
		logger.Errorf("NVMe-oTCP EnsureLogin: 0 live paths after all connect attempts — check network connectivity and array port configuration. NodeStageVolume will fail.")
		return
	}

	if finalPathCount < requiredPaths {
		logger.Warningf("NVMe-oTCP EnsureLogin: below required path count: final=%d required=%d, continuing with reduced redundancy",
			finalPathCount, requiredPaths)
	}
}

func (r *OsDeviceConnectivityNvmeOTcp) extractTargetIPs(ipsByArrayInitiator map[string][]string) []string {
	ipSet := make(map[string]bool)
	var ips []string
	for key, ipList := range ipsByArrayInitiator {
		if len(ipList) > 0 {
			for _, ip := range ipList {
				trimmed := strings.TrimSpace(ip)
				if trimmed != "" && !ipSet[trimmed] {
					ipSet[trimmed] = true
					ips = append(ips, trimmed)
				}
			}
		} else {
			trimmed := strings.TrimSpace(key)
			if trimmed != "" && !ipSet[trimmed] {
				ipSet[trimmed] = true
				ips = append(ips, trimmed)
			}
		}
	}
	return ips
}

func (r OsDeviceConnectivityNvmeOTcp) getLiveTraddrs() map[string]bool {
	out, err := r.Executer.ExecuteWithTimeout(nvmeCmdTimeout, "nvme", []string{"list-subsys"})
	if err != nil {
		logger.Warningf("NVMe-oTCP getLiveTraddrs: nvme list-subsys failed: %v", err)
		return map[string]bool{}
	}
	liveTraddrs := map[string]bool{}
	for _, line := range strings.Split(string(out), "\n") {
		trimmed := strings.TrimSpace(line)
		if !strings.HasPrefix(trimmed, "+-") || !strings.Contains(trimmed, " live") {
			continue
		}
		traddr := extractNvmeField(trimmed, "traddr=")
		if traddr != "" {
			liveTraddrs[traddr] = true
			logger.Debugf("NVMe-oTCP getLiveTraddrs: live target address traddr=%s", traddr)
		}
	}
	return liveTraddrs
}

func (r *OsDeviceConnectivityNvmeOTcp) discoverSubNqn(ctx context.Context, targetIP, port string) (string, error) {
	args := []string{
		"discover",
		"--transport=" + nvmeTransportTCP,
		"--traddr=" + targetIP,
		"--trsvcid=" + port,
	}
	output := ""
	r.KeyedGater.ExecuteNvmeFabric(ctx, func() error {
		out, err := r.Executer.ExecuteWithTimeout(nvmeCmdTimeout, "nvme", args)
		if err != nil {
			logger.Debugf("NVMe-oTCP discoverSubNqn: nvme discover failed targetIP=%s: %v", targetIP, err)
			return nil
		}
		subNqn := parseSubNqnFromDiscoverOutput(string(out))
		if subNqn != "" {
			logger.Debugf("NVMe-oTCP discoverSubNqn: discovered subnqn=%s targetIP=%s", subNqn, targetIP)
			output = subNqn
		}
		return nil
	})
	return output, nil
}

func (r *OsDeviceConnectivityNvmeOTcp) nvmeConnect(ctx context.Context, targetIP, port, subNqn string) bool {
	args := []string{
		"connect",
		"--transport=" + nvmeTransportTCP,
		"--traddr=" + targetIP,
		"--trsvcid=" + port,
		"--nqn=" + subNqn,
	}
	err := r.KeyedGater.ExecuteNvmeFabric(ctx, func() error {
		out, err := r.Executer.ExecuteWithTimeout(nvmeCmdTimeout, "nvme", args)
		if err != nil {
			logger.Errorf("NVMe-oTCP nvmeConnect: failed NQN=%s targetIP=%s: %v output=%s",
				subNqn, targetIP, err, string(out))
			return err
		}
		logger.Infof("NVMe-oTCP nvmeConnect: connected NQN=%s targetIP=%s", subNqn, targetIP)
		return nil
	})
	return err == nil
}

// RescanDevices rescans the namespaces of every live NVMe-oTCP controller connected to one of the
// array target IPs. The storage does not remove unmapped namespaces from the host, so the scan
// both discovers newly mapped namespaces and removes the stale ones (kernel nvme_scan_work).
// Works for native NVMe multipath and for DM-multipath over NVMe, since both use the same controllers.
func (r OsDeviceConnectivityNvmeOTcp) RescanDevices(_ context.Context, _ int, arrayInitiators []string) error {
	arrayTargetIPs := make(map[string]bool, len(arrayInitiators))
	for _, arrayInitiator := range arrayInitiators {
		arrayTargetIPs[strings.TrimSpace(arrayInitiator)] = true
	}
	logger.Debugf("NVMe-oTCP RescanDevices: array target IPs %v", arrayInitiators)

	ctrlPaths, err := r.Executer.FilepathGlob(nvmeCtrlSysfsGlob)
	if err != nil {
		logger.Warningf("NVMe-oTCP RescanDevices: glob %s failed: %v", nvmeCtrlSysfsGlob, err)
		return nil
	}
	logger.Debugf("NVMe-oTCP RescanDevices: found controllers %v", ctrlPaths)

	rescannedCtrls := []string{}
	for _, ctrlPath := range ctrlPaths {
		if !r.isLiveTcpCtrlToArray(ctrlPath, arrayTargetIPs) {
			continue
		}
		ctrlDevice := filepath.Join(DevPath, filepath.Base(ctrlPath))

		logger.Debugf("NVMe-oTCP RescanDevices: rescanning controller %s", ctrlDevice)
		if err := rescanNvmeController(ctrlPath, ctrlDevice); err != nil {
			logger.Warningf("NVMe-oTCP RescanDevices: rescan %s failed: %v", ctrlDevice, err)
			continue
		}
		rescannedCtrls = append(rescannedCtrls, ctrlDevice)
	}
	logger.Infof("NVMe-oTCP RescanDevices: rescanned controllers %v of array target IPs %v", rescannedCtrls, arrayInitiators)
	return nil
}

// isLiveTcpCtrlToArray checks in sysfs that the controller uses TCP transport, is live,
// and its traddr is one of the array target IPs.
// e.g. address: "traddr=9.71.253.97,trsvcid=4420,src_addr=9.71.253.106"
func (r OsDeviceConnectivityNvmeOTcp) isLiveTcpCtrlToArray(ctrlPath string, arrayTargetIPs map[string]bool) bool {
	transport, err := r.Executer.IoutilReadFile(filepath.Join(ctrlPath, "transport"))
	if err != nil || strings.TrimSpace(string(transport)) != nvmeTransportTCP {
		return false
	}
	state, err := r.Executer.IoutilReadFile(filepath.Join(ctrlPath, "state"))
	if err != nil || strings.TrimSpace(string(state)) != nvmeCtrlStateLive {
		logger.Debugf("NVMe-oTCP isLiveTcpCtrlToArray: controller %s is not live, skipping", ctrlPath)
		return false
	}
	address, err := r.Executer.IoutilReadFile(filepath.Join(ctrlPath, "address"))
	if err != nil {
		logger.Debugf("NVMe-oTCP isLiveTcpCtrlToArray: cannot read address of controller %s: %v", ctrlPath, err)
		return false
	}
	traddr := extractNvmeField(strings.TrimSpace(string(address)), "traddr=")
	isArrayCtrl := arrayTargetIPs[traddr]
	logger.Debugf("NVMe-oTCP isLiveTcpCtrlToArray: controller %s traddr=%s is array target: %v", ctrlPath, traddr, isArrayCtrl)
	return isArrayCtrl
}

func (r OsDeviceConnectivityNvmeOTcp) GetMpathDevice(ctx context.Context, volumeId string) (string, error) {
	return r.HelperScsiGeneric.GetMpathDevice(ctx, volumeId)
}

func (r OsDeviceConnectivityNvmeOTcp) RemovePhysicalDevice(ctx context.Context, sysDevices []string) error {
	return r.HelperScsiGeneric.RemovePhysicalDevice(ctx, sysDevices)
}

func (r OsDeviceConnectivityNvmeOTcp) RemoveGhostDevice(ctx context.Context, expectedSerial string, expectedLun int, arrayIdentifiers []string) error {
	return r.HelperScsiGeneric.RemoveGhostDevice(ctx, expectedSerial, expectedLun, arrayIdentifiers)
}

func (r OsDeviceConnectivityNvmeOTcp) ValidateLun(_ context.Context, _ string, _ int, _ []string, _ string) error {
	return nil
}
