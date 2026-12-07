//go:build unix

package cmd

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"time"

	"github.com/spf13/cobra"
)

type spawnLaunch struct {
	ID     string `json:"id"`
	Ticket string `json:"ticket"`
	Parent string `json:"parent_session_id,omitempty"`
	Alias  string `json:"alias,omitempty"`
}

func requestSpawnLaunch(
	cmd *cobra.Command, cred permissionHookCredential, parent, handoff string, prepare bool,
) (spawnLaunch, error) {
	host, _ := os.Hostname()
	var spawn spawnLaunch
	if handoff != "" {
		payload := map[string]string{"handoff": handoff, "host": host}
		err := supervisionRequest(cmd.Context(), cred, http.MethodPost, spawnAPIPath+"/handoff", payload, &spawn)
		return spawn, err
	}
	alias := mustFlagString(cmd, "alias")
	payload := map[string]any{
		"alias": alias, "host": host, "remote": prepare,
		"task": mustFlagString(cmd, "task"), "harness": mustFlagString(cmd, "harness"),
		"model": mustFlagString(cmd, "model"),
	}
	if parent != "" {
		payload["parent_session_id"] = parent
	}
	if err := supervisionRequest(cmd.Context(), cred, http.MethodPost, spawnAPIPath, payload, &spawn); err != nil {
		return spawnLaunch{}, err
	}
	spawn.Alias, spawn.Parent = alias, parent
	return spawn, nil
}

func runSupervisedSpawn(cmd *cobra.Command, args []string) error {
	handoff := os.Getenv(supervisorHandoffEnvVar)
	prepare, _ := cmd.Flags().GetBool("prepare-remote")
	cred, parent, err := supervisionOrigin(mustFlagString(cmd, "session"), mustFlagString(cmd, "harness"))
	if err != nil {
		return err
	}
	spawn, err := requestSpawnLaunch(cmd, cred, parent, handoff, prepare)
	if err != nil && handoff == "" && !prepare && supervisionUnsupported(err) {
		// An older server: still pass lineage and alias so the worker
		// registers as this session's child and notes can reach it.
		fmt.Fprintln(cmd.ErrOrStderr(), "preloop spawn: this server does not supervise sessions yet; starting the worker unsupervised with its parent and alias")
		return runLineageOnlySpawn(cmd, args, parent)
	}
	if err != nil {
		return err
	}
	if prepare {
		return json.NewEncoder(cmd.OutOrStdout()).Encode(spawn)
	}

	child := exec.Command(args[0], args[1:]...)
	child.Env = supervisedEnvironment(os.Environ(), spawn.Parent, spawn.Alias, spawn.Ticket)
	child.Stdin, child.Stdout, child.Stderr = cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr()
	child.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	child.WaitDelay = 5 * time.Second

	ctx, cancel := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	waitErr := child.Start()
	if waitErr == nil {
		waitErr = superviseChild(ctx, cmd, cred, spawn.ID, child)
	}
	report := map[string]int{"exit_code": 127}
	if child.ProcessState != nil {
		status := child.ProcessState.Sys().(syscall.WaitStatus)
		report["exit_code"] = status.ExitStatus()
		if status.Signaled() {
			report["exit_signal"] = int(status.Signal())
			report["exit_code"] = 128 + int(status.Signal())
			waitErr = &processExitError{code: report["exit_code"], err: waitErr}
		}
	}
	var reportErr error
	for attempt := 0; attempt < 3; attempt++ {
		reportErr = supervisionRequest(context.Background(), cred, http.MethodPost, spawnAPIPath+"/"+spawn.ID+"/exit", report, nil)
		if reportErr == nil {
			break
		}
		if attempt < 2 {
			time.Sleep(time.Duration(attempt+1) * time.Second)
		}
	}
	return errors.Join(wrapProcessExit(waitErr), reportErr)
}

func superviseChild(ctx context.Context, cmd *cobra.Command, cred permissionHookCredential, spawnID string, child *exec.Cmd) error {
	done := make(chan error, 1)
	go func() { done <- child.Wait() }()
	ticker := time.NewTicker(5 * time.Second)
	defer ticker.Stop()
	pid := child.Process.Pid
	pulse := func() bool {
		var result struct {
			StopRequested bool `json:"stop_requested"`
		}
		err := supervisionRequest(ctx, cred, http.MethodPost, spawnAPIPath+"/"+spawnID+"/heartbeat", map[string]int{"pid": pid, "process_group": pid}, &result)
		if err != nil && ctx.Err() == nil {
			fmt.Fprintln(cmd.ErrOrStderr(), err)
		}
		return result.StopRequested
	}
	if !pulse() {
		for {
			select {
			case err := <-done:
				return err
			case <-ticker.C:
				if !pulse() {
					continue
				}
			case <-ctx.Done():
			}
			break
		}
	}

	// Kill the group even if its leader exits while descendants are alive.
	_ = syscall.Kill(-pid, syscall.SIGTERM)
	grace := time.NewTimer(2 * time.Second)
	defer grace.Stop()
	select {
	case err := <-done:
		_ = syscall.Kill(-pid, syscall.SIGKILL)
		return err
	case <-grace.C:
		_ = syscall.Kill(-pid, syscall.SIGKILL)
		return <-done
	}
}
