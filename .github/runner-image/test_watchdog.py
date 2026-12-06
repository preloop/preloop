"""Exercise watchdog decisions with local fixtures and fake host commands."""

import errno
import importlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import watchdog as guest
from watchdog_common import Watchdog

incus = importlib.import_module("incus-watchdog")
UNIT = "actions.runner.example-repo.example-slot.service"
CONTAINER_UNIT = "preloop-uniform@example-slot.service"
RW = ("/", "/dev/vda2", "ext4", {"rw"})
RO = ("/", "/dev/vda2", "ext4", {"ro"})


class WatchdogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.state = self.root / "state.json"
        self.metrics = self.root / "metrics.prom"

    def record(self, now: float = 10000, *, dry_run: bool = False) -> Watchdog:
        """Create a recorder using temporary, persistent fixture files."""
        return Watchdog(
            self.state, self.metrics, dry_run, limit=3, window=3600, now=now
        )

    def runner(self, **overrides: object) -> guest.Runner:
        """Build a locally observable legacy runner."""
        fields = dict(
            unit=UNIT,
            name="example-slot",
            active=True,
            restarts=0,
            root=self.root,
            observable=True,
            listener=True,
            workers={},
            pending=False,
            log_signature="",
        )
        return guest.Runner(**(fields | overrides))

    def test_budget_counts_failed_repairs_and_expires(self) -> None:
        action = unittest.mock.Mock(return_value=False)
        for offset in range(3):
            self.record(10000 + offset).repair("prune", "runner", action)
        watchdog = self.record(10003)
        self.assertFalse(watchdog.repair("prune", "runner", action))
        watchdog.publish(guest.PREFIX, {"unhealthy": 0})
        self.assertIn('repairs_exhausted{kind="prune"} 1', self.metrics.read_text())
        self.assertEqual(action.call_count, 3)
        latest = self.record(13601)
        self.assertTrue(latest.repair("prune", "runner", lambda: True))

    def test_dry_run_has_no_side_effects(self) -> None:
        watchdog = self.record(dry_run=True)
        action = unittest.mock.Mock()
        self.assertFalse(watchdog.repair("prune", "runner", action))
        watchdog.publish(guest.PREFIX, {"unhealthy": 0})
        action.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertFalse(self.metrics.exists())

    def test_filesystem_failure_classification(self) -> None:
        with patch.object(
            guest, "run", return_value=(0, "Filesystem state: clean with errors")
        ):
            self.assertEqual(guest.filesystem_failure(self.root, RW), "ext4_errors")
        self.assertEqual(guest.filesystem_failure(self.root, RO), "readonly")
        with patch.object(guest, "run", return_value=(0, "Filesystem state: clean")):
            self.assertIsNone(guest.filesystem_failure(self.root, RW))
            with patch.object(
                guest.tempfile, "TemporaryFile", side_effect=OSError(errno.EIO, "io")
            ):
                self.assertEqual(guest.filesystem_failure(self.root, RW), "unwritable")
            with patch.object(
                guest.tempfile,
                "TemporaryFile",
                side_effect=OSError(errno.ENOSPC, "full"),
            ):
                self.assertIsNone(guest.filesystem_failure(self.root, RW))
            with patch.object(guest, "run", side_effect=[(0, ""), (1, "")]):
                self.assertEqual(
                    guest.filesystem_failure(self.root, RW, "example"), "unwritable"
                )

    def test_fence_stops_before_remount_and_never_touches_a_live_worker(self) -> None:
        fence = self.root / "fenced"
        runner = self.runner()
        watch = self.record()
        with (
            patch.object(guest, "proc_snapshot", return_value={}),
            patch.object(
                guest, "observe", return_value=self.runner(workers={"4:1": 20})
            ),
            patch.object(guest, "run") as command,
        ):
            self.assertFalse(
                guest.readonly_repair(
                    watch,
                    {self.root: "readonly"},
                    {self.root: ""},
                    [runner],
                    ("docker",),
                    fence,
                )
            )
            command.assert_not_called()
        self.assertFalse(fence.exists())
        with (
            patch.object(guest, "proc_snapshot", return_value={}),
            patch.object(guest, "observe", return_value=runner),
            patch.object(guest, "mount", side_effect=[RO, RW]),
            patch.object(guest, "filesystem_failure", return_value=None),
            patch.object(guest, "run", return_value=(0, "")) as command,
        ):
            self.assertTrue(
                guest.readonly_repair(
                    watch,
                    {self.root: "readonly"},
                    {self.root: ""},
                    [runner],
                    ("docker",),
                    fence,
                )
            )
            self.assertEqual(
                [call.args[:2] for call in command.call_args_list],
                [("systemctl", "stop"), ("mount", "-o")],
            )
            self.assertTrue(fence.exists())

    def test_failed_remount_retains_fence(self) -> None:
        fence = self.root / "fenced"
        with (
            patch.object(guest, "mount", return_value=RO),
            patch.object(guest, "run", return_value=(1, "")),
        ):
            self.assertFalse(
                guest.readonly_repair(
                    self.record(),
                    {self.root: "readonly"},
                    {self.root: ""},
                    [],
                    ("docker",),
                    fence,
                )
            )
        self.assertTrue(fence.exists())

    def test_disk_thresholds_and_daily_trim(self) -> None:
        stat = os.statvfs_result((4096, 4096, 100, 19, 19, 100, 14, 14, 0, 0))
        with patch.object(guest.os, "statvfs", return_value=stat):
            self.assertEqual(guest.disk_pressure(self.root, 20, 15), (True, True))
        watchdog = self.record(200000)
        with (
            patch.object(guest, "mount", return_value=RW),
            patch.object(guest, "run", return_value=(0, "")) as command,
        ):
            guest.trim(watchdog, {self.root})
            guest.trim(watchdog, {self.root})
            command.assert_called_once_with("fstrim", "/", timeout=45)

    def test_prune_preserves_recent_and_special_paths(self) -> None:
        work = self.root / "_work"
        old = work / "old-checkout"
        tool = work / "_tool" / "example" / "1.0"
        temp = work / "_temp"
        new = work / "active-checkout"
        for path in (old, tool, temp, new):
            path.mkdir(parents=True)
        for path in (old, tool, temp):
            os.utime(path, (1, 1))
        guest.prune_legacy(self.root)
        self.assertFalse(old.exists())
        self.assertFalse(tool.exists())
        self.assertTrue(temp.exists())
        self.assertTrue(new.exists())

    def test_listener_log_and_worker_thresholds(self) -> None:
        diag = self.root / "_diag"
        diag.mkdir()
        log = diag / "Runner_example.log"
        log.write_text("Running job: Example\n")
        self.assertEqual(guest.diagnostics(self.root)[:2], (True, True))
        log.write_text(
            "Running job: Example\nJob Example completed with result: Succeeded\n"
        )
        self.assertEqual(guest.diagnostics(self.root)[:2], (True, False))
        watchdog = self.record()
        missing = self.runner(pending=True)
        for tick in range(4):
            watchdog.now = 10000 + tick * 60
            self.assertEqual(
                guest.stalled(watchdog, missing),
                "worker_missing" if tick == 3 else None,
            )
        worker = self.runner(workers={"4:1": 123})
        for tick in range(16):
            watchdog.now = 10240 + tick * 60
            self.assertEqual(
                guest.stalled(watchdog, worker),
                "worker_stalled" if tick == 15 else None,
            )
        self.assertIsNone(guest.stalled(watchdog, self.runner(workers={"4:1": 124})))
        self.assertIsNone(
            guest.stalled(
                watchdog, self.runner(workers={"4:1": 124}, log_signature="new")
            )
        )

    def test_runner_repairs_recheck_live_state(self) -> None:
        watch = self.record()
        missing = self.runner(pending=True)
        watch.data["observations"] = {
            UNIT: {
                "kind": "worker_missing",
                "logs": "",
                "cpu": {},
                "since": watch.now - 180,
                "seen": watch.now - 60,
            },
        }
        with (
            patch.object(guest, "proc_snapshot", return_value={}),
            patch.object(
                guest, "observe", return_value=self.runner(workers={"5:2": 1})
            ) as get,
            patch.object(guest, "service_action", return_value=True) as service,
        ):
            guest.check_runners(watch, [missing], ("docker",))
            service.assert_not_called()
            get.return_value = missing
            guest.check_runners(watch, [missing], ("docker",))
            service.assert_called_once_with("restart", UNIT)

    def test_inactive_and_crash_loop_repair(self) -> None:
        for active in (False, True):
            with self.subTest(active=active):
                watch = self.record(dry_run=True)
                loop = self.runner(active=active, listener=False, restarts=3)
                watch.data["unit_state"] = {
                    UNIT: {"restarts": 1, "missing_since": watch.now - 180},
                }
                with (
                    patch.object(guest, "proc_snapshot", return_value={}),
                    patch.object(guest, "observe", return_value=loop),
                    patch.object(watch, "repair") as repair,
                ):
                    guest.check_runners(watch, [loop], ("docker",))
                    self.assertIn(
                        "listener_crash_loop" if active else "unit_inactive",
                        watch.checks,
                    )
                    self.assertEqual(
                        repair.call_args.args[:2], ("runner_restart", "example-slot")
                    )

    def test_inactive_pending_log_and_unobservable_active_unit(self) -> None:
        watch = self.record()
        inactive = self.runner(
            active=False, observable=False, listener=False, pending=True
        )
        watch.data["unit_state"] = {UNIT: {"missing_since": watch.now - 180}}
        unobservable = self.runner(listener=False, observable=False)
        with (
            patch.object(guest, "proc_snapshot", return_value={}),
            patch.object(guest, "observe", return_value=unobservable) as observe,
            patch.object(guest, "service_action", return_value=True) as service,
        ):
            guest.check_runners(watch, [unobservable], ("docker",))
            service.assert_not_called()
            observe.return_value = inactive
            guest.check_runners(watch, [inactive], ("docker",))
            service.assert_called_once_with("restart", UNIT)

    def test_observe_systemd_failure_and_legacy_cgroup(self) -> None:
        group = "/system.slice/example.service"
        processes = {
            20: guest.Process(20, 1, "20:1", 1, "Runner.Listener", group),
            22: guest.Process(22, 20, "22:3", 5, "Runner.Worker", group),
            24: guest.Process(24, 22, "24:5", 70, "pytest", group + "/steps"),
            25: guest.Process(25, 1, "25:6", 80, "Runner.Worker", "/unrelated"),
        }
        diag = self.root / "_diag"
        diag.mkdir()
        (diag / "Runner_example.log").write_text("Running job: Example\n")
        status = (
            f"ActiveState=active\nControlGroup={group}\n"
            f"WorkingDirectory={self.root}\nUnitFileState=enabled\nMainPID=20\n"
        )
        with patch.object(guest, "run", return_value=(0, status)):
            runner = guest.observe(UNIT, processes, ("docker",))
        assert runner is not None
        self.assertTrue(runner.listener and runner.observable and runner.pending)
        self.assertEqual(runner.workers, {"22:3": 5, "24:5": 70})
        with patch.object(guest, "run", return_value=(1, "")):
            unknown = guest.observe(UNIT, processes, ("docker",))
        assert unknown is not None
        self.assertIsNone(unknown.active)
        self.assertFalse(unknown.idle)

    def test_observe_uniform_requires_owned_container_and_matching_process(
        self,
    ) -> None:
        group = "/system.slice/docker-example.scope"
        processes = {
            32: guest.Process(32, 1, "32:12", 1, "docker-init", group),
            33: guest.Process(33, 32, "33:13", 8, "Runner.Worker", group),
            44: guest.Process(44, 1, "44:22", 13, "Runner.Worker", "/other"),
        }
        status = "ActiveState=active\nControlGroup=/system.slice/example.service\nMainPID=10\n"
        with (
            patch.object(guest, "run", side_effect=[(0, status), (0, "true 32")]),
            patch.object(guest, "diagnostics", return_value=(True, False, "")) as diag,
        ):
            runner = guest.observe(CONTAINER_UNIT, processes, ("docker",))
            diag.assert_called_once_with(Path("/proc/32/root/home/runner"))
        assert runner is not None
        self.assertTrue(runner.observable)
        self.assertEqual(runner.workers, {"33:13": 8})
        for result in ("false 32", "true 99"):
            with patch.object(guest, "run", side_effect=[(0, status), (0, result)]):
                runner = guest.observe(CONTAINER_UNIT, processes, ("docker",))
            assert runner is not None
            self.assertFalse(runner.observable)
            self.assertEqual(runner.workers, {})

    def test_uniform_docker_recovery_preserves_workers_and_waits_for_outage(
        self,
    ) -> None:
        watch = self.record()
        runner = self.runner(unit=CONTAINER_UNIT, observable=False, listener=False)
        init = guest.Process(1, 0, "1:1", 1, "systemd", "/init.scope")
        worker = guest.Process(80, 1, "80:1", 20, "Runner.Worker", "/container")
        with (
            patch.object(guest, "run", return_value=(1, "")),
            patch.object(guest, "proc_snapshot", return_value={1: init}) as proc,
            patch.object(guest, "observe", return_value=runner),
            patch.object(guest, "service_action", return_value=True) as service,
        ):
            guest.check_services(
                watch, {"docker_unit": "docker.service"}, [runner], ("docker",)
            )
            service.assert_not_called()
            watch.now += 180
            proc.return_value = {1: init, 80: worker}
            guest.check_services(
                watch, {"docker_unit": "docker.service"}, [runner], ("docker",)
            )
            service.assert_not_called()
            proc.return_value = {1: init}
            guest.check_services(
                watch, {"docker_unit": "docker.service"}, [runner], ("docker",)
            )
            service.assert_called_once_with("restart", "docker.service")

    def test_github_single_call_clock_and_credential(self) -> None:
        credential = self.root / "credential"
        credential.write_text("fixture_token\n")
        response = "HTTP/2 200\ndate: Thu, 01 Jan 1970 00:01:40 GMT\n\n"
        response += json.dumps(
            {"runners": [{"name": "example-slot", "status": "offline"}]}
        )
        with (
            patch.object(guest, "run", return_value=(0, response)) as curl,
            patch.object(guest.time, "time", return_value=90),
        ):
            status, skew, records = guest.github_status(credential, "example/repo")
            self.assertEqual((status, skew), (0, 10))
            self.assertEqual(records["example-slot"]["status"], "offline")
            self.assertEqual(curl.call_count, 1)
            self.assertNotIn("fixture_token", str(curl.call_args.args))
            self.assertIn("fixture_token", curl.call_args.kwargs["stdin"])
        rejected = "HTTP/2 403\n\n" + json.dumps({"message": "rate limit"})
        with patch.object(guest, "run", return_value=(0, rejected)):
            self.assertEqual(
                guest.github_status(credential, "example/repo"), (403, None, {})
            )

    def test_postgres_connection(self) -> None:
        with patch.object(guest.socket, "create_connection", side_effect=OSError):
            self.assertFalse(guest.postgres_ready(5433))
        with patch.object(guest.socket, "create_connection") as connect:
            self.assertTrue(guest.postgres_ready(5432))
            connect.assert_called_once_with(("127.0.0.1", 5432), timeout=1)

    def test_dns_https_and_api_failures_are_report_only(self) -> None:
        for code, failing in ((6, "dns"), (35, "https"), (403, "github_api")):
            with self.subTest(code=code):
                watch = self.record()
                with (
                    patch.object(
                        guest, "github_status", return_value=(code, None, {})
                    ) as status,
                    patch.object(watch, "repair") as repair,
                ):
                    for _ in range(2):
                        guest.check_github(
                            watch,
                            "example/repo",
                            self.root / "credential",
                            [self.runner()],
                            ("docker",),
                        )
                status.assert_called_once()
                repair.assert_not_called()
                self.assertTrue(watch.data["github_checks"][failing])

    def test_guest_service_and_network_repairs(self) -> None:
        self.state.write_text(
            json.dumps(
                {
                    "offline": {UNIT: 100},
                    "unit_state": {UNIT: {"restarts": 1, "missing_since": 100}},
                }
            )
        )
        config = self.root / "config.json"
        config.write_text(
            json.dumps(
                {
                    "runners": [UNIT],
                    "runtime_dir": str(self.root),
                    "state_dir": str(self.root),
                    "docker_unit": "docker.service",
                    "postgres": {"5432": "example-postgres"},
                    "trim": False,
                }
            )
        )
        with (
            patch("sys.argv", ["watchdog.py", str(config)]),
            patch.object(guest, "proc_snapshot", return_value={}),
            patch.object(guest, "observe", return_value=self.runner()),
            patch.object(guest, "mount", return_value=RW),
            patch.object(guest, "filesystem_failure", return_value=None),
            patch.object(guest, "disk_pressure", return_value=(True, False)),
            patch.object(guest, "postgres_ready", return_value=False),
            patch.object(
                guest,
                "github_status",
                return_value=(
                    0,
                    9.0,
                    {"example-slot": {"status": "offline", "busy": False}},
                ),
            ),
            patch.object(guest, "service_action", return_value=True) as service,
            patch.object(
                guest,
                "run",
                side_effect=lambda *cmd, **kw: (1 if "info" in cmd else 0, ""),
            ) as run,
        ):
            self.assertEqual(guest.main(), 0)
            self.assertIn(
                ("restart", UNIT), [call.args for call in service.call_args_list]
            )
            self.assertIn(
                ("restart", "docker.service"),
                [call.args for call in service.call_args_list],
            )
            self.assertIn(
                ("docker", "restart", "example-postgres"),
                [call.args for call in run.call_args_list],
            )
            text = (self.root / "guest.prom").read_text()
            for check in (
                "disk_space",
                "github_offline",
                "clock_skew",
                "docker",
                "postgres",
            ):
                self.assertIn(f'check="{check}"}} 1', text)

    def test_incus_quota_and_global_repair_budget(self) -> None:
        responses = [(0, "Usage: 345GiB\nTotal: 400GiB\n"), (0, "example-vm,RUNNING\n")]
        with (
            patch(
                "sys.argv",
                ["incus-watchdog.py", "default", "example-vm", str(self.root)],
            ),
            patch.object(incus, "run", side_effect=responses * 2),
            patch.object(incus, "state", return_value=incus.GuestStatus(True)),
            patch.object(incus, "trim", return_value=True) as trim,
        ):
            self.assertEqual(incus.main(), 0)
            self.assertEqual(incus.main(), 0)
        trim.assert_called_once_with("example-vm")
        results = (self.root / "incus.prom").read_text()
        self.assertIn("volume_used_ratio 0.8625", results)
        self.assertIn('repairs_exhausted{kind="external"} 1', results)

    def test_incus_respects_inhibit_and_agent_outage(self) -> None:
        inhibit = self.root / "inhibit"
        inhibit.touch()
        args = ["incus-watchdog.py", "default", "example-vm", str(self.root)]
        with patch("sys.argv", args), patch.object(incus, "run") as command:
            self.assertEqual(incus.main(), 0)
            command.assert_not_called()
        inhibit.unlink()
        with (
            patch("sys.argv", args),
            patch.object(incus, "state", return_value=incus.GuestStatus(False)),
            patch.object(
                incus,
                "run",
                side_effect=[
                    (0, "Usage: 345GiB\nTotal: 400GiB\n"),
                    (0, "example-vm,RUNNING\n"),
                ],
            ) as command,
        ):
            self.assertEqual(incus.main(), 1)
            self.assertEqual(command.call_count, 2)
        self.assertIn('check="guest_agent"} 1', (self.root / "incus.prom").read_text())

    def test_incus_starts_stopped_vm(self) -> None:
        with (
            patch(
                "sys.argv",
                ["incus-watchdog.py", "default", "example-vm", str(self.root)],
            ),
            patch.object(
                incus,
                "run",
                side_effect=[
                    (0, "Usage: 250GiB\nTotal: 400GiB\n"),
                    (0, "example-vm,STOPPED\n"),
                    (0, ""),
                ],
            ) as command,
        ):
            self.assertEqual(incus.main(), 0)
        command.assert_called_with(incus.INCUS, "start", "example-vm", timeout=45)

    def test_incus_reports_missing_and_stale_guest_metrics_after_boot_grace(
        self,
    ) -> None:
        for age, metrics in (
            (12, ""),
            (600, ""),
            (600, "ci_runner_watchdog_last_run_timestamp_seconds 500\n"),
        ):
            with (
                patch.object(incus.time, "time", return_value=1000),
                patch.object(
                    incus,
                    "guest",
                    side_effect=[(0, ""), (0, metrics), (0, f"{age}.12 0.0\n")],
                ),
            ):
                status = incus.state("example-vm")
            self.assertTrue(status.responsive)
            self.assertEqual(status.watchdog_stale, age > 300)
            self.assertFalse(status.fenced)
        args = ["incus-watchdog.py", "default", "example-vm", str(self.root)]
        with (
            patch("sys.argv", args),
            patch.object(
                incus,
                "state",
                return_value=incus.GuestStatus(True, watchdog_stale=True),
            ),
            patch.object(
                incus,
                "run",
                side_effect=[
                    (0, "Usage: 250GiB\nTotal: 400GiB\n"),
                    (0, "example-vm,RUNNING\n"),
                ],
            ),
        ):
            self.assertEqual(incus.main(), 1)
        self.assertIn(
            'check="guest_watchdog_stale"} 1', (self.root / "incus.prom").read_text()
        )

    def test_incus_fsck_only_on_verified_readonly_root(self) -> None:
        readonly = ("/dev/vda2", "ext4", {"ro"})
        writable = ("/dev/vda2", "ext4", {"rw"})
        with (
            patch.object(
                incus,
                "state",
                return_value=incus.GuestStatus(True, unhealthy=True, fenced=True),
            ),
            patch.object(incus, "root_mount", side_effect=[readonly, readonly]),
            patch.object(incus, "wait_for_root", side_effect=[readonly, writable]),
            patch.object(
                incus, "guest", side_effect=[(0, "/ ro,relatime\n"), (1, "")]
            ) as call,
            patch.object(incus, "run", return_value=(0, "")) as command,
            patch.object(incus, "trim", return_value=True),
        ):
            self.assertTrue(incus.repair_readonly("example-vm"))
            self.assertEqual(
                call.call_args_list[-1].args,
                ("example-vm", "/usr/sbin/e2fsck", "-p", "/dev/vda2"),
            )
            self.assertEqual(
                [entry.args[1] for entry in command.call_args_list],
                ["stop", "start", "restart"],
            )
        with (
            patch.object(
                incus, "state", return_value=incus.GuestStatus(True, unhealthy=True)
            ),
            patch.object(incus, "guest") as call,
        ):
            self.assertFalse(incus.repair_readonly("example-vm"))
            call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
