"""Regression tests for the CI SLO collector and Grafana panel integration."""

import json
import tempfile
from urllib.error import HTTPError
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
            "updated_at": "2026-01-02T00:16:00Z",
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

    def test_api_retries_transient_errors(self) -> None:
        api = collect.API("https://example.com", {}, Path("."))
        error = HTTPError("https://example.com/jobs", 502, "Bad Gateway", None, None)
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b"[]"
        with (
            patch.object(collect, "urlopen", side_effect=[error, response]),
            patch.object(collect, "sleep") as pause,
        ):
            self.assertEqual(list(api.pages("jobs")), [])
        self.assertEqual(api.requests, 2)
        pause.assert_called_once_with(1)

    def test_old_runs_supply_baseline_without_fetching_jobs(self) -> None:
        api = Mock()
        start = collect.stamp("2026-01-02T00:00:00Z")
        runs = iter(
            [
                {
                    "id": 1,
                    "source": "push",
                    "ref": "main",
                    "status": "success",
                    "updated_at": "2026-01-01T22:00:00Z",
                },
                {
                    "id": 2,
                    "source": "merge_request_event",
                    "status": "success",
                    "updated_at": "2026-01-01T23:00:00Z",
                },
            ]
        )
        result = collect.summarize(
            api, "gitlab", runs, "runs/{run_id}/jobs", start, start + timedelta(days=1)
        )
        self.assertEqual(result["main_red_minutes"], {"all": 0})
        api.jobs.assert_not_called()

    def test_github_run_queries_use_disjoint_utc_days(self) -> None:
        api = Mock()
        api.pages.side_effect = [[{"id": 1}], [{"id": 2}]]
        start = collect.stamp("2026-01-02T00:00:00Z")
        end = start + timedelta(days=2)
        runs = list(collect.github_workflow_runs(api, "repos/example/ci", start, end))
        self.assertEqual(runs, [{"id": 1}, {"id": 2}])
        self.assertEqual(
            [call.kwargs["created"] for call in api.pages.call_args_list],
            [
                "2026-01-02T00:00:00+00:00..2026-01-02T23:59:59+00:00",
                "2026-01-03T00:00:00+00:00..2026-01-03T23:59:59+00:00",
            ],
        )

    def test_runner_names_resolve_to_their_pools(self) -> None:
        names = {
            "deb1": "fastpool",
            "preloop-execution-aws-gh-1": "execution-aws",
            "preloop-uniform-aws-execution-1": "execution-aws",
        }
        for name, pool in names.items():
            with self.subTest(name=name):
                self.assertEqual(collect.pool({"runner_name": name}, "github"), pool)

    def test_digest_and_queue_are_idempotent(self) -> None:
        report = {
            "day": "2026-01-02",
            "metrics": {
                "github": {
                    "wall_p95_seconds": {"all": 1801},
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
            self.assertEqual(len(digest["breaches"]), 1)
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
