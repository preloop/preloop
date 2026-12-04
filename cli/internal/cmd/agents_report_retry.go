package cmd

import (
	"errors"
	"fmt"
	"net"
	"net/http"
	"time"

	"github.com/preloop/preloop/cli/internal/api"
)

// reportUploadBackoff is the wait before each retry of a discovery report
// upload that failed for a transient reason. Its length bounds the retries.
var reportUploadBackoff = []time.Duration{2 * time.Second, 5 * time.Second}

// reportUploadSleep waits between upload attempts; tests replace it.
var reportUploadSleep = time.Sleep

// errReportUploadTimedOut marks a report upload that got no answer in time
// on every attempt.
var errReportUploadTimedOut = errors.New("the server did not answer in time")

// postReportWithRetry posts a discovery report and retries a bounded number
// of times, with backoff, when the request timed out, could not connect, or
// a gateway in front of the server failed (502, 504). A report is a
// snapshot of this machine, so sending it again is safe. Any other error is
// returned at once.
func postReportWithRetry(client inventoryReportClient, report discoveryReportRequest, response *discoveryReportResponse) error {
	var err error
	for attempt := 0; ; attempt++ {
		err = client.Post(discoveryReportPath, report, response)
		if err == nil || !transientReportError(err) || attempt >= len(reportUploadBackoff) {
			break
		}
		reportUploadSleep(reportUploadBackoff[attempt])
	}
	if err != nil && reportErrorIsTimeout(err) {
		return fmt.Errorf(
			"%w after %d attempts; the report was not saved. Check the connection to the server and rerun the command: %v",
			errReportUploadTimedOut, len(reportUploadBackoff)+1, err,
		)
	}
	return err
}

// transientReportError reports whether a failed upload may succeed if sent
// again unchanged.
func transientReportError(err error) bool {
	var apiErr *api.APIError
	if errors.As(err, &apiErr) {
		return apiErr.StatusCode == http.StatusBadGateway || apiErr.StatusCode == http.StatusGatewayTimeout
	}
	if reportErrorIsTimeout(err) {
		return true
	}
	// A refused or reset connection. A name that does not resolve, and TLS
	// and URL errors, fail the same way again and are not retried.
	var dnsErr *net.DNSError
	if errors.As(err, &dnsErr) {
		return false
	}
	var opErr *net.OpError
	return errors.As(err, &opErr)
}

// reportErrorIsTimeout reports whether err is a client-side timeout.
func reportErrorIsTimeout(err error) bool {
	var netErr net.Error
	return errors.As(err, &netErr) && netErr.Timeout()
}
