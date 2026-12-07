#!/usr/bin/env python3
"""Collect daily CI SLOs for two forges and publish Prometheus textfile metrics."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
from time import sleep
import tempfile
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

UTC = timezone.utc
TARGETS = {
    "wall_p50_seconds": 900,
    "wall_p95_seconds": 1800,
    "queue_p95_seconds": 300,
    "flake_ratio": 0.02,
    "aws_cost_per_merge_usd": 2,
    "main_red_minutes": 30,
}
FAILURES = {"failure", "failed", "timed_out"}


def stamp(value: str) -> datetime:
    """Parse a forge timestamp."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def write(path: Path, content: str, mode: int = 0o644) -> None:
    """Replace a file atomically, retaining normal textfile read permissions."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temp = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            temp.chmod(mode)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


class API:
    """Bound API reads and reuse completed job pages across daily windows."""

    def __init__(self, base: str, headers: dict[str, str], cache: Path) -> None:
        """Configure the forge endpoint, credentials and local cache."""
        self.base = base
        self.headers = headers
        self.cache = cache
        self.requests = 0

    def read(self, url: str) -> Any:
        """Retry transient forge errors within the shared request budget."""
        request = Request(url)
        for name, value in self.headers.items():
            request.add_unredirected_header(name, value)
        for attempt in range(3):
            self.requests += 1
            if self.requests > 900:
                raise RuntimeError("daily API request budget exhausted")
            try:
                with urlopen(request, timeout=20) as response:  # noqa: S310
                    return json.load(response)
            except HTTPError as exc:
                if exc.code not in {500, 502, 503, 504} or attempt == 2:
                    raise
            except (TimeoutError, URLError):
                if attempt == 2:
                    raise
            sleep(2**attempt)
        raise AssertionError("request attempts exhausted")

    def pages(
        self, path: str, key: str | None = None, **query: Any
    ) -> Iterator[dict[str, Any]]:
        """Yield pages and fail if the result may have been truncated."""
        for page in range(1, 21):
            url = (
                f"{self.base}/{path}?{urlencode(dict(query, page=page, per_page=100))}"
            )
            payload = self.read(url)
            if isinstance(payload, dict) and payload.get("total_count", 0) >= 1000:
                raise RuntimeError("GitHub result may be capped at 1,000 records")
            rows = payload[key] if key else payload
            yield from rows
            if len(rows) < 100:
                return
        raise RuntimeError("pagination limit exceeded")

    def jobs(
        self, run: dict[str, Any], provider: str, path: str
    ) -> list[dict[str, Any]]:
        """Read all job attempts for a terminal run and cache by revision."""
        revision = stamp(run["updated_at"]).strftime("%Y%m%d%H%M%S%f")
        cache = self.cache / f"{provider}-{int(run['id'])}-{revision}.json"
        if cache.exists():
            return json.loads(cache.read_text())
        if provider == "github":
            jobs = list(self.pages(path, "jobs", filter="all"))
        else:
            jobs = list(self.pages(path, include_retried="true"))
        write(cache, json.dumps(jobs), mode=0o600)
        return jobs


def github_workflow_runs(
    api: API, repo: str, start: datetime, end: datetime
) -> Iterator[dict[str, Any]]:
    """Read disjoint UTC-day buckets to stay below GitHub's search limit."""
    cursor = start
    while cursor < end:
        boundary = min(cursor + timedelta(days=1), end)
        inclusive_end = boundary - timedelta(seconds=1)
        yield from api.pages(
            f"{repo}/actions/workflows/ci.yml/runs",
            "workflow_runs",
            created=f"{cursor.isoformat()}..{inclusive_end.isoformat()}",
        )
        cursor = boundary


def pool(job: dict[str, Any], provider: str) -> str:
    """Map runner identity using the fleet's pool naming conventions."""
    runner = job.get("runner") or {}
    name = (
        job.get("runner_name") or runner.get("name") or runner.get("description") or ""
    )
    if (
        provider == "github"
        and any(
            tag.startswith(("ubuntu-", "windows-", "macos-"))
            for tag in job.get("labels", [])
        )
        and "self-hosted" not in job.get("labels", [])
    ):
        return "hosted"
    if re.search(r"aws.*spot|spot.*aws|^ci-aws-", name, re.I):
        return "aws-spot"
    if re.match(r"^deb\d+$", name) or "fastpool" in name:
        return "fastpool"
    if name.startswith(("preloop-execution-aws", "preloop-uniform-aws-execution-")):
        return "execution-aws"
    if name.startswith("preloop-execution-01") or name == "execution-host-test-pool":
        return "execution-01"
    return "unknown"


def percentile(values: list[float], quantile: float) -> float | None:
    """Return a nearest-rank percentile, with no estimate for an empty sample."""
    return sorted(values)[math.ceil(len(values) * quantile) - 1] if values else None


def main_red(
    observations: list[tuple[datetime, bool]], start: datetime, end: datetime
) -> float | None:
    """Integrate observed main failure state across UTC day boundaries."""
    cursor = start
    red = None
    seconds = 0.0
    for at, failed in sorted(observations):
        if at <= start:
            red = failed
            continue
        if at >= end:
            break
        if red is None:
            return None
        if red:
            seconds += (at - cursor).total_seconds()
        cursor, red = at, failed
    if red is None:
        return None
    return (seconds + ((end - cursor).total_seconds() if red else 0)) / 60


def summarize(
    api: API,
    provider: str,
    runs: Iterator[dict[str, Any]],
    job_path: str,
    start: datetime,
    end: datetime,
) -> dict[str, dict[str, float | None]]:
    """Reduce completed workflow runs, retries and per-pool queue samples."""
    walls: list[float] = []
    queues: dict[str, list[float]] = defaultdict(list)
    observations = []
    eligible = flakes = 0
    for run in runs:
        result = run.get("conclusion") if provider == "github" else run["status"]
        if result not in FAILURES | {"success"}:
            continue
        pr = (run.get("event") or run.get("source")) in {
            "pull_request",
            "merge_request_event",
        }
        main = (run.get("event") or run.get("source")) == "push" and (
            run.get("head_branch") or run.get("ref")
        ) == "main"
        if not (pr or main):
            continue
        updated_at = stamp(run["updated_at"])
        if updated_at < start:
            if main:
                observations.append((updated_at, result in FAILURES))
            continue
        jobs = api.jobs(run, provider, job_path.format(run_id=int(run["id"])))
        attempts: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
        finished = []
        for job in jobs:
            status = job.get("conclusion") or job.get("status")
            completed = job.get("completed_at") or job.get("finished_at")
            if (
                not completed
                or not job.get("started_at")
                or status not in (FAILURES | {"success"})
            ):
                continue
            at = stamp(completed)
            finished.append(at)
            attempts[job["name"]].append((at, status))
            if start <= at < end:
                if provider == "gitlab":
                    wait = job.get("queued_duration")
                elif job.get("created_at"):
                    wait = (
                        stamp(job["started_at"]) - stamp(job["created_at"])
                    ).total_seconds()
                else:
                    wait = None
                if wait is not None and wait >= 0:
                    queues[pool(job, provider)].append(wait)
        if not finished:
            continue
        at = max(finished)
        if main:
            observations.append((at, result in FAILURES))
        if pr and start <= at < end:
            walls.append((at - stamp(run["created_at"])).total_seconds())
            for history in attempts.values():
                history.sort()
                eligible += 1
                flakes += history[-1][1] == "success" and any(
                    status in FAILURES for _, status in history[:-1]
                )
    return {
        "wall_p50_seconds": {"all": percentile(walls, 0.50)},
        "wall_p95_seconds": {"all": percentile(walls, 0.95)},
        "queue_p95_seconds": {
            name: percentile(waits, 0.95) for name, waits in sorted(queues.items())
        },
        "flake_ratio": {"all": flakes / eligible if eligible else None},
        "main_red_minutes": {"all": main_red(observations, start, end)},
    }


def merges(rows: Iterator[dict[str, Any]], start: datetime, end: datetime) -> int:
    """Count merges by merge timestamp across updated-descending pages."""
    total = 0
    for row in rows:
        if stamp(row["updated_at"]) < start:
            break
        merged = row.get("merged_at")
        total += bool(merged and start <= stamp(merged) < end)
    return total


def cost_for_day(
    data: dict[str, Any], start: datetime, end: datetime
) -> tuple[float | None, str | None]:
    """Get isolated Cost Explorer spend, with a priced-hours fallback."""
    cost = data.get("aws_usd")
    source = "cost-explorer" if cost is not None else None
    if cost is None and data.get("cost_explorer_filter"):
        try:
            response = subprocess.run(
                [
                    "aws",
                    "ce",
                    "get-cost-and-usage",
                    "--profile",
                    os.environ.get("CI_AWS_PROFILE", "default"),
                    "--time-period",
                    f"Start={start.date()},End={end.date()}",
                    "--granularity",
                    "DAILY",
                    "--metrics",
                    "UnblendedCost",
                    "--filter",
                    json.dumps(data["cost_explorer_filter"]),
                    "--output",
                    "json",
                    "--no-cli-pager",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
        except (
            FileNotFoundError,
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
        ):
            pass
        else:
            periods = json.loads(response.stdout)["ResultsByTime"]
            for period in periods:
                item = period["Total"]["UnblendedCost"]
                if item["Unit"] != "USD":
                    raise ValueError("unexpected AWS currency")
                cost = float(item["Amount"])
                source = (
                    "cost-explorer-estimated"
                    if period["Estimated"]
                    else "cost-explorer"
                )
    if cost is None and "ec2_usage" in data:
        if any(
            row["instance_hours"] < 0 or row["usd_per_hour"] < 0
            for row in data["ec2_usage"]
        ):
            raise ValueError("invalid EC2 hours or price")
        cost = sum(
            row["instance_hours"] * row["usd_per_hour"] for row in data["ec2_usage"]
        )
        source = "ec2-hours-times-price"
    if cost is not None and (not math.isfinite(cost) or cost < 0):
        raise ValueError("invalid AWS cost")
    return cost, source


def collect(
    start: datetime, end: datetime, cache: Path, spend: dict[str, Any]
) -> dict[str, Any]:
    """Fetch scoped forge data and attach cost with explicit provenance."""
    github = API(
        "https://api.github.com",
        {"Authorization": f"Bearer {os.environ['CI_GITHUB_TOKEN']}"},
        cache,
    )
    public = API(github.base, {}, cache)
    gitlab = API(
        os.environ["CI_GITLAB_API"],
        {"PRIVATE-TOKEN": os.environ["CI_GITLAB_TOKEN"]},
        cache,
    )
    repo = f"repos/{os.environ['CI_GITHUB_REPO']}"
    project = "projects/" + quote(os.environ["CI_GITLAB_PROJECT"], safe="")
    lookback = start - timedelta(days=7)
    results = {
        "github": summarize(
            github,
            "github",
            github_workflow_runs(github, repo, lookback, end),
            f"{repo}/actions/runs/{{run_id}}/jobs",
            start,
            end,
        ),
        "gitlab": summarize(
            gitlab,
            "gitlab",
            gitlab.pages(f"{project}/pipelines", updated_after=lookback.isoformat()),
            f"{project}/pipelines/{{run_id}}/jobs",
            start,
            end,
        ),
    }
    counts = {
        "github": merges(
            public.pages(
                f"{repo}/pulls", state="closed", sort="updated", direction="desc"
            ),
            start,
            end,
        ),
        "gitlab": merges(
            gitlab.pages(
                f"{project}/merge_requests",
                state="merged",
                updated_after=start.isoformat(),
                order_by="updated_at",
                sort="desc",
            ),
            start,
            end,
        ),
    }
    cost_sources = {}
    aws_spend = {}
    for forge, metrics in results.items():
        cost, source = cost_for_day(spend.get(forge, {}), start, end)
        aws_spend[forge] = cost
        if source is not None:
            cost_sources[forge] = source
        metrics["aws_cost_per_merge_usd"] = {
            "all": cost / counts[forge] if cost is not None and counts[forge] else None
        }
    return {
        "day": start.date().isoformat(),
        "metrics": results,
        "merges": counts,
        "aws_cost_source": cost_sources,
        "aws_spend_usd": aws_spend,
    }


def publish(report: dict[str, Any], output: Path, prom: Path, queue: Path) -> None:
    """Publish a dated digest, fleet gauges and one queue item per breached day."""
    day = date.fromisoformat(report["day"])
    timestamp = datetime.combine(day + timedelta(days=1), time(), UTC).timestamp()
    lines = [f"ci_slo_window_end_timestamp_seconds {timestamp:.0f}"]
    for forge, amount in report.get("aws_spend_usd", {}).items():
        if amount is not None:
            lines.append(f'ci_slo_aws_spend_usd{{forge="{forge}"}} {amount}')
    breaches = []
    for forge, metrics in report["metrics"].items():
        for metric, pools in metrics.items():
            for name, value in pools.items():
                label = f'{{forge="{forge}",pool="{name}"}}'
                lines.append(f"ci_slo_{metric}_target{label} {TARGETS[metric]}")
                if value is not None:
                    lines.append(f"ci_slo_{metric}{label} {value}")
                    if value > TARGETS[metric]:
                        breaches.append(f"{forge}/{name} {metric}={value:.3g}")
    digest = output / f"ci-slo-{day.isoformat()}.json"
    write(digest, json.dumps(dict(report, breaches=breaches), indent=2) + "\n")
    write(prom, "\n".join(lines) + "\n")
    entry = queue / f"ci-slo-{day.isoformat()}.txt"
    if breaches:
        write(
            entry,
            f"CI SLO {day}: " + ", ".join(breaches) + f" ({digest.name})\n",
        )
    else:
        entry.unlink(missing_ok=True)


def main() -> None:
    """Run the previous complete UTC day's collection."""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cache", "digest", "prom", "queue", "spend"):
        parser.add_argument(f"--{name}", type=Path, required=name != "spend")
    args = parser.parse_args()
    end = datetime.combine(datetime.now(UTC).date(), time(), UTC)
    start = end - timedelta(days=1)
    spend = json.loads(args.spend.read_text()) if args.spend else {}
    report = collect(start, end, args.cache, spend.get(start.date().isoformat(), {}))
    publish(report, args.digest, args.prom, args.queue)
    for path in args.cache.glob("*-*-*.json"):
        if path.stat().st_mtime < (start - timedelta(days=8)).timestamp():
            path.unlink()


if __name__ == "__main__":
    main()
