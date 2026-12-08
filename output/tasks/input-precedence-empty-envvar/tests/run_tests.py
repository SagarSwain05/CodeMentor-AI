#!/usr/bin/env python3
"""Run Harbor feature/regression tests and write the benchmark reward."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path


TEST_ROOT = Path("/tests")
REPO_ROOT = Path.cwd()
PYTHON = sys.executable


def read_ids(name: str) -> list[str]:
    path = TEST_ROOT / name
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise RuntimeError(f"{path} must contain a JSON array of pytest node IDs.")
    return values


def pytest_summary(output: str) -> dict[str, int] | None:
    summary = re.search(r"(?m)^([\d, a-z]+) in [\d.]+s$", output)
    if summary is None:
        return None
    counts = {
        "passed": 0,
        "failed": 0,
        "error": 0,
        "errors": 0,
        "skipped": 0,
        "xfailed": 0,
        "xpassed": 0,
        "deselected": 0,
    }
    for count, status in re.findall(
        r"\b(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)\b",
        summary.group(1),
    ):
        counts[status] = counts.get(status, 0) + int(count)
    return counts


def apply_candidate_changes() -> None:
    patch_paths = [Path("/logs/artifacts/solution.patch")]
    mutant_path = Path("/mutations/mutant.patch")
    if mutant_path.is_file():
        patch_paths.append(mutant_path)
    for patch_path in patch_paths:
        if not patch_path.is_file():
            continue
        checked = subprocess.run(
            ["git", "apply", "--check", str(patch_path)],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if checked.returncode:
            raise RuntimeError(f"Cannot apply candidate patch {patch_path}:\n{checked.stdout}")
        applied = subprocess.run(
            ["git", "apply", str(patch_path)],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if applied.returncode:
            raise RuntimeError(f"Cannot apply candidate patch {patch_path}:\n{applied.stdout}")


def run_pytest(
    ids: list[str],
    label: str,
    minimum_count: int,
    *,
    allow_expected_skips: bool = False,
    expected_total: int | None = None,
) -> tuple[bool, bool]:
    if not ids:
        print(f"{label}: no test IDs configured", file=sys.stderr)
        return False, False
    command = [PYTHON, "-m", "pytest", "-q", "--tb=short", *ids]
    print(f"\n[{label}] {' '.join(command)}", flush=True)
    result = subprocess.run(
        command,
        cwd=REPO_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    print(result.stdout, end="", flush=True)
    counts = pytest_summary(result.stdout)
    print(f"{label} pytest counts: {counts or 'unparsed'}", flush=True)
    assertion_failure = counts is not None and counts["failed"] > 0
    acceptable_statuses = {"passed"}
    if allow_expected_skips:
        acceptable_statuses.update(("skipped", "xfailed"))
    passed = (
        result.returncode == 0
        and counts is not None
        and counts["passed"] >= minimum_count
        and (expected_total is None or sum(counts.values()) == expected_total)
        and not any(
            count
            for status, count in counts.items()
            if status not in acceptable_statuses
        )
    )
    return passed, assertion_failure


def main() -> int:
    regressions = read_ids("pass_to_pass.json")
    features = read_ids("fail_to_pass.json")
    apply_candidate_changes()
    regression_ok, _ = run_pytest(
        regressions,
        "regression",
        1,
        allow_expected_skips=True,
        expected_total=len(regressions),
    )
    feature_results = [
        run_pytest([test_id], "feature", 1) for test_id in features
    ]
    passed_features = sum(passed for passed, _ in feature_results)
    failed_features = sum(failed for _, failed in feature_results)
    error_features = len(feature_results) - passed_features - failed_features
    reward = 0.0 if not regression_ok else passed_features / len(features) if features else 0.0

    reward_path = Path("/logs/verifier/reward.txt")
    reward_path.parent.mkdir(parents=True, exist_ok=True)
    reward_path.write_text(f"{reward:.6f}\n", encoding="utf-8")
    print(f"Reward: {reward:.6f} ({passed_features}/{len(features)} feature tests; "
          f"regressions {'passed' if regression_ok else 'failed'})")
    print("TASK_FACTORY_RESULT=" + json.dumps({
        "regression_ok": regression_ok,
        "passed_features": passed_features,
        "failed_features": failed_features,
        "error_features": error_features,
        "feature_count": len(features),
        "reward": reward,
    }, sort_keys=True))
    return 0 if regression_ok and passed_features == len(features) else 1


if __name__ == "__main__":
    raise SystemExit(main())
