package cmd

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
)

func fakeDeviceProbes(t *testing.T, deps deviceProbeDependencies) {
	t.Helper()
	old := deviceProbes
	deviceProbes = deps
	t.Cleanup(func() { deviceProbes = old })
}

func darwinDeviceProbes() deviceProbeDependencies {
	return deviceProbeDependencies{
		GOOS:     "darwin",
		Hostname: func() (string, error) { return " jane-laptop.example.com\n", nil },
		Username: func() (string, error) { return "jdoe", nil },
		Run: func(name string, args ...string) (string, error) {
			switch name {
			case "sw_vers":
				return "15.1\n", nil
			case "sysctl":
				return "Mac15,3\n", nil
			case "ioreg":
				return "+-o Root\n    \"IOPlatformUUID\" = \"0000\"\n    \"IOPlatformSerialNumber\" = \"SYNTHETIC123\"\n", nil
			}
			return "", errors.New("unexpected command " + name)
		},
	}
}

func TestDiscoveryDeviceSerialisedWithWireKeys(t *testing.T) {
	fakeDeviceProbes(t, darwinDeviceProbes())
	report := buildDiscoveryReport(testDiscoverySalt, testMachineID, t.TempDir(), nil)
	raw, err := json.Marshal(report)
	if err != nil {
		t.Fatal(err)
	}
	var decoded map[string]any
	if err := json.Unmarshal(raw, &decoded); err != nil {
		t.Fatal(err)
	}
	want := map[string]any{
		"hostname": "jane-laptop.example.com", "os_user": "jdoe", "os_version": "15.1",
		"hardware_model": "Mac15,3", "serial_number": "SYNTHETIC123",
	}
	got, _ := decoded["device"].(map[string]any)
	if len(got) != len(want) {
		t.Fatalf("device = %#v", decoded["device"])
	}
	for k, v := range want {
		if got[k] != v {
			t.Fatalf("device[%s] = %v, want %v", k, got[k], v)
		}
	}
}

func TestDiscoveryDeviceLinuxAndWindowsProbes(t *testing.T) {
	files := map[string]string{
		"/etc/os-release":                  "NAME=\"Ubuntu\"\nVERSION_ID=\"24.04\"\nPRETTY_NAME=\"Ubuntu 24.04 LTS\"\n",
		"/sys/class/dmi/id/product_name":   "ThinkPad X1\n",
		"/sys/class/dmi/id/sys_vendor":     "LENOVO\n",
		"/sys/class/dmi/id/product_serial": "To Be Filled By O.E.M.\n",
	}
	linux := collectDeviceWith(deviceProbeDependencies{GOOS: "linux", ReadFile: func(p string) ([]byte, error) {
		if v, ok := files[p]; ok {
			return []byte(v), nil
		}
		return nil, errors.New("denied")
	}})
	if linux == nil || linux.OSVersion != "Ubuntu 24.04 LTS" || linux.HardwareModel != "LENOVO ThinkPad X1" || linux.SerialNumber != "" {
		t.Fatalf("linux device = %#v", linux)
	}
	windows := collectDeviceWith(deviceProbeDependencies{GOOS: "windows", Run: func(name string, args ...string) (string, error) {
		if strings.HasSuffix(args[1], "CurrentVersion") {
			return "\r\n    ProductName    REG_SZ    Windows 10 Pro\r\n    DisplayVersion    REG_SZ    23H2\r\n    CurrentBuild    REG_SZ    22631\r\n", nil
		}
		return "    SystemManufacturer    REG_SZ    System manufacturer\r\n    SystemProductName    REG_SZ    Example Box\r\n", nil
	}})
	if windows == nil || windows.OSVersion != "Windows 10 Pro 23H2 (build 22631)" || windows.HardwareModel != "Example Box" {
		t.Fatalf("windows device = %#v", windows)
	}
}

func TestDiscoveryDeviceCleansJunkAndTruncates(t *testing.T) {
	long := strings.Repeat("é", 300)
	deps := darwinDeviceProbes()
	deps.Hostname = func() (string, error) { return long, nil }
	deps.Username = func() (string, error) { return `EXAMPLE\jdoe`, nil }
	deps.Run = func(name string, args ...string) (string, error) {
		switch name {
		case "sw_vers":
			return strings.Repeat("1", 100), nil
		case "sysctl":
			return "  Default String  ", nil
		case "ioreg":
			return "\"IOPlatformSerialNumber\" = \"None\"\n", nil
		}
		return "", errors.New("unexpected")
	}
	d := collectDeviceWith(deps)
	if d == nil {
		t.Fatal("expected device")
	}
	if d.Hostname != strings.Repeat("é", 255) || d.OSUser != `EXAMPLE\jdoe` || len(d.OSVersion) != 64 {
		t.Fatalf("truncation: %#v", d)
	}
	if d.HardwareModel != "" || d.SerialNumber != "" {
		t.Fatalf("junk values kept: %#v", d)
	}
	for _, junk := range []string{"To Be Filled By O.E.M.", "default string", "System Serial Number", "0", "NONE"} {
		if cleanDeviceHardware(junk) != "" {
			t.Fatalf("%q not dropped", junk)
		}
	}
}

func TestDiscoveryDeviceOmittedWhenProbesFail(t *testing.T) {
	fail := errors.New("fail")
	fakeDeviceProbes(t, deviceProbeDependencies{
		GOOS:     "darwin",
		Hostname: func() (string, error) { return "", fail },
		Username: func() (string, error) { return "", fail },
		ReadFile: func(string) ([]byte, error) { return nil, fail },
		Run:      func(string, ...string) (string, error) { return "", fail },
	})
	for _, report := range []discoveryReportRequest{
		buildDiscoveryReport(testDiscoverySalt, testMachineID, t.TempDir(), nil),
		buildAllUsersReport(testDiscoverySalt, testMachineID, "obs", inventoryEnvelope{}, inventoryProbes.Now()),
	} {
		raw, _ := json.Marshal(report)
		if strings.Contains(string(raw), `"device"`) {
			t.Fatalf("device key present: %s", raw)
		}
	}
}

func TestDiscoveryReportSendsAndDisclosesDevice(t *testing.T) {
	setupDiscoveryHome(t)
	fakeDeviceProbes(t, darwinDeviceProbes())
	var posted map[string]any
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodGet {
			_ = json.NewEncoder(w).Encode(map[string]string{"salt": testDiscoverySalt})
			return
		}
		body, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(body, &posted)
		_, _ = w.Write([]byte(`{"received":1,"created":1}`))
	}))
	t.Cleanup(server.Close)
	useDiscoveryServer(t, server.URL)
	client, err := api.NewClient(FlagToken, FlagURL)
	if err != nil {
		t.Fatal(err)
	}
	var output bytes.Buffer
	if err := sendDiscoveryReport(client, &output, ""); err != nil {
		t.Fatal(err)
	}
	device, _ := posted["device"].(map[string]any)
	if device["serial_number"] != "SYNTHETIC123" || device["hostname"] != "jane-laptop.example.com" {
		t.Fatalf("posted device = %#v", posted["device"])
	}
	if !strings.Contains(output.String(), "Sent device name, OS user, OS version, hardware model and serial number, inventory metadata, extension identifiers, descriptions and hashes;") {
		t.Fatalf("disclosure: %s", output.String())
	}
	if !strings.Contains(extensionReportFullText(), "serial number") {
		t.Fatal("full disclosure does not mention device fields")
	}
}

func TestDiscoveryReportRetriesWithoutDeviceOnOlderServer(t *testing.T) {
	var bodies []map[string]any
	client := fakePostClient(func(body any) error {
		raw, _ := json.Marshal(body)
		var m map[string]any
		_ = json.Unmarshal(raw, &m)
		bodies = append(bodies, m)
		if _, ok := m["device"]; ok {
			return &api.APIError{StatusCode: 422, Body: `{"detail":[{"loc":["body","device"],"type":"extra_forbidden"}]}`}
		}
		return nil
	})
	var resp discoveryReportResponse
	report := discoveryReportRequest{Device: &discoveryReportDevice{Hostname: "host"}, Evidence: &inventoryReportEvidence{SchemaVersion: 6}}
	if err := postInventoryReport(client, report, &resp); err != nil {
		t.Fatal(err)
	}
	if len(bodies) != 2 || !resp.DeviceOmitted {
		t.Fatalf("bodies=%d omitted=%v", len(bodies), resp.DeviceOmitted)
	}
}

type fakePostClient func(any) error

func (f fakePostClient) Post(_ string, body, _ any) error { return f(body) }
