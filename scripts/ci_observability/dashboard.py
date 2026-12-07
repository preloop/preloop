"""Add SLO panels to the existing provisioned fleet CI Grafana dashboard."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

PANELS = (
    ("PR/MR CI wall p50", "wall_p50_seconds", "s"),
    ("PR/MR CI wall p95", "wall_p95_seconds", "s"),
    ("Queue wait p95 by runner pool", "queue_p95_seconds", "s"),
    ("Retried jobs that recovered", "flake_ratio", "percentunit"),
    ("AWS CI cost per merge", "aws_cost_per_merge_usd", "currencyUSD"),
    ("Main red minutes per day", "main_red_minutes", "m"),
)


def extend(dashboard: dict[str, Any], datasource: str) -> dict[str, Any]:
    """Append a stable, replaceable SLO block to the dashboard."""
    retained = [p for p in dashboard["panels"] if p.get("id") not in range(9700, 9706)]
    top = max((p["gridPos"]["y"] + p["gridPos"]["h"] for p in retained), default=0)
    source = {"type": "prometheus", "uid": datasource}
    recent = "(time() - ci_slo_window_end_timestamp_seconds < 129600)"
    for index, (title, metric, unit) in enumerate(PANELS):
        targets = []
        for ref, suffix, legend in (("A", "", ""), ("B", "_target", " target")):
            targets.append(
                {
                    "refId": ref,
                    "expr": f"ci_slo_{metric}{suffix} and on() {recent}",
                    "legendFormat": "{{forge}} / {{pool}}" + legend,
                }
            )
        retained.append(
            {
                "id": 9700 + index,
                "title": title,
                "type": "timeseries",
                "datasource": source,
                "gridPos": {
                    "x": (index % 2) * 12,
                    "y": top + (index // 2) * 8,
                    "w": 12,
                    "h": 8,
                },
                "fieldConfig": {"defaults": {"unit": unit}},
                "targets": targets,
            }
        )
    return dict(dashboard, panels=retained)


def main() -> None:
    """Read the provisioned dashboard and write its amended JSON to stdout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dashboard", type=Path)
    parser.add_argument("--datasource", default="fleet-prom")
    args = parser.parse_args()
    print(
        json.dumps(
            extend(json.loads(args.dashboard.read_text()), args.datasource), indent=2
        )
    )


if __name__ == "__main__":
    main()
