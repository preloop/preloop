package cmd

import (
	"bytes"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/preloop/preloop/cli/internal/api"
	"github.com/spf13/cobra"
)

func TestFailedProbeRestoresThisEnrollmentAttempt(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	f.rig.probeStatus = http.StatusForbidden
	f.rig.probeBody = `{"detail":"test route refused"}`
	setStdinTerminal(t, true)
	before, err := os.ReadFile(f.home.settings)
	if err != nil {
		t.Fatal(err)
	}
	_, err = runOnboardFixture(t, f, managedEnrollmentOptions{NoAgentControl: true}, "\n\ny\n")
	if err == nil || f.rig.probeCalls != 1 {
		t.Fatalf("expected one refused probe, got %d", f.rig.probeCalls)
	}
	after, err := os.ReadFile(f.home.settings)
	if err != nil || !bytes.Equal(before, after) {
		t.Error("failed probe left settings changed")
	}
	if _, err := os.Stat(filepath.Join(f.home.home, ".claude.json")); !os.IsNotExist(err) {
		t.Error("failed probe left user MCP or key approval")
	}
	if _, err := readLocalEnrollmentState(f.home.agent); !errors.Is(err, os.ErrNotExist) {
		t.Error("failed probe left local enrollment")
	}
}

func TestRepeatedEnrollmentOfflineRestore(t *testing.T) {
	for _, tc := range []struct {
		name    string
		fixture func(*testing.T) onboardFixture
	}{
		{"Claude Code", newClaudeSubscriptionFixture}, {"Codex CLI", newCodexAPIKeyFixture},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := tc.fixture(t)
			agent := f.home.agent
			mainBefore, err := os.ReadFile(agent.ConfigPath)
			if err != nil {
				t.Fatal(err)
			}
			opts := managedEnrollmentOptions{Level: "tools", NoModelRouting: true, NoAgentControl: true, AutoApprove: true, SkipLiveValidate: true}
			for cycle := 0; cycle < 2; cycle++ {
				for run := 0; run < 2; run++ {
					if _, err := runOnboardFixture(t, f, opts, ""); err != nil {
						t.Fatal(err)
					}
				}
				local, err := readLocalEnrollmentState(agent)
				if err != nil || len(local.ConfigWriteFiles) != 2 {
					t.Fatal("missing ownership record for repeated setup")
				}
				priorRequests := len(f.rig.requests)
				if err := inspectLocalAgent(agent, "", false, true, true, io.Discard, nil); err != nil {
					t.Fatal(err)
				}
				if len(f.rig.requests) != priorRequests {
					t.Fatal("local restore contacted server")
				}
				got, err := os.ReadFile(agent.ConfigPath)
				if err != nil || !bytes.Equal(mainBefore, got) {
					t.Fatal("settings changed across enrollment cycle")
				}
				if isClaudeCodeAgent(agent) {
					if _, err := os.Stat(claudeUserConfigPath(agent)); !errors.Is(err, os.ErrNotExist) {
						t.Fatal("synthesized MCP registration remains")
					}
				}
			}
		})
	}
}

func TestRestorePreservesEditsMadeBetweenEnrollments(t *testing.T) {
	for _, tc := range []struct{ name, ext, original, installed, edited, refreshed string }{
		{"Claude Code", ".json", `{"theme":"dark","env":{"CLAUDE_CODE_USE_BEDROCK":"1"}}`,
			`{"theme":"dark","env":{"CLAUDE_CODE_USE_BEDROCK":"0","ANTHROPIC_API_KEY":"agt_first"}}`,
			`{"theme":"light","env":{"ANTHROPIC_API_KEY":"agt_first"}}`,
			`{"theme":"light","env":{"CLAUDE_CODE_USE_BEDROCK":"0","ANTHROPIC_API_KEY":"agt_second"}}`},
		{"Codex CLI", ".toml", "model_provider='work'\nmodel='user'\n", "model_provider='preloop'\nmodel='managed'\n",
			"model_provider='custom'\nmodel='managed'\n", "model_provider='preloop'\nmodel='managed-2'\n"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "settings"+tc.ext)
			state := &localEnrollmentState{BackupPath: filepath.Join(filepath.Dir(path), "backup")}
			for _, pair := range [][2]string{{tc.original, tc.installed}, {tc.edited, tc.refreshed}} {
				mustWriteRecoveryFile(t, path, pair[0])
				snapshot, err := captureConfig([]string{path})
				if err != nil {
					t.Fatal(err)
				}
				mustWriteRecoveryFile(t, path, pair[1])
				writes, err := snapshot.writes()
				if err != nil {
					t.Fatal(err)
				}
				if err := storeConfigWrites(state, writes); err != nil {
					t.Fatal(err)
				}
			}
			if err := restoreRecordedWrites(state); err != nil {
				t.Fatal(err)
			}
			img, err := readConfigImage(path)
			if err != nil {
				t.Fatal(err)
			}
			doc, err := recoveryDocument(path, img.Data)
			if err != nil {
				t.Fatal(err)
			}
			if tc.name == "Claude Code" {
				if lookupString(doc, "theme") != "light" || lookupNested(doc, "env", "CLAUDE_CODE_USE_BEDROCK") != nil || lookupNested(doc, "env", "ANTHROPIC_API_KEY") != nil {
					t.Fatal("lost user edits or restored an obsolete environment value")
				}
			} else if lookupString(doc, "model_provider") != "custom" || lookupString(doc, "model") != "user" {
				t.Fatal("lost current provider selection or retained managed model")
			}
		})
	}
}

func TestDoctorOrphanedSettingsAndBootstrapRemoval(t *testing.T) {
	f := newOrgTestFixture(t)
	settings := filepath.Join(f.home, ".claude", "settings.json")
	original := `{"theme":"dark","env":{"ANTHROPIC_BASE_URL":"https://preloop.ai/anthropic","ANTHROPIC_API_KEY":"agt_fixture","CLAUDE_CODE_USE_BEDROCK":"1","OTEL_LOGS_EXPORTER":"console"},"hooks":{"Stop":[{"hooks":[{"command":"preloop agents permission-hook stop"},{"command":"user-hook"}]}]}}`
	mustWriteRecoveryFile(t, settings, original)
	agent := AgentConfig{Name: "Claude Code", ConfigPath: settings}
	var report bytes.Buffer
	if err := inspectLocalAgent(agent, "", true, false, false, &report, nil); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(report.String(), "--clean") || strings.Contains(report.String(), "agt_fixture") {
		t.Fatal("doctor should offer cleanup without values")
	}
	if raw, _ := os.ReadFile(settings); string(raw) != original {
		t.Fatal("diagnosis changed settings")
	}
	cmd := &cobra.Command{}
	cmd.Flags().Bool("remove", true, "")
	cmd.SetOut(io.Discard)
	if err := runAgentsBootstrap(cmd, nil); err != nil {
		t.Fatal(err)
	}
	doc, err := loadJSONDocument(settings)
	if err != nil {
		t.Fatal(err)
	}
	if lookupString(doc, "env", "CLAUDE_CODE_USE_BEDROCK") != "1" || lookupString(doc, "env", "OTEL_LOGS_EXPORTER") != "console" || lookupNested(doc, "env", "ANTHROPIC_API_KEY") != nil || documentHasPreloopHooks(doc) {
		t.Fatal("bootstrap removal left orphaned configuration or removed a user preference")
	}
	if data, _ := os.ReadFile(settings); !bytes.Contains(data, []byte("user-hook")) {
		t.Fatal("user hook removed")
	}
}

func TestDoctorCodexPreservesOtherProviders(t *testing.T) {
	f := newCodexAPIKeyFixture(t)
	mustWriteRecoveryFile(t, f.home.agent.ConfigPath, "model_provider='preloop'\n[model_providers.work]\nname='work'\n[model_providers.preloop]\nbase_url='https://preloop.ai/openai/v1'\n")
	hooks, _ := approvalHookConfigPath(permissionSourceCodexCLI)
	mustWriteRecoveryFile(t, hooks, `{"hooks":{"PreToolUse":[{"hooks":[{"command":"preloop agents permission-hook"},{"command":"user-hook"}]}]}}`)
	if err := inspectLocalAgent(f.home.agent, "", true, true, true, io.Discard, nil); err != nil {
		t.Fatal(err)
	}
	doc, err := loadAgentConfigDocument(f.home.agent)
	if err != nil {
		t.Fatal(err)
	}
	if lookupString(doc, "model_providers", "work", "name") != "work" || lookupNested(doc, "model_providers", "preloop") != nil || doc["model_provider"] != nil {
		t.Fatal("incorrect provider cleanup")
	}
	if raw, _ := os.ReadFile(hooks); !bytes.Contains(raw, []byte("user-hook")) || bytes.Contains(raw, []byte("permission-hook")) {
		t.Fatal("incorrect hook cleanup")
	}
}

func TestDeferredFailedReonboardRestoresActiveRun(t *testing.T) {
	for _, fixture := range []func(*testing.T) onboardFixture{newClaudeSubscriptionFixture, newCodexAPIKeyFixture} {
		f := fixture(t)
		agent := f.home.agent
		opts := managedEnrollmentOptions{NoAgentControl: true, AutoApprove: true, SkipLiveValidate: true}
		f.rig.distinctKeys = true
		if isClaudeCodeAgent(agent) {
			mustWriteRecoveryFile(t, agent.ConfigPath, manualRigOriginalSettings)
			if err := os.Remove(filepath.Join(f.home.home, ".claude", ".credentials.json")); err != nil {
				t.Fatal(err)
			}
		}
		if _, err := runOnboardFixture(t, f, opts, ""); err != nil {
			t.Fatal(err)
		}
		// Preserve a change made since the original enrollment and prove the
		// prior key remains valid until the replacement passes its probe.
		if isClaudeCodeAgent(agent) {
			doc, err := loadAgentConfigDocument(agent)
			if err != nil {
				t.Fatal(err)
			}
			delete(doc["env"].(map[string]any), "CLAUDE_CODE_USE_BEDROCK")
			if err := writeAgentConfigDocument(agent, doc); err != nil {
				t.Fatal(err)
			}
		}
		before, err := captureConfig(enrollmentConfigPaths(agent, opts))
		if err != nil {
			t.Fatal(err)
		}
		prior, err := readLocalEnrollmentState(agent)
		if err != nil {
			t.Fatal(err)
		}
		f.home.agent.deferredProbe = &enrollmentProbeTransaction{}
		opts.SkipLiveValidate = false
		opts.DeferLiveValidate = true
		if _, err := runOnboardFixture(t, f, opts, ""); err != nil {
			t.Fatal(err)
		}
		if f.home.agent.deferredProbe.finish == nil {
			t.Fatal("deferred probe has no recovery for this run")
		}
		recoverDeferredGatewayValidationFailure(io.Discard, deferredLiveValidationResult{Agent: f.home.agent, Outcome: &managedLiveValidationOutcome{Attempted: true, ValidationResult: map[string]any{"live_validation_status": "failed"}}, Err: errors.New("route refused")})
		if changes, err := before.writes(); err != nil || len(changes) > 0 {
			t.Fatal("deferred failure changed prior working configuration")
		}
		now, err := readLocalEnrollmentState(agent)
		if err != nil || now.EnrollmentID != prior.EnrollmentID {
			t.Fatal("prior local enrollment lost")
		}
		if len(f.rig.revoked) > 0 {
			t.Fatal("replacement revoked the old key before validation")
		}
	}
}

func TestReactivatedEnrollmentUsesCurrentBaseline(t *testing.T) {
	for _, fixture := range []func(*testing.T) onboardFixture{newClaudeSubscriptionFixture, newCodexAPIKeyFixture} {
		f := fixture(t)
		agent := f.home.agent
		data, err := os.ReadFile(agent.ConfigPath)
		if err != nil {
			t.Fatal(err)
		}
		old := []byte("obsolete enrollment")
		previous, err := createLocalEnrollmentBackup(agent, true, old, managedMCPEnrollmentPlan{})
		if err != nil {
			t.Fatal(err)
		}
		if err := saveLocalEnrollmentState(previous); err != nil {
			t.Fatal(err)
		}
		current, err := enrollmentBackup(agent, true, data, managedMCPEnrollmentPlan{}, true)
		if err != nil {
			t.Fatal(err)
		}
		original, err := os.ReadFile(current.BackupPath)
		if err != nil || !bytes.Equal(original, data) || current.BackupPath == previous.BackupPath {
			t.Fatal("reactivation reused archived settings")
		}
	}
}

func TestLocalOnlySkipsRefusingServer(t *testing.T) {
	for _, fixture := range []func(*testing.T) onboardFixture{newClaudeSubscriptionFixture, newCodexAPIKeyFixture} {
		f := fixture(t)
		agent := f.home.agent
		data, err := os.ReadFile(agent.ConfigPath)
		if err != nil {
			t.Fatal(err)
		}
		opts := managedEnrollmentOptions{Level: "tools", NoModelRouting: true, NoAgentControl: true, AutoApprove: true, SkipLiveValidate: true}
		if _, err := runOnboardFixture(t, f, opts, ""); err != nil {
			t.Fatal(err)
		}
		requests := 0
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { requests++; w.WriteHeader(http.StatusForbidden) }))
		defer server.Close()
		t.Setenv("PRELOOP_URL", server.URL)
		t.Setenv("PRELOOP_TOKEN", "synthetic-session")
		err = executeOffboard(agent, true, "no", "no", offboardFlowOptions{})
		if err == nil || requests == 0 {
			t.Fatal("ordinary offboard did not surface server refusal")
		}
		before := requests
		cmd := &cobra.Command{}
		cmd.Flags().Bool("local-only", true, "")
		cmd.Flags().Bool("yes", true, "")
		cmd.SetOut(io.Discard)
		enrolled, err := os.ReadFile(agent.ConfigPath)
		if err != nil {
			t.Fatal(err)
		}
		action := cmd.Flags().String("flow-action", "cancel", "")
		for _, choice := range []string{"cancel", "disable", "retarget"} {
			*action = choice
			err := runAgentsOffboard(cmd, []string{agent.Name})
			if (choice == "cancel") != (err == nil) {
				t.Fatalf("unexpected offline %s result: %v", choice, err)
			}
			got, readErr := os.ReadFile(agent.ConfigPath)
			if readErr != nil || !bytes.Equal(enrolled, got) || requests != before {
				t.Fatalf("offline %s changed enrollment or contacted the server", choice)
			}
			record, readErr := readLocalEnrollmentState(agent)
			if readErr != nil || record.RestoredAt != nil {
				t.Fatalf("offline %s restored the local enrollment", choice)
			}
		}
		*action = "keep"
		if err := runAgentsOffboard(cmd, []string{agent.Name}); err != nil {
			t.Fatal(err)
		}
		got, err := os.ReadFile(agent.ConfigPath)
		if err != nil || !bytes.Equal(data, got) || requests != before {
			t.Fatal("offline restore changed original settings or requested the server")
		}
	}
}

func TestRestorePreservesHookAppendedToInstalledMatcher(t *testing.T) {
	path := filepath.Join(t.TempDir(), "settings.json")
	w := configWrite{Path: path, Before: configImage{true, []byte(`{"theme":"dark"}`), 0600},
		After: configImage{true, []byte(`{"theme":"dark","hooks":{"Stop":[{"matcher":"*","hooks":[{"command":"preloop agents permission-hook stop"}]}]}}`), 0600}}
	mustWriteRecoveryFile(t, path, `{"theme":"dark","hooks":{"Stop":[{"matcher":"*","hooks":[{"command":"preloop agents permission-hook stop"},{"command":"user-hook"}]}]}}`)
	for i := 0; i < 2; i++ {
		if err := w.undo(); err != nil {
			t.Fatal(err)
		}
		raw, err := os.ReadFile(path)
		if err != nil || bytes.Contains(raw, []byte("permission-hook")) || !bytes.Contains(raw, []byte("user-hook")) || !bytes.Contains(raw, []byte("matcher")) {
			t.Fatal("restoring an edited matcher left a managed hook or removed the user's hook")
		}
	}
}

func TestExplicitBootstrapRemovalKeepsBinaryForSeparateEnrollment(t *testing.T) {
	f := newOrgTestFixture(t)
	if _, err := f.enroll(true); err != nil {
		t.Fatal(err)
	}
	agent := AgentConfig{Name: "Claude Code", ConfigPath: claudeUserSettingsPath()}
	if err := saveLocalEnrollmentState(&localEnrollmentState{AgentName: agent.Name, ConfigPath: agent.ConfigPath, BackupPath: filepath.Join(f.home, "original")}); err != nil {
		t.Fatal(err)
	}
	binary := installedBootstrapBinary(t, f)
	if err := removeRequestedOrgBootstrap(io.Discard); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(binary); err != nil {
		t.Fatal("removal deleted the CLI used by the separate enrollment")
	}
	if _, err := os.Stat(orgTestServicePath(t)); !os.IsNotExist(err) {
		t.Fatal("bootstrap runner service remains")
	}
}

func TestDoctorAfterLocalRestoreProtectsPriorRouteAndFindsNewHooks(t *testing.T) {
	f := newClaudeSubscriptionFixture(t)
	settings := f.home.agent.ConfigPath
	mustWriteRecoveryFile(t, settings, `{"env":{"ANTHROPIC_BASE_URL":"https://preloop.ai/anthropic"},"theme":"light"}`)
	baseline, err := readConfigImage(settings)
	if err != nil {
		t.Fatal(err)
	}
	state, err := enrollmentBackup(f.home.agent, true, baseline.Data, managedMCPEnrollmentPlan{}, true)
	if err != nil {
		t.Fatal(err)
	}
	now := state.AppliedAt
	state.RestoredAt = &now
	if err := storeConfigWrites(state, []configWrite{{settings, baseline, configImage{true, []byte(`{"theme":"managed"}`), 0600}}}); err != nil {
		t.Fatal(err)
	}
	if err := saveLocalEnrollmentState(state); err != nil {
		t.Fatal(err)
	}
	mustWriteRecoveryFile(t, settings, `{"env":{"ANTHROPIC_BASE_URL":"https://preloop.ai/anthropic"},"theme":"dark","hooks":{"Stop":[{"hooks":[{"command":"preloop agents permission-hook stop"}]}]}}`)
	if err := inspectLocalAgent(f.home.agent, "", true, true, true, io.Discard, nil); err != nil {
		t.Fatal(err)
	}
	doc, err := loadJSONDocument(settings)
	if err != nil || documentHasPreloopHooks(doc) || lookupString(doc, "env", "ANTHROPIC_BASE_URL") == "" || lookupString(doc, "theme") != "dark" {
		t.Fatal("doctor failed to distinguish the prior route from a newly orphaned hook")
	}
}

func TestDesktopRollbackRestoresOnlyInstalledPolicyValues(t *testing.T) {
	_, calls := stubClaudeDesktopDevice(t, "windows")
	originalReader := readDesktopRoutePolicyValues
	t.Cleanup(func() { readDesktopRoutePolicyValues = originalReader })
	values := map[string]desktopPolicyValue{"inferenceProvider": {"REG_SZ", "user"}}
	readDesktopRoutePolicyValues = func() (map[string]desktopPolicyValue, error) { return values, nil }
	snap, err := captureConfig([]string{claudeDesktopWindowsPolicyKey})
	if err != nil {
		t.Fatal(err)
	}
	values["inferenceProvider"] = desktopPolicyValue{"REG_SZ", "gateway"}
	values["inferenceCredentialKind"] = desktopPolicyValue{"REG_SZ", "helper-script"}
	values["inferenceGatewayAuthScheme"] = desktopPolicyValue{"REG_SZ", "x-api-key"}
	writes, err := snap.writes()
	if err != nil {
		t.Fatal(err)
	}
	values["inferenceGatewayAuthScheme"] = desktopPolicyValue{"REG_SZ", "user-edit"}
	if err := undoConfigWrites(writes); err != nil {
		t.Fatal(err)
	}
	if len(*calls) != 2 || (*calls)[0][1] != "add" || (*calls)[0][8] != "user" || (*calls)[1][1] != "delete" || (*calls)[1][4] != "inferenceCredentialKind" {
		t.Fatal("restore did not preserve the original policy and subsequent user change")
	}
}

func TestReactivationRetainsUnfinishedLocalCleanup(t *testing.T) {
	for _, f := range []func(*testing.T) onboardFixture{newClaudeSubscriptionFixture, newCodexAPIKeyFixture} {
		fixture := f(t)
		agent := fixture.home.agent
		before, err := readConfigImage(agent.ConfigPath)
		if err != nil {
			t.Fatal(err)
		}
		local, err := enrollmentBackup(agent, true, before.Data, managedMCPEnrollmentPlan{}, true)
		if err != nil {
			t.Fatal(err)
		}
		live := before
		live.Data = append(append([]byte{}, before.Data...), '\n')
		if err := os.WriteFile(agent.ConfigPath, live.Data, before.Mode); err != nil {
			t.Fatal(err)
		}
		if err := storeConfigWrites(local, []configWrite{{agent.ConfigPath, before, live}}); err != nil {
			t.Fatal(err)
		}
		for _, cancelled := range []bool{false, true} {
			local.OffboardArchived = !cancelled
			local.CancelledLocallyPending = cancelled
			if err := saveLocalEnrollmentState(local); err != nil {
				t.Fatal(err)
			}
			next, err := enrollmentBackup(agent, true, live.Data, managedMCPEnrollmentPlan{}, true)
			if err != nil {
				t.Fatal(err)
			}
			target, err := recordedRemoval(next, agent.ConfigPath, live)
			if err != nil || !bytes.Equal(target.Data, before.Data) {
				t.Fatal("reactivation adopted an unfinished local write as its baseline")
			}
		}
	}
}

func TestDeferredProbeWithMissingGeminiLauncher(t *testing.T) {
	for _, passed := range []bool{false, true} {
		t.Run(map[bool]string{true: "accepted", false: "refused"}[passed], func(t *testing.T) {
			f := newClaudeSubscriptionFixture(t)
			path := filepath.Join(f.home.home, ".gemini", "settings.json")
			original := `{"security":{"auth":{"selectedType":"gemini-api-key"}},"model":{"name":"gemini-2.5-flash"}}`
			mustWriteRecoveryFile(t, path, original)
			t.Setenv("GEMINI_API_KEY", "synthetic-gemini-api-key")
			agent := AgentConfig{Name: "Gemini CLI", ConfigPath: path, deferredProbe: &enrollmentProbeTransaction{}}
			f.home.agent = agent
			opts := managedEnrollmentOptions{NoAgentControl: true, AutoApprove: true, DeferLiveValidate: true}
			_, err := runOnboardFixture(t, f, opts, "")
			var skip *managedLauncherSkippedError
			if !errors.As(err, &skip) || agent.deferredProbe.finish == nil {
				t.Fatalf("expected partial enrollment awaiting its probe, got %v", err)
			}
			probed := false
			oldRunner := deferredLiveValidationRunner
			t.Cleanup(func() { deferredLiveValidationRunner = oldRunner })
			deferredLiveValidationRunner = func(_ *api.Client, a AgentConfig, seed map[string]interface{}) (*managedLiveValidationOutcome, error) {
				live, err := readLocalEnrollmentState(a)
				data, readErr := os.ReadFile(path)
				probed = err == nil && live.EnrollmentID != "" && readErr == nil && string(data) != original
				outcome := &managedLiveValidationOutcome{Attempted: true, Passed: passed, ValidationResult: seed}
				if !passed {
					seed["live_validation_status"] = "failed"
					return outcome, errors.New("mock upstream refusal")
				}
				return outcome, nil
			}
			runDeferredLiveValidationsParallel(f.rig.client(), []AgentConfig{agent}, io.Discard)
			if !probed {
				t.Fatal("the gateway probe ran after the partial enrollment had already been rolled back")
			}
			_, err = readLocalEnrollmentState(agent)
			data, readErr := os.ReadFile(path)
			if readErr != nil || passed && (err != nil || string(data) == original) || !passed && (!errors.Is(err, os.ErrNotExist) || string(data) != original) {
				t.Fatal("the final configuration does not match the probe result")
			}
		})
	}
}

func TestLocalRecoveryWithUnrelatedCorruptRecord(t *testing.T) {
	f := newCodexAPIKeyFixture(t)
	agent := f.home.agent
	original, err := os.ReadFile(agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	opts := managedEnrollmentOptions{Level: "tools", NoModelRouting: true, NoAgentControl: true, AutoApprove: true, SkipLiveValidate: true}
	if _, err := runOnboardFixture(t, f, opts, ""); err != nil {
		t.Fatal(err)
	}
	path, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	mustWriteRecoveryFile(t, filepath.Join(filepath.Dir(path), "other.json"), "{broken")
	for _, doctor := range []bool{true, false} {
		cmd := &cobra.Command{}
		cmd.Flags().Bool("yes", true, "")
		cmd.SetOut(io.Discard)
		cmd.SetErr(io.Discard)
		if err := runLocalAgentCleanup(cmd, []string{agent.Name}, !doctor, doctor); err != nil {
			t.Fatalf("unrelated broken record blocked local recovery: %v", err)
		}
	}
	data, err := os.ReadFile(agent.ConfigPath)
	if err != nil || !bytes.Equal(data, original) {
		t.Fatal("healthy enrollment was not restored")
	}
	mustWriteRecoveryFile(t, path, "{broken")
	if err := inspectLocalAgent(agent, "", false, true, true, io.Discard, nil); err == nil {
		t.Fatal("a corrupt record for the selected agent must be reported")
	}
}
