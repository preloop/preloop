package cmd

// Device identification for discovery reports. The report names the machine
// it came from so administrators can tell devices apart. Every probe is
// read-only, never elevates, is bounded by a short timeout and fails silently:
// a field that cannot be read is omitted.

import (
	"context"
	"os"
	"os/exec"
	"os/user"
	"runtime"
	"strings"
	"time"
	"unicode/utf8"
)

const deviceProbeTimeout = 2 * time.Second

// discoveryReportDevice is the optional "device" object of a discovery report.
type discoveryReportDevice struct {
	Hostname      string `json:"hostname,omitempty"`
	OSUser        string `json:"os_user,omitempty"`
	OSVersion     string `json:"os_version,omitempty"`
	HardwareModel string `json:"hardware_model,omitempty"`
	SerialNumber  string `json:"serial_number,omitempty"`
}

// deviceProbeDependencies is the seam tests replace so no real command runs.
type deviceProbeDependencies struct {
	GOOS     string
	Hostname func() (string, error)
	Username func() (string, error)
	ReadFile func(string) ([]byte, error)
	// Run executes a command with a bounded timeout and returns its stdout.
	Run func(name string, args ...string) (string, error)
}

var deviceProbes = deviceProbeDependencies{
	GOOS:     runtime.GOOS,
	Hostname: os.Hostname,
	Username: func() (string, error) {
		u, err := user.Current()
		if err != nil {
			return "", err
		}
		return u.Username, nil
	},
	ReadFile: os.ReadFile,
	Run:      runDeviceProbeCommand,
}

func runDeviceProbeCommand(name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), deviceProbeTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Stdin = nil
	out, err := cmd.Output()
	return string(out), err
}

// collectDiscoveryDevice runs the device probes. It returns nil when nothing
// could be read, so the report omits the object entirely.
func collectDiscoveryDevice() *discoveryReportDevice {
	return collectDeviceWith(deviceProbes)
}

func collectDeviceWith(deps deviceProbeDependencies) *discoveryReportDevice {
	device := discoveryReportDevice{}
	if deps.Hostname != nil {
		if name, err := deps.Hostname(); err == nil {
			device.Hostname = name
		}
	}
	if deps.Username != nil {
		if name, err := deps.Username(); err == nil {
			device.OSUser = name
		}
	}
	switch deps.GOOS {
	case "darwin":
		device.OSVersion = runProbe(deps, "sw_vers", "-productVersion")
		device.HardwareModel = runProbe(deps, "sysctl", "-n", "hw.model")
		device.SerialNumber = parseIORegValue(runProbe(deps, "ioreg", "-rd1", "-c", "IOPlatformExpertDevice"), "IOPlatformSerialNumber")
	case "linux":
		device.OSVersion = osReleaseVersion(readProbe(deps, "/etc/os-release"))
		model := cleanDeviceHardware(readProbe(deps, "/sys/class/dmi/id/product_name"))
		vendor := cleanDeviceHardware(readProbe(deps, "/sys/class/dmi/id/sys_vendor"))
		if model != "" && vendor != "" && !strings.HasPrefix(strings.ToLower(model), strings.ToLower(vendor)) {
			model = vendor + " " + model
		}
		device.HardwareModel = model
		// Usually root-only; a permission error simply omits it.
		device.SerialNumber = readProbe(deps, "/sys/class/dmi/id/product_serial")
	case "windows":
		const key = `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion`
		out := runProbe(deps, "reg", "query", key)
		product := parseRegValue(out, "ProductName")
		display := parseRegValue(out, "DisplayVersion")
		build := parseRegValue(out, "CurrentBuild")
		parts := []string{}
		for _, p := range []string{product, display} {
			if p != "" {
				parts = append(parts, p)
			}
		}
		if build != "" {
			parts = append(parts, "(build "+build+")")
		}
		device.OSVersion = strings.Join(parts, " ")
		bios := runProbe(deps, "reg", "query", `HKLM\HARDWARE\DESCRIPTION\System\BIOS`)
		model := cleanDeviceHardware(parseRegValue(bios, "SystemProductName"))
		vendor := cleanDeviceHardware(parseRegValue(bios, "SystemManufacturer"))
		if model != "" && vendor != "" && !strings.HasPrefix(strings.ToLower(model), strings.ToLower(vendor)) {
			model = vendor + " " + model
		}
		device.HardwareModel = model
	}
	device = normalizeDevice(device)
	if device == (discoveryReportDevice{}) {
		return nil
	}
	return &device
}

func runProbe(deps deviceProbeDependencies, name string, args ...string) string {
	if deps.Run == nil {
		return ""
	}
	out, err := deps.Run(name, args...)
	if err != nil {
		return ""
	}
	return out
}

func readProbe(deps deviceProbeDependencies, path string) string {
	if deps.ReadFile == nil {
		return ""
	}
	data, err := deps.ReadFile(path)
	if err != nil || len(data) > 64*1024 {
		return ""
	}
	return string(data)
}

func normalizeDevice(d discoveryReportDevice) discoveryReportDevice {
	return discoveryReportDevice{
		Hostname:      truncateRunes(strings.TrimSpace(d.Hostname), 255),
		OSUser:        truncateRunes(strings.TrimSpace(d.OSUser), 128),
		OSVersion:     truncateRunes(strings.TrimSpace(d.OSVersion), 64),
		HardwareModel: truncateRunes(cleanDeviceHardware(d.HardwareModel), 128),
		SerialNumber:  truncateRunes(cleanDeviceHardware(d.SerialNumber), 128),
	}
}

var deviceJunkValues = map[string]bool{
	"to be filled by o.e.m.": true, "default string": true, "system serial number": true,
	"system product name": true, "system manufacturer": true, "0": true, "none": true,
	"not specified": true, "not applicable": true, "n/a": true, "unknown": true,
	"o.e.m.": true, "oem": true, "123456789": true,
}

// cleanDeviceHardware trims a model or serial and drops firmware placeholders.
func cleanDeviceHardware(value string) string {
	value = strings.TrimSpace(strings.Trim(strings.TrimSpace(value), "\x00"))
	if deviceJunkValues[strings.ToLower(value)] {
		return ""
	}
	return value
}

func truncateRunes(value string, limit int) string {
	if !utf8.ValidString(value) {
		value = strings.ToValidUTF8(value, "")
	}
	if utf8.RuneCountInString(value) <= limit {
		return value
	}
	return strings.TrimSpace(string([]rune(value)[:limit]))
}

// parseIORegValue reads a quoted `"Key" = "value"` line from ioreg output.
func parseIORegValue(out, key string) string {
	for _, line := range strings.Split(out, "\n") {
		if !strings.Contains(line, `"`+key+`"`) {
			continue
		}
		if _, value, ok := strings.Cut(line, "="); ok {
			return strings.Trim(strings.TrimSpace(value), `"`)
		}
	}
	return ""
}

// osReleaseVersion prefers PRETTY_NAME, else NAME and VERSION_ID.
func osReleaseVersion(content string) string {
	values := parseOSRelease(content)
	if pretty := values["PRETTY_NAME"]; pretty != "" {
		return pretty
	}
	return strings.TrimSpace(values["NAME"] + " " + values["VERSION_ID"])
}

// parseRegValue reads one value from `reg query` output lines of the form
// "    Name    REG_SZ    value".
func parseRegValue(out, name string) string {
	for _, line := range strings.Split(out, "\n") {
		fields := strings.Fields(line)
		if len(fields) >= 3 && strings.EqualFold(fields[0], name) && strings.HasPrefix(fields[1], "REG_") {
			idx := strings.Index(line, fields[1]) + len(fields[1])
			return strings.TrimSpace(line[idx:])
		}
	}
	return ""
}
