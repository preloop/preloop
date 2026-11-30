package cmd

import (
	"context"
	"fmt"
	"net"
	"net/url"
	"strings"
	"time"
)

func (r *onboardRun) chooseMCPImports() error {
	offered := false
	for _, agent := range r.selected() {
		agent = prepareAgentForRemoteServerSync(agent, r.baseURL)
		for _, name := range sortedServerNames(agent.MCPServers) {
			server := agent.MCPServers[name]
			if isPreloopOwnedMCPServer(name, server) || remoteMCPImportURL(server) == "" {
				continue
			}
			if issue := remoteMCPImportIssue(r.baseURL, server, false); issue != "" {
				fmt.Fprintf(r.output, "  %s: %s (skipped, %s)\n", resolveAgentDisplayName(agent), name, issue) //nolint:errcheck
				continue
			}
			if !offered {
				fmt.Fprintln(r.output, "MCP servers you can add to your Preloop account:") //nolint:errcheck
				offered = true
			}
			fmt.Fprintf(r.output, "  %s: %s\n", resolveAgentDisplayName(agent), name) //nolint:errcheck
		}
	}
	if !offered {
		return nil
	}
	confirmed, err := (&plainReviewer{run: r}).askYesNo("Import these MCP servers into Preloop?", false)
	r.sel.ImportMCPServers = confirmed
	return err
}

func mcpServersForImport(agent AgentConfig, baseURL string, importServers bool) map[string]MCPDef {
	if !importServers {
		return nil
	}
	servers := make(map[string]MCPDef)
	for name, server := range agent.MCPServers {
		if !isPreloopOwnedMCPServer(name, server) && remoteMCPImportURL(server) != "" &&
			remoteMCPImportIssue(baseURL, server, false) == "" {
			servers[name] = server
		}
	}
	return servers
}

func remoteMCPImportURL(server MCPDef) string {
	if target := strings.TrimSpace(server.URL); target != "" {
		return target
	}
	return extractURLFromCommandBackedServer(server)
}

var carrierGradeNAT = &net.IPNet{IP: net.IPv4(100, 64, 0, 0), Mask: net.CIDRMask(10, 32)}

func publicMCPAddress(ip net.IP) bool {
	return ip.IsGlobalUnicast() && !ip.IsPrivate() && !carrierGradeNAT.Contains(ip)
}

func localMCPHostname(host string) bool {
	host = strings.TrimSuffix(strings.ToLower(host), ".")
	if ip := net.ParseIP(host); ip != nil {
		return !publicMCPAddress(ip)
	}
	return !strings.Contains(host, ".") || strings.HasSuffix(host, ".localhost") ||
		strings.HasSuffix(host, ".local") || strings.HasSuffix(host, ".internal")
}

// Private addresses are useful when both servers are on a private network,
// but cannot be imported into a publicly addressed Preloop instance.
func remoteMCPImportIssue(baseURL string, server MCPDef, checkDNS bool) string {
	target := remoteMCPImportURL(server)
	if target == "" {
		return ""
	}
	parsed, err := url.Parse(target)
	if err != nil || parsed.Hostname() == "" || (parsed.Scheme != "https" && parsed.Scheme != "http") {
		return "an HTTP or HTTPS URL is required"
	}
	instance, err := url.Parse(baseURL)
	if err == nil && instance.Hostname() != "" && localMCPHostname(instance.Hostname()) {
		return ""
	}
	if localMCPHostname(parsed.Hostname()) {
		return "a hosted instance cannot import a private address"
	}
	if checkDNS && net.ParseIP(parsed.Hostname()) == nil {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		addresses, err := net.DefaultResolver.LookupIPAddr(ctx, parsed.Hostname())
		if err != nil || len(addresses) == 0 {
			return "the server address could not be resolved"
		}
		for _, address := range addresses {
			if !publicMCPAddress(address.IP) {
				return "a hosted instance cannot import a private address"
			}
		}
	}
	return ""
}
