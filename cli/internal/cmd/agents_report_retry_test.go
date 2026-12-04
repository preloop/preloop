package cmd

import (
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

func stubReportBackoff(t *testing.T) *[]time.Duration {
	t.Helper()
	var waits []time.Duration
	original := reportUploadSleep
	reportUploadSleep = func(d time.Duration) { waits = append(waits, d) }
	t.Cleanup(func() { reportUploadSleep = original })
	return &waits
}

// A first upload that times out awaiting headers is retried with backoff.
func TestReportUploadRetriesATimeoutWithBackoff(t *testing.T) {
	waits := stubReportBackoff(t)
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if calls.Add(1) == 1 {
			time.Sleep(300 * time.Millisecond)
		}
		_, _ = w.Write([]byte(`{}`))
	}))
	defer server.Close()
	client := api.NewClientWithToken(server.URL, "token")
	client.SetTimeout(100 * time.Millisecond)

	var response discoveryReportResponse
	if err := postInventoryReport(client, discoveryReportRequest{}, &response); err != nil {
		t.Fatalf("expected the retry to succeed, got %v", err)
	}
	if calls.Load() != 2 || len(*waits) != 1 || (*waits)[0] != reportUploadBackoff[0] {
		t.Fatalf("calls=%d waits=%v", calls.Load(), *waits)
	}
}

// Retries are bounded, and the final error says it timed out and what to do.
func TestReportUploadTimeoutIsBoundedAndExplained(t *testing.T) {
	waits := stubReportBackoff(t)
	var calls atomic.Int32
	release := make(chan struct{})
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		select {
		case <-release:
		case <-time.After(time.Second):
		}
	}))
	defer server.Close()
	defer close(release)
	client := api.NewClientWithToken(server.URL, "token")
	client.SetTimeout(50 * time.Millisecond)

	var response discoveryReportResponse
	err := postInventoryReport(client, discoveryReportRequest{}, &response)
	if !errors.Is(err, errReportUploadTimedOut) {
		t.Fatalf("expected a timeout error, got %v", err)
	}
	want := len(reportUploadBackoff) + 1
	if int(calls.Load()) != want || len(*waits) != len(reportUploadBackoff) {
		t.Fatalf("calls=%d waits=%v, want %d attempts", calls.Load(), *waits, want)
	}
	if !strings.Contains(err.Error(), fmt.Sprintf("after %d attempts", want)) || !strings.Contains(err.Error(), "rerun") {
		t.Fatalf("error = %v", err)
	}
}

// A refusal from the server itself is not retried.
func TestReportUploadDoesNotRetryAClientError(t *testing.T) {
	waits := stubReportBackoff(t)
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		w.WriteHeader(http.StatusForbidden)
		_, _ = w.Write([]byte(`{"detail":"forbidden"}`))
	}))
	defer server.Close()
	client := api.NewClientWithToken(server.URL, "token")

	var response discoveryReportResponse
	if err := postInventoryReport(client, discoveryReportRequest{}, &response); err == nil {
		t.Fatal("expected an error")
	}
	if calls.Load() != 1 || len(*waits) != 0 {
		t.Fatalf("calls=%d waits=%v", calls.Load(), *waits)
	}
}

// A name that does not resolve fails the same way again: no retry.
func TestReportUploadDoesNotRetryAnUnresolvableHost(t *testing.T) {
	waits := stubReportBackoff(t)
	client := api.NewClientWithToken("http://preloop-rig-host.invalid", "token")
	var response discoveryReportResponse
	if err := postInventoryReport(client, discoveryReportRequest{}, &response); err == nil {
		t.Fatal("expected an error")
	}
	if len(*waits) != 0 {
		t.Fatalf("retried a DNS failure: waits=%v", *waits)
	}
}

func TestReportUploadRetriesAGatewayTimeout(t *testing.T) {
	stubReportBackoff(t)
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if calls.Add(1) == 1 {
			w.WriteHeader(http.StatusGatewayTimeout)
			return
		}
		_, _ = w.Write([]byte(`{}`))
	}))
	defer server.Close()
	client := api.NewClientWithToken(server.URL, "token")
	var response discoveryReportResponse
	if err := postInventoryReport(client, discoveryReportRequest{}, &response); err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 2 {
		t.Fatalf("calls=%d", calls.Load())
	}
}
