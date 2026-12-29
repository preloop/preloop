"""Regression tests for the CI SLO collector and Grafana panel integration."""

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.ci_observability import collect, dashboard


class CollectorTests(unittest.TestCase):
    def test_main_red_carries_across_midnight(self) -> None:
        start = collect.stamp("2026-01-02T00:00:00Z")
        end = start + timedelta(days=1)
        self.assertEqual(
            collect.main_red(
                [
                    (start - timedelta(hours=2), True),
                    (start + timedelta(minutes=19), False),
                ],
                start,
                end,
            ),
            19,
        )
        self.assertIsNone(
            collect.main_red([(start + timedelta(hours=1), False)], start, end)
        )

    def test_gitlab_retry_and_queue_use_distinct_denominators(self) -> None:
        api = Mock()
        api.jobs.return_value = [
            {
                "name": "check",
                "status": "failed",
                "started_at": "2026-01-02T00:08:00Z",
                "finished_at": "2026-01-02T00:10:00Z",
                "queued_duration": 120,
                "runner": {"description": "ci-aws-1"},
            },
            {
                "name": "check",
                "status": "success",
                "started_at": "2026-01-02T00:12:00Z",
                "finished_at": "2026-01-02T00:15:00Z",
                "queued_duration": 30,
                "runner": {"description": "ci-aws-1"},
            },
        ]
        run = {
            "id": 1,
            "source": "merge_request_event",
            "status": "success",
            "created_at": "2026-01-02T00:00:00Z",
        }
        start = collect.stamp(run["created_at"])
        metrics = collect.summarize(
            api,
            "gitlab",
            iter([run]),
            "runs/{run_id}/jobs",
            start,
            start + timedelta(days=1),
        )
        self.assertEqual(metrics["flake_ratio"], {"all": 1})
        self.assertEqual(metrics["wall_p95_seconds"], {"all": 900})
        self.assertEqual(metrics["queue_p95_seconds"], {"aws-spot": 120})
        self.assertEqual(metrics["queue_samples"], {"aws-spot": 2})

    def test_private_runner_classification_preserves_known_pools(self) -> None:
        labels = ["self-hosted", "preloop-ci"]
        for name, expected in (
            ("deb5", "fastpool"),
            ("ci-aws-1", "aws-spot"),
            ("preloop-uniform-example-1", "uniform"),
            ("example-ephemeral", "shared-private"),
        ):
            with self.subTest(name=name):
                job = {"runner_name": name, "labels": labels}
                self.assertEqual(collect.pool(job, "github"), expected)
        self.assertEqual(collect.pool({"labels": ["self-hosted"]}, "github"), "unknown")
        self.assertEqual(collect.pool({"labels": labels}, "gitlab"), "unknown")

    def test_queue_counts_only_valid_waits_and_never_alerts_on_volume(self) -> None:
        start = collect.stamp("2026-01-02T00:00:00Z")
        run = dict(
            id=1,
            created_at=start.isoformat(),
            event="pull_request",
            conclusion="success",
        )
        job = dict(
            name="test",
            started_at=(start + timedelta(seconds=30)).isoformat(),
            created_at=start.isoformat(),
            completed_at=(start + timedelta(minutes=2)).isoformat(),
            labels=["self-hosted", "preloop-ci"],
            conclusion="success",
        )
        api = Mock()
        api.jobs.return_value = [
            job,
            dict(job, created_at=None),
            dict(job, conclusion="cancelled"),
            dict(job, started_at=None),
            dict(job, created_at=job["completed_at"]),
            dict(job, labels=["ubuntu-24.04"], started_at=start.isoformat()),
        ]
        metrics = collect.summarize(
            api,
            "github",
            iter([run]),
            "runs/{run_id}/jobs",
            start,
            start + timedelta(days=1),
        )
        self.assertEqual(metrics["queue_samples"], {"hosted": 1, "shared-private": 1})
        self.assertEqual(
            metrics["queue_p95_seconds"], {"hosted": 0, "shared-private": 30}
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            report = {"day": "2026-01-02", "metrics": {"github": metrics}}
            collect.publish(report, path, path / "sample.prom", path)
            prom = (path / "sample.prom").read_text()
            self.assertIn(
                'ci_slo_queue_samples{forge="github",pool="shared-private"} 1', prom
            )
            self.assertNotIn("queue_samples_target", prom)
            digest = json.loads((path / "ci-slo-2026-01-02.json").read_text())
            self.assertEqual(
                digest["metrics"]["github"]["queue_samples"], metrics["queue_samples"]
            )
            self.assertEqual(digest["breaches"], [])

    def test_digest_and_queue_are_idempotent(self) -> None:
        report = {
            "day": "2026-01-02",
            "metrics": {
                "github": {
                    "wall_p95_seconds": {"all": 1801},
                    "queue_p95_seconds": {"uniform": 450},
                    "queue_samples": {"uniform": 4},
                    "main_red_minutes": {"all": None},
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            prom = path / "sample.prom"
            collect.publish(report, path, prom, path)
            collect.publish(report, path, prom, path)
            entry = path / "ci-slo-2026-01-02.txt"
            self.assertEqual(len(entry.read_text().splitlines()), 1)
            digest = json.loads((path / "ci-slo-2026-01-02.json").read_text())
            self.assertEqual(len(digest["breaches"]), 2)
            self.assertIn(
                "github/uniform queue_p95_seconds=450 (n=4)", digest["breaches"]
            )
            self.assertNotIn("ci_slo_main_red_minutes{", prom.read_text())

    def test_cost_uses_priced_hours_when_cost_explorer_is_unavailable(self) -> None:
        start = collect.stamp("2026-01-02T00:00:00Z")
        data = {
            "cost_explorer_filter": {"Tags": {"Key": "Workload", "Values": ["ci"]}},
            "ec2_usage": [{"instance_hours": 12, "usd_per_hour": 0.25}],
        }
        with patch.object(collect.subprocess, "run", side_effect=FileNotFoundError):
            cost, source = collect.cost_for_day(data, start, start + timedelta(days=1))
        self.assertEqual((cost, source), (3, "ec2-hours-times-price"))

    def test_dashboard_extension_is_idempotent(self) -> None:
        base = {"panels": [{"id": 1, "gridPos": {"y": 2, "h": 4}}]}
        result = dashboard.extend(base, "prom")
        self.assertEqual(result, dashboard.extend(result, "prom"))
        self.assertEqual(result["panels"][1]["gridPos"]["y"], 6)
        self.assertEqual(len(result["panels"]), 7)
