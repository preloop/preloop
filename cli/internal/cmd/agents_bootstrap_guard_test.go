package cmd

import (
	"go/ast"
	"go/parser"
	"go/token"
	"path/filepath"
	"sort"
	"strings"
	"testing"
)

// The bootstrap entry points. Everything they can reach by name is checked.
var orgBootstrapRoots = []string{
	"runAgentsBootstrap", "runOrgBootstrap", "removeOrgBootstrap",
	"runOrgBootstrapRunner", "defaultOrgBootstrapDeps", "sendOrgBootstrapReport",
}

// Functions and packages the bootstrap must never reach: agent configuration
// writers, custody and credential import or restore, keychain access, managed
// agent creation, approval hooks, the sidecar, Agent Control, and the browser.
var orgBootstrapForbidden = []string{
	"writeUnattendedConfig", "saveLocalEnrollmentState", "createLocalEnrollmentBackup",
	"writeAgentConfigDocument", "writeClaudeSettings", "writeClaudeUserSettings",
	"applyManagedEnrollment", "runAgentsEnroll", "runUnattendedEnrollment",
	"importSubscriptionCredential", "runCustodyImport", "restoreOffboardCredentials",
	"readClaudeKeychainBlobForSync", "readCodexKeychainOAuthForSync", "readCodexKeychainBlobForSync",
	"readClaudeOffboardKeychain", "readCodexOffboardKeychain", "writeClaudeOffboardKeychain",
	"claudeKeychainPresenceProbe", "codexKeychainPresenceProbe", "detectAgentAuthState",
	"createManagedAgent", "installPermissionHook", "installApprovalHooks",
	"installAgentControlPlugin", "runAgentsInstallPlugin", "startSidecar",
	"openBrowser", "browser.OpenURL",
	"keyring.Get", "keyring.Set", "keyring.Delete",
}

// Edges the scan does not follow because a runtime check guards them in
// inventory-only mode. Each is also exercised at runtime with failing
// credential-reader fakes in TestOrgRunnerSessionOffboardFrameAndNoJobs.
var orgBootstrapGuardedEdges = map[string]map[string]string{
	// runnerHeartbeatMessage returns inventoryOnlyHeartbeat() first.
	// Only the explicit --remove branch can clean confirmed orphaned settings.
	// TestDoctorOrphanedSettingsAndBootstrapRemoval covers that branch.
	"runAgentsBootstrap":   {"removeRequestedOrgBootstrap": "explicit local removal only"},
	"runnerForegroundLoop": {"runnerHeartbeatMessage": "inventory-only heartbeat"},
	"runRunnerSession": {
		"runnerHeartbeatMessage": "inventory-only heartbeat",
		// Only frame handling after the inventory-only `continue` uses it.
		"runnerInventory": "attended frames only",
		// Job delivery sits after the inventory-only `continue`.
		"beginLeasedJob": "no jobs in inventory-only mode",
	},
}

// protects=the bootstrap's reachable code (by name, across the package)
// never names an agent config writer, custody or credential reader, keychain
// call, managed-agent creation, hook or plugin installer, or the browser;
// fails_when=a change wires any of them into a path the bootstrap can reach;
// no_claim=the edges in orgBootstrapGuardedEdges are cut by hand; the graph is name-based: calls through function values are
// followed only where the variable is named in a reached body, and methods
// are matched by name, so it over-approximates rather than proves; the
// runtime fakes in TestOrgBootstrapQuietEnrollsWithoutTouchingAgentConfig
// cover the dynamic side.
func TestOrgBootstrapNeverReachesConfigOrCredentialCode(t *testing.T) {
	fset := token.NewFileSet()
	bodies := map[string][]*ast.BlockStmt{}
	vars := map[string][]ast.Expr{}
	// Methods are keyed by name alone; a call x.m() is followed only when one
	// method in the package has that name, so common names (apply, report,
	// plan) do not pull in unrelated code.
	methods := map[string][]*ast.BlockStmt{}
	files, err := filepath.Glob("*.go")
	if err != nil {
		t.Fatal(err)
	}
	for _, path := range files {
		if strings.HasSuffix(path, "_test.go") {
			continue
		}
		file, err := parser.ParseFile(fset, path, nil, 0)
		if err != nil {
			t.Fatal(err)
		}
		for _, decl := range file.Decls {
			switch d := decl.(type) {
			case *ast.FuncDecl:
				if d.Body == nil {
					continue
				}
				if d.Recv != nil {
					methods[d.Name.Name] = append(methods[d.Name.Name], d.Body)
				} else {
					bodies[d.Name.Name] = append(bodies[d.Name.Name], d.Body)
				}
			case *ast.GenDecl:
				for _, spec := range d.Specs {
					if value, ok := spec.(*ast.ValueSpec); ok {
						for i, name := range value.Names {
							if i < len(value.Values) {
								vars[name.Name] = append(vars[name.Name], value.Values[i])
							}
						}
					}
				}
			}
		}
	}
	forbidden := map[string]bool{}
	for _, name := range orgBootstrapForbidden {
		forbidden[name] = true
	}
	// Breadth-first over names referenced in reached bodies.
	reached := map[string]string{}
	queue := []string{}
	for _, root := range orgBootstrapRoots {
		if bodies[root] == nil && vars[root] == nil {
			t.Fatalf("root %s not found", root)
		}
		reached[root] = ""
		queue = append(queue, root)
	}
	var hits []string
	follow := func(from, key string) {
		if _, guarded := orgBootstrapGuardedEdges[from][key]; guarded {
			return
		}
		if _, seen := reached[key]; seen {
			return
		}
		reached[key] = from
		queue = append(queue, key)
	}
	var visit func(from string, node ast.Node)
	visit = func(from string, node ast.Node) {
		ast.Inspect(node, func(n ast.Node) bool {
			switch x := n.(type) {
			case *ast.SelectorExpr:
				if pkg, ok := x.X.(*ast.Ident); ok && forbidden[pkg.Name+"."+x.Sel.Name] {
					hits = append(hits, chain(reached, from)+" -> "+pkg.Name+"."+x.Sel.Name)
				}
				if forbidden[x.Sel.Name] {
					hits = append(hits, chain(reached, from)+" -> "+x.Sel.Name)
				}
				if len(methods[x.Sel.Name]) == 1 {
					follow(from, "method:"+x.Sel.Name)
				}
				visit(from, x.X)
				return false
			case *ast.Ident:
				if forbidden[x.Name] {
					hits = append(hits, chain(reached, from)+" -> "+x.Name)
				}
				if bodies[x.Name] != nil || vars[x.Name] != nil {
					follow(from, x.Name)
				}
			}
			return true
		})
	}
	for len(queue) > 0 {
		name := queue[0]
		queue = queue[1:]
		for _, body := range bodies[name] {
			visit(name, body)
		}
		if method, ok := strings.CutPrefix(name, "method:"); ok {
			for _, body := range methods[method] {
				visit(name, body)
			}
		}
		for _, value := range vars[name] {
			visit(name, value)
		}
	}
	if len(reached) < 20 {
		t.Fatalf("graph reached only %d names; the scan is broken", len(reached))
	}
	sort.Strings(hits)
	for _, hit := range hits {
		t.Errorf("bootstrap reaches forbidden code: %s", hit)
	}
	if _, ok := reached["collectDiscoveryInventoryReport"]; !ok {
		t.Error("the scan does not reach the collector; roots are wrong")
	}

}

func chain(parents map[string]string, name string) string {
	parts := []string{name}
	for i := 0; i < 50; i++ {
		parent, ok := parents[name]
		if !ok || parent == "" {
			break
		}
		parts = append([]string{parent}, parts...)
		name = parent
	}
	return strings.Join(parts, " -> ")
}
