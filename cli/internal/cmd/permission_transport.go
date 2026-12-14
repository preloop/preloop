package cmd

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"net"
	"net/http/httptrace"
	"os"
	"sync"
	"time"
)

// Only a submitted check that exhausted its own budget can expire an approval.
var errPermissionWaitExpired = errors.New("permission check wait expired")

// Trace callbacks can race with cancellation and outlive Client.Do. Never
// retain request bodies, headers, addresses or certificate details here.
type permissionAttempt struct {
	mu                                    sync.Mutex
	dnsStart, tcpStart, tlsStart, sent    time.Time
	dns, tcp, handshake, response         time.Duration
	connected, handshakeTimeout, finished bool
	stopNotice                            func()
}

func (a *permissionAttempt) trace(startNotice func() func()) *httptrace.ClientTrace {
	return &httptrace.ClientTrace{
		DNSStart: func(httptrace.DNSStartInfo) { a.mu.Lock(); defer a.mu.Unlock(); a.dnsStart = time.Now() },
		DNSDone:  func(httptrace.DNSDoneInfo) { a.mu.Lock(); defer a.mu.Unlock(); a.dns = time.Since(a.dnsStart) },
		ConnectStart: func(string, string) {
			a.mu.Lock()
			defer a.mu.Unlock()
			if a.tcpStart.IsZero() {
				a.tcpStart = time.Now()
			}
		},
		ConnectDone: func(_, _ string, err error) {
			a.mu.Lock()
			defer a.mu.Unlock()
			if err == nil || a.tcp == 0 {
				a.tcp = time.Since(a.tcpStart)
			}
		},
		TLSHandshakeStart: func() { a.mu.Lock(); defer a.mu.Unlock(); a.tlsStart = time.Now() },
		TLSHandshakeDone: func(_ tls.ConnectionState, err error) {
			a.mu.Lock()
			defer a.mu.Unlock()
			a.handshake = time.Since(a.tlsStart)
			var network net.Error
			a.handshakeTimeout = errors.As(err, &network) && network.Timeout()
		},
		GotConn: func(httptrace.GotConnInfo) { a.mu.Lock(); defer a.mu.Unlock(); a.connected = true },
		WroteRequest: func(info httptrace.WroteRequestInfo) {
			a.mu.Lock()
			defer a.mu.Unlock()
			if !a.finished && info.Err == nil && a.sent.IsZero() {
				a.sent = time.Now()
				a.stopNotice = startNotice()
			}
		},
		GotFirstResponseByte: func() {
			a.mu.Lock()
			defer a.mu.Unlock()
			if !a.sent.IsZero() {
				a.response = time.Since(a.sent)
			}
		},
	}
}

// finish returns true only for a TLS timeout before the transport acquired
// any connection for the POST. A timed-out read or write is never replayed.
func (a *permissionAttempt) finish(ctx context.Context, attempt int, err error) (bool, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.finished = true
	if a.stopNotice != nil {
		a.stopNotice()
	}
	if os.Getenv("PRELOOP_HOOK_TIMINGS") == "1" {
		elapsed := func(start time.Time, d time.Duration) string {
			if start.IsZero() {
				return "-"
			}
			if d == 0 {
				d = time.Since(start)
			}
			return d.Round(time.Microsecond).String()
		}
		_, _ = fmt.Fprintf(permissionHookStderr, "Preloop permission check attempt=%d dns=%s tcp=%s tls=%s response=%s\n", attempt, elapsed(a.dnsStart, a.dns), elapsed(a.tcpStart, a.tcp), elapsed(a.tlsStart, a.handshake), elapsed(a.sent, a.response))
	}
	if err == nil {
		return false, nil
	}
	if !a.sent.IsZero() && errors.Is(ctx.Err(), context.DeadlineExceeded) && errors.Is(err, context.DeadlineExceeded) {
		return false, errPermissionWaitExpired
	}
	var network net.Error
	if errors.As(err, &network) && network.Timeout() {
		// Keep timeouts closed even with the legacy availability opt-out.
		return a.handshakeTimeout && !a.connected && a.sent.IsZero() && ctx.Err() == nil, err
	}
	return false, permissionTransportError(err)
}
