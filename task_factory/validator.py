from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from task_factory.generator import TaskDraft
from task_factory.repo_profiler import RepositoryProfile


class ValidationError(RuntimeError):
    pass


class HarborValidationError(ValidationError):
    pass


@dataclass
class ValidationReport:
    task_id: str
    baseline_tests_passed: bool = False
    feature_tests_fail_on_baseline: bool = False
    oracle_tests_passed: bool = False
    mutations_killed: int = 0
    mutations_total: int = 0
    harbor_nop_reward: float | None = None
    harbor_oracle_reward: float | None = None
    commands: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if check and result.returncode:
        raise ValidationError(f"Command failed ({result.returncode}): {' '.join(args)}\n{result.stdout}")
    return result


def _static_quality_gate(worktree: Path, patch: str) -> None:
    changed = re.findall(r"^\+\+\+ b/(.+\.py)$", patch, re.M)
    if not changed:
        raise ValidationError("The reference patch does not change any Python source files.")
    for relative in changed:
        source = worktree / relative
        if not source.is_file():
            raise ValidationError(f"Patched source file is missing: {relative}")
        compile(source.read_text(encoding="utf-8"), str(source), "exec")
        try:
            from codementor.services.linter_service import check_errors
            from codementor.services.security_service import check_security
        except ImportError as exc:
            raise ValidationError(f"CodeMentor static-analysis services are unavailable: {exc}") from exc
        code = source.read_text(encoding="utf-8")
        syntax_issues = check_errors(code, "python", filename=relative, allow_native=False)
        if any(issue.get("severity") == "error" for issue in syntax_issues):
            raise ValidationError(f"CodeMentor syntax analysis rejected {relative}: {syntax_issues}")
        security_issues = check_security(code, "python")
        serious = [
            issue for issue in security_issues
            if str(issue.get("severity", "")).lower() in {"high", "critical", "error"}
        ]
        if serious:
            raise ValidationError(f"CodeMentor security analysis rejected {relative}: {serious}")


def _docker_run(
    image: str,
    test_dir: Path,
    *,
    solution_dir: Path | None = None,
    mutant_patch: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [
        "docker", "run", "--rm",
        "--user=0:0",
        "--network=none",
        "--cpus=1",
        "--memory=2048m",
        "--pids-limit=256",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "--tmpfs", "/logs:rw,noexec,nosuid,size=8m,mode=1777",
        "--mount", f"type=bind,source={test_dir.resolve()},target=/tests,readonly",
    ]
    if solution_dir:
        command.extend([
            "--mount", f"type=bind,source={solution_dir.resolve()},target=/solution,readonly",
        ])
    if mutant_patch:
        command.extend([
            "--mount", f"type=bind,source={mutant_patch.parent.resolve()},target=/mutations,readonly",
        ])
    command.append(image)
    if solution_dir:
        script = (
            "mkdir -p /logs/artifacts"
            " && cp /solution/fix.patch /logs/artifacts/solution.patch"
            " && python /tests/run_tests.py"
        )
        command.extend(["/bin/sh", "-c", script])
    else:
        command.extend(["python", "/tests/run_tests.py"])
    return subprocess.run(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=1200,
    )


def _task_result(output: str) -> dict[str, Any]:
    for line in reversed(output.splitlines()):
        if line.startswith("TASK_FACTORY_RESULT="):
            try:
                result = json.loads(line.removeprefix("TASK_FACTORY_RESULT="))
            except json.JSONDecodeError as exc:
                raise ValidationError(f"Malformed local test summary: {exc}") from exc
            if isinstance(result, dict):
                return result
    raise ValidationError("Isolated test run did not emit its structured result.")


def _record_result(report: ValidationReport, name: str, result: subprocess.CompletedProcess[str], started: float) -> None:
    report.commands.append(
        {
            "name": name,
            "returncode": result.returncode,
            "duration_seconds": round(time.monotonic() - started, 3),
            "output": result.stdout[-8000:],
        }
    )


def validate_local(
    repo_root: Path,
    package_dir: Path,
    profile: RepositoryProfile,
    draft: TaskDraft,
    work_root: Path,
) -> ValidationReport:
    report = ValidationReport(task_id=draft.task_id)
    image = f"taskfactory-{draft.task_id}-{uuid.uuid4().hex[:12]}"
    oracle_dir = work_root / f"{draft.task_id}-oracle"
    oracle_ready = False
    test_dir = package_dir / "tests"
    solution_dir = package_dir / "solution"
    try:
        build_start = time.monotonic()
        build = subprocess.run(
            [
                "docker", "build",
                "--tag", image,
                "--file", str(package_dir / "environment" / "Dockerfile"),
                str(package_dir),
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=1800,
        )
        _record_result(report, "build-validation-image", build, build_start)
        if build.returncode:
            raise ValidationError(f"Could not build the isolated task image:\n{build.stdout}")

        baseline_start = time.monotonic()
        baseline = _docker_run(image, test_dir)
        _record_result(report, "baseline-nop-tests", baseline, baseline_start)
        baseline_summary = _task_result(baseline.stdout)
        report.baseline_tests_passed = baseline_summary.get("regression_ok") is True
        report.feature_tests_fail_on_baseline = (
            baseline_summary.get("regression_ok") is True
            and baseline_summary.get("passed_features") == 0
            and baseline_summary.get("failed_features") == len(draft.feature_test_ids)
            and baseline_summary.get("error_features") == 0
            and baseline_summary.get("feature_count") == len(draft.feature_test_ids)
            and baseline.returncode != 0
        )
        if not report.feature_tests_fail_on_baseline:
            diagnostic_lines = [
                line
                for line in baseline.stdout.splitlines()
                if not line.startswith("[regression] ")
            ]
            raise ValidationError(
                "Baseline must pass all regressions while every feature test fails. "
                f"Structured result: {baseline_summary}\n"
                + "\n".join(diagnostic_lines[-80:])
            )

        work_root.mkdir(parents=True, exist_ok=True)
        _run(
            ["git", "worktree", "add", "--detach", str(oracle_dir), profile.base_commit],
            cwd=repo_root,
            env=os.environ.copy(),
            check=True,
        )
        oracle_ready = True
        _run(["git", "apply", "--check", str(solution_dir / "fix.patch")], cwd=oracle_dir, env=os.environ.copy(), check=True)
        _run(["git", "apply", str(solution_dir / "fix.patch")], cwd=oracle_dir, env=os.environ.copy(), check=True)
        _static_quality_gate(oracle_dir, draft.solution_patch)
        oracle_start = time.monotonic()
        oracle = _docker_run(image, test_dir, solution_dir=solution_dir)
        _record_result(report, "oracle-tests", oracle, oracle_start)
        oracle_summary = _task_result(oracle.stdout)
        report.oracle_tests_passed = (
            oracle.returncode == 0
            and oracle_summary.get("regression_ok") is True
            and oracle_summary.get("passed_features") == len(draft.feature_test_ids)
            and oracle_summary.get("error_features") == 0
            and oracle_summary.get("feature_count") == len(draft.feature_test_ids)
            and oracle_summary.get("reward") == 1
        )
        if not report.oracle_tests_passed:
            raise ValidationError(f"Oracle implementation failed tests:\n{oracle.stdout}")

        report.mutations_total = len(draft.mutants)
        mutation_results = []
        for index, mutant in enumerate(draft.mutants):
            with tempfile.TemporaryDirectory(prefix=f"taskfactory-{draft.task_id}-mutant-") as mutation_dir:
                mutation_path = Path(mutation_dir) / "mutant.patch"
                mutation_path.write_text(mutant["patch"], encoding="utf-8")
                Path(mutation_dir).chmod(0o755)
                mutation_path.chmod(0o644)
                mutation_start = time.monotonic()
                mutated = _docker_run(
                    image,
                    test_dir,
                    solution_dir=solution_dir,
                    mutant_patch=mutation_path,
                )
                _record_result(report, f"mutation-{index + 1}", mutated, mutation_start)
                summary = _task_result(mutated.stdout)
                mutation_results.append(
                    {
                        "name": mutant["name"],
                        "returncode": mutated.returncode,
                        "summary": summary,
                    }
                )
                killed = (
                    summary.get("regression_ok") is True
                    and summary.get("feature_count") == len(draft.feature_test_ids)
                    and summary.get("failed_features", 0) > 0
                    and summary.get("error_features") == 0
                    and mutated.returncode != 0
                )
                if killed:
                    report.mutations_killed += 1
        if report.mutations_killed != report.mutations_total:
            raise ValidationError(
                f"Mutation gate killed {report.mutations_killed}/{report.mutations_total} "
                f"mutants. Results: {mutation_results}"
            )
        return report
    finally:
        if oracle_ready:
            _run(
                ["git", "worktree", "remove", "--force", str(oracle_dir)],
                cwd=repo_root,
                env=os.environ.copy(),
                check=True,
            )
        subprocess.run(
            ["docker", "image", "rm", "--force", image],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )


def _find_rewards(output_dir: Path, stdout: str) -> list[float]:
    rewards: list[float] = []
    for path in output_dir.rglob("reward.txt") if output_dir.exists() else ():
        try:
            rewards.append(float(path.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            continue
    for path in output_dir.rglob("*.json") if output_dir.exists() else ():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rewards.extend(_rewards_from_json(data))
    if not rewards:
        rewards.extend(float(value) for value in re.findall(r"\breward\s*[:=]\s*([01](?:\.\d+)?)", stdout, re.I))
    return rewards


def _rewards_from_json(value: Any) -> list[float]:
    found: list[float] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() == "reward" and isinstance(item, (int, float)):
                found.append(float(item))
            else:
                found.extend(_rewards_from_json(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_rewards_from_json(item))
    return found


def validate_with_harbor(
    task_dir: Path,
    output_root: Path,
    *,
    harbor_executable: str = "harbor",
) -> tuple[float, float, list[dict[str, Any]]]:
    if shutil.which(harbor_executable) is None:
        raise HarborValidationError(
            "Harbor CLI is required for end-to-end validation. Install harbor==0.25.* "
            "and ensure the harbor command is on PATH."
        )
    results = []
    rewards: dict[str, float] = {}
    for agent, expected in (("nop", 0.0), ("oracle", 1.0)):
        run_output = output_root / task_dir.name / agent / uuid.uuid4().hex
        run_output.mkdir(parents=True, exist_ok=False)
        command = [
            harbor_executable,
            "run",
            "-p",
            str(task_dir),
            "-a",
            agent,
            "-k",
            "1",
            "-o",
            str(run_output),
            "--no-delete",
            "-y",
        ]
        started = time.monotonic()
        result = subprocess.run(
            command,
            cwd=task_dir.parent,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        found = _find_rewards(run_output, result.stdout)
        entry = {
            "agent": agent,
            "command": command,
            "returncode": result.returncode,
            "duration_seconds": round(time.monotonic() - started, 3),
            "output": result.stdout[-12000:],
            "rewards": found,
            "expected_reward": expected,
        }
        results.append(entry)
        if result.returncode:
            raise HarborValidationError(f"Harbor {agent} pass failed:\n{result.stdout}")
        if not found:
            raise HarborValidationError(
                f"Could not find a Harbor reward for the {agent} pass; see its output directory {run_output}."
            )
        if any(reward != expected for reward in found):
            raise HarborValidationError(
                f"Harbor {agent} reward must be {expected}, received {found}."
            )
        rewards[agent] = found[-1]
    return rewards["nop"], rewards["oracle"], results
