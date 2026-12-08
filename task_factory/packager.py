from __future__ import annotations

import json
from pathlib import Path

from task_factory.config import CLICK_URL
from task_factory.generator import TaskDraft
from task_factory.repo_profiler import RepositoryProfile


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def render_task_toml(profile: RepositoryProfile, draft: TaskDraft) -> str:
    tags = ["click", "feature-development", draft.axis]
    return f"""schema_version = "1.4"

[task]
name = {_toml_string(f"innodata-click/{draft.task_id}")}
version = "1.0.0"
authors = []
keywords = {json.dumps(tags)}

[metadata]
author_name = "CodeMentor AI"
difficulty = "medium"
category = "programming"
tags = {json.dumps(tags)}
repository = {_toml_string(profile.repository)}
base_commit = {_toml_string(profile.base_commit)}
license = {_toml_string(profile.license)}
variation_axis = {_toml_string(draft.axis)}

[verifier]
timeout_sec = 600.0
environment_mode = "separate"

[agent]
timeout_sec = 900.0

[environment]
build_timeout_sec = 1200.0
cpus = 2
memory_mb = 4096
storage_mb = 10240
gpus = 0
mcp_servers = []

[verifier.env]

[solution.env]
"""


def render_dockerfile(profile: RepositoryProfile) -> str:
    return f"""FROM python:3.12.8-slim@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \\
    PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1

RUN apt-get update \\
    && apt-get install -y --no-install-recommends ca-certificates git \\
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
RUN mkdir click \\
    && git -C click init \\
    && git -C click remote add origin {CLICK_URL} \\
    && git -C click fetch --depth=1 origin {profile.base_commit} \\
    && git -C click checkout --detach FETCH_HEAD \\
    && python -m pip install --no-cache-dir flit_core==3.12.0 pytest==8.3.5 \\
    && python -m pip install --no-cache-dir --no-build-isolation -e /workspace/click

WORKDIR /workspace/click
"""


def render_test_driver() -> str:
    return '''#!/usr/bin/env python3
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
    summary = re.search(r"(?m)^([\\d, a-z]+) in [\\d.]+s$", output)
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
        r"\\b(\\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)\\b",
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
            raise RuntimeError(f"Cannot apply candidate patch {patch_path}:\\n{checked.stdout}")
        applied = subprocess.run(
            ["git", "apply", str(patch_path)],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if applied.returncode:
            raise RuntimeError(f"Cannot apply candidate patch {patch_path}:\\n{applied.stdout}")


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
    print(f"\\n[{label}] {' '.join(command)}", flush=True)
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
    reward_path.write_text(f"{reward:.6f}\\n", encoding="utf-8")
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
'''


def render_test_shell() -> str:
    return """#!/bin/sh
set -eu
python3 /tests/run_tests.py
"""


def render_solve_shell() -> str:
    return """#!/bin/sh
set -eu
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
git apply --check "$script_dir/fix.patch"
git apply "$script_dir/fix.patch"
mkdir -p /logs/artifacts
cp "$script_dir/fix.patch" /logs/artifacts/solution.patch
"""


def write_task_package(
    output_root: Path,
    profile: RepositoryProfile,
    draft: TaskDraft,
) -> Path:
    task_dir = output_root / draft.task_id
    if task_dir.exists():
        raise FileExistsError(f"Task output already exists; refusing to overwrite: {task_dir}")
    environment_dir = task_dir / "environment"
    solution_dir = task_dir / "solution"
    tests_dir = task_dir / "tests"
    for directory in (environment_dir, solution_dir, tests_dir):
        directory.mkdir(parents=True, exist_ok=False)

    test_filename = f"test_feature_{draft.task_id}.py"
    feature_ids = [f"/tests/{test_id}" for test_id in draft.feature_test_ids]
    (task_dir / "task.toml").write_text(render_task_toml(profile, draft), encoding="utf-8")
    (task_dir / "instruction.md").write_text(draft.instruction.rstrip() + "\n", encoding="utf-8")
    (environment_dir / "Dockerfile").write_text(render_dockerfile(profile), encoding="utf-8")
    solution_patch = draft.solution_patch
    if not solution_patch.endswith("\n"):
        solution_patch += "\n"
    (solution_dir / "fix.patch").write_text(solution_patch, encoding="utf-8")
    (solution_dir / "solve.sh").write_text(render_solve_shell(), encoding="utf-8")
    (tests_dir / test_filename).write_text(draft.test_source.rstrip() + "\n", encoding="utf-8")
    (tests_dir / "fail_to_pass.json").write_text(
        json.dumps(feature_ids, indent=2) + "\n",
        encoding="utf-8",
    )
    (tests_dir / "pass_to_pass.json").write_text(
        json.dumps(profile.regression_test_ids, indent=2) + "\n",
        encoding="utf-8",
    )
    (tests_dir / "run_tests.py").write_text(render_test_driver(), encoding="utf-8")
    (tests_dir / "test.sh").write_text(render_test_shell(), encoding="utf-8")

    for script in (solution_dir / "solve.sh", tests_dir / "test.sh"):
        script.chmod(0o755)
    return task_dir
