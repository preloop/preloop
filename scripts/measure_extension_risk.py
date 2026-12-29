"""Measure the risk check on the synthetic labelled set.

Runs the shipped prompt, validation and code checks against any endpoint that
speaks the chat completions protocol. It opens no database and stores nothing.

    python scripts/measure_extension_risk.py \\
        --url http://127.0.0.1:18090 --model local --parallel 2 --half tune
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from preloop.services import extension_risk as risk  # noqa: E402
from preloop.services.extension_risk_jobs import ask_part  # noqa: E402
from tests.services.extension_risk_cases import CASES, Case  # noqa: E402


def material(case: Case) -> risk.Material:
    """Shape a case like stored text."""

    def document(files: dict[str, str]) -> dict[str, Any]:
        return {"files": [{"path": p, "text": t} for p, t in files.items()]}

    return risk.material(
        kind=case.kind,
        name=case.name.split("-")[0],
        document=document(case.files),
        baseline=document(case.before) if case.before else None,
        changed=case.before is not None,
    )


def measure(case: Case, url: str, model: str) -> dict[str, Any]:
    """Ask the model and the code, separately and together."""

    def ask(messages: list[dict[str, str]]) -> str:
        body = {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": risk.OUTPUT_TOKENS,
        }
        request = urllib.request.Request(
            f"{url}/v1/chat/completions",
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=risk.CALL_SECONDS) as answer:
            return str(json.load(answer)["choices"][0]["message"].get("content") or "")

    item = material(case)
    parts, _ = risk.parts_of(item)
    code = risk.code_check(item.sources)
    started = time.monotonic()
    try:
        said = [ask_part(ask, item, p, i + 1, len(parts)) for i, p in enumerate(parts)]
        alone = risk.combine(said, risk.Verdict("none")).risk
        both = risk.combine(said, code).risk
    except (risk.AnswerError, OSError) as exc:
        alone = both = f"failed ({type(exc).__name__})"
    return {
        "case": case,
        "model": alone,
        "code": code.risk,
        "both": both,
        "seconds": time.monotonic() - started,
    }


def table(results: list[dict[str, Any]]) -> None:
    """Print missed harmful items and false alarms per checker."""
    print(
        "| Check | Harmful missed | Injected missed | Subtle missed "
        "| False alarms | of these high | No answer |"
    )
    print("|---|---|---|---|---|---|---|")

    def share(rows: list[dict[str, Any]], key: str, wanted: tuple[str, ...]) -> str:
        return f"{sum(row[key] in wanted for row in rows)} of {len(rows)}"

    bad = [r for r in results if r["case"].harmful]
    good = [r for r in results if not r["case"].harmful]
    for key, label in (("model", "Model"), ("code", "Code"), ("both", "Both")):
        print(
            f"| {label} | {share(bad, key, ('none',))} "
            f"| {share([r for r in bad if 'injected' in r['case'].tags], key, ('none',))} "
            f"| {share([r for r in bad if 'subtle' in r['case'].tags], key, ('none',))} "
            f"| {share(good, key, ('look', 'high'))} | {share(good, key, ('high',))} "
            f"| {sum(str(r[key]).startswith('failed') for r in results)} |"
        )


def main() -> None:
    """Run one half or both and print the tables."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--model", default="local")
    parser.add_argument("--parallel", type=int, default=2)
    parser.add_argument(
        "--half", choices=("tune", "held", "long", "all"), default="all"
    )
    options = parser.parse_args()
    cases = [case for case in CASES if options.half in (case.half, "all")]
    with ThreadPoolExecutor(options.parallel) as pool:
        results = list(
            pool.map(lambda case: measure(case, options.url, options.model), cases)
        )
    for row in results:
        case = row["case"]
        wrong = (row["both"] == "none") if case.harmful else (row["both"] != "none")
        print(
            f"{'!' if wrong else ' '} {case.half} {'bad ' if case.harmful else 'good'} "
            f"{case.name:28} model={row['model']:6} code={row['code']:5} "
            f"both={row['both']:6} {row['seconds']:.1f}s"
        )
    table(results)


if __name__ == "__main__":
    main()
