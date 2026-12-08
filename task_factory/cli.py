from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from task_factory.config import DEFAULT_BASE_COMMIT, CLICK_REPOSITORY, TASK_AXES, validate_commit, validate_repository
from task_factory.generator import GenerationError, generate_ideas, synthesize_task
from task_factory.packager import write_task_package
from task_factory.repo_profiler import (
    RepositoryError,
    build_profile,
    clone_at_commit,
    create_test_environment,
)
from task_factory.validator import (
    HarborValidationError,
    ValidationError,
    validate_local,
    validate_with_harbor,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m task_factory",
        description="Generate distinct, validated Harbor feature tasks from an approved upstream repository.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="generate and validate five Click feature tasks")
    run.add_argument("--repo", default=CLICK_REPOSITORY, help="approved upstream repository (default: pallets/click)")
    run.add_argument("--commit", default=DEFAULT_BASE_COMMIT, help="full 40-character starting commit")
    run.add_argument("--count", type=int, default=5, help="the current strategy requires exactly five tasks")
    run.add_argument(
        "--axis",
        choices=TASK_AXES,
        help="generate one selected variation axis, preserving previously generated packages",
    )
    run.add_argument(
        "--allow-existing-axis",
        action="store_true",
        help="allow another task for an axis that already has a validated package",
    )
    run.add_argument("--output", type=Path, default=Path("output/tasks"), help="task package output directory")
    run.add_argument(
        "--harbor-output",
        type=Path,
        default=Path("validation/harbor"),
        help="directory for Harbor nop/oracle run artifacts",
    )
    run.add_argument(
        "--skip-harbor",
        action="store_true",
        help="skip Harbor execution (packages are then not marked end-to-end validated)",
    )
    run.add_argument(
        "--local-only",
        action="store_true",
        help="use Ollama only and prevent cloud provider fallback",
    )
    return parser


def _validate_args(args: argparse.Namespace) -> None:
    validate_repository(args.repo)
    validate_commit(args.commit)
    if args.allow_existing_axis and args.axis is None:
        raise ValueError("--allow-existing-axis requires --axis.")
    if args.allow_existing_axis and args.count != 1:
        raise ValueError("--allow-existing-axis requires --count 1.")
    if args.axis is None and args.count != len(TASK_AXES):
        raise ValueError(f"This strategy requires exactly {len(TASK_AXES)} tasks (one per variation axis).")
    if args.axis is not None and args.count not in (1, len(TASK_AXES)):
        raise ValueError("--count must be 1 or 5 when generating a single variation axis.")
    if shutil.which("docker") is None:
        raise ValidationError("Docker CLI is required for isolated task validation.")
    if not args.skip_harbor and shutil.which("harbor") is None:
        raise ValidationError(
            'Harbor CLI is required. Install it with `pip install "harbor==0.25.*"` '
            "or explicitly pass --skip-harbor to create locally validated packages only."
        )


def _write_report(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_validation_report(
    path: Path,
    reports: list[dict],
    *,
    complete: bool,
    local_only: bool,
) -> None:
    status = "COMPLETE" if complete else "IN PROGRESS"
    model = next(
        (report["model"] for report in reports if isinstance(report.get("model"), str)),
        os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b"),
    )
    ollama_deadline = next(
        (
            str(report["model_request_deadline_seconds"])
            for report in reports
            if isinstance(report.get("model_request_deadline_seconds"), (str, int))
        ),
        os.environ.get("OLLAMA_REQUEST_DEADLINE", "300"),
    )
    repository = reports[0]["repository"] if reports else CLICK_REPOSITORY
    base_commit = reports[0]["base_commit"] if reports else DEFAULT_BASE_COMMIT
    generation_methods = {report.get("generation_method") for report in reports}
    if generation_methods == {"hand-authored after local-model output failed validation"}:
        model_description = (
            f"Ollama `{model}` was attempted, but its candidates were rejected; "
            "accepted packages were hand-authored."
        )
    elif local_only:
        model_description = f"Ollama `{model}` (cloud providers disabled for this run)."
    else:
        model_description = (
            "CodeMentor AI provider failover (provider/model details depend on runtime configuration)."
        )
    lines = [
        "# Coding Task Factory Validation",
        "",
        f"**Status:** {status}",
        "",
        f"**Repository baseline:** `{repository}` at `{base_commit}`",
        "",
        f"**Model:** {model_description}",
        "",
        "**Tools:** CodeMentor provider failover, BM25 RAG, syntax/security analyzers, "
        "Git, Python, pytest 8.3.5, Docker, Harbor 0.25.x.",
        "",
        "| Axis | Task | Base commit | nop | oracle | Mutations | Local validation (s) | Harbor runs (s) |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for report in reports:
        harbor = report["harbor_validation"]
        local_seconds = sum(
            command["duration_seconds"]
            for command in report["local_validation"]["commands"]
        )
        harbor_seconds = sum(
            result.get("duration_seconds", 0.0) for result in harbor["runs"]
        )
        lines.append(
            f"| {report['variation_axis']} | `{report['task_id']}` | "
            f"`{report['base_commit']}` | {harbor['nop_reward']} | "
            f"{harbor['oracle_reward']} | "
            f"{report['local_validation']['mutations_killed']}/"
            f"{report['local_validation']['mutations_total']} | "
            f"{local_seconds:.1f} | {harbor_seconds:.1f} |"
        )
    if not reports:
        lines.append("| — | No packages validated | — | — | — | — | — | — |")
    lines.extend(
        [
            "",
            (
                "The Ollama-only type-validation attempt exhausted three sequential "
                "generation attempts without an acceptable candidate; all five packages "
                "were hand-authored and independently validated."
                if generation_methods == {"hand-authored after local-model output failed validation"}
                else (
                    "Tasks are synthesized and validated sequentially. Each task allows up to "
                    "three generation/repair attempts; successful packages and evidence are "
                    "written immediately."
                )
            ),
            "",
            (
                f"The local Ollama request deadline is {ollama_deadline} seconds; "
                "cloud API keys are not used and Ollama-only mode does not fall back "
                "to cloud providers."
                if local_only
                else "Provider requests use CodeMentor AI's configured provider failover."
            ),
            "Harbor acceptance requires `nop=0.0` and `oracle=1.0` for every task.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def _generate(args: argparse.Namespace) -> int:
    _validate_args(args)
    if args.local_only:
        os.environ["DISABLE_OLLAMA"] = "0"
        for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
            os.environ[key] = ""
    output_root = args.output.resolve()
    harbor_output = args.harbor_output.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    evidence_dir = output_root / "validation_evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    validation_reports: list[dict] = []
    for report_path in sorted(evidence_dir.glob("*.json")):
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError(f"Cannot load prior evidence {report_path}: {exc}") from exc
        if (
            not isinstance(report, dict)
            or report.get("repository") != args.repo
            or report.get("base_commit") != args.commit
            or report.get("variation_axis") not in TASK_AXES
            or not isinstance(report.get("task_id"), str)
        ):
            raise ValidationError(
                f"Prior evidence does not match {args.repo}@{args.commit}: {report_path}"
            )
        validation_reports.append(report)
    completed = {report["task_id"] for report in validation_reports}
    completed_axes = {report["variation_axis"] for report in validation_reports}
    if len(completed) != len(validation_reports):
        raise ValidationError("Prior evidence contains duplicate task IDs.")
    if (
        len(completed_axes) != len(validation_reports)
        and not args.allow_existing_axis
    ):
        raise ValidationError("Prior evidence contains duplicate variation axes.")
    if args.axis and args.axis in completed_axes and not args.allow_existing_axis:
        raise ValidationError(f"Variation axis {args.axis!r} already has a validated package.")
    if completed_axes == set(TASK_AXES) and not args.allow_existing_axis:
        _write_validation_report(
            output_root / "validation_report.md",
            validation_reports,
            complete=True,
            local_only=args.local_only,
        )
        print(f"All {len(TASK_AXES)} task packages are already validated in {output_root}")
        return 0

    with tempfile.TemporaryDirectory(prefix="click-task-factory-") as temporary:
        workspace = Path(temporary)
        repo_root = clone_at_commit(
            validate_repository(args.repo),
            args.commit,
            workspace / "click",
        )
        python = create_test_environment(repo_root, workspace / "python-env")
        source_root = repo_root / "src" / "click"
        profile = build_profile(
            validate_repository(args.repo),
            repo_root,
            args.commit,
            python,
            source_root,
        )
        axes_to_generate = (
            (args.axis,)
            if args.axis
            else tuple(axis for axis in TASK_AXES if axis not in completed_axes)
        )
        ideas = generate_ideas(profile, axes=axes_to_generate)
        if not ideas:
            raise GenerationError("No uncompleted variation axes remain.")
        task_count = len(ideas)

        worktrees = workspace / "validation-worktrees"
        stage_root = workspace / "staging"
        stage_root.mkdir()
        initial_completed_count = len(completed)

        for index, idea in enumerate(ideas, start=1):
            feedback = ""
            accepted = False
            for attempt in range(1, 4):
                print(
                    f"[{index}/{task_count}] Synthesizing {idea['axis']} "
                    f"(attempt {attempt}/3)...",
                    flush=True,
                )
                package_dir: Path | None = None
                try:
                    draft = synthesize_task(
                        idea,
                        profile,
                        repo_root,
                        repair_feedback=feedback,
                    )
                    if draft.task_id in completed or (output_root / draft.task_id).exists():
                        raise GenerationError(f"Task id is duplicated or already exists: {draft.task_id}")
                    package_dir = write_task_package(stage_root, profile, draft)
                    local_report = validate_local(
                        repo_root,
                        package_dir,
                        profile,
                        draft,
                        worktrees,
                    )
                    harbor_runs = []
                    if args.skip_harbor:
                        harbor_status = "skipped"
                        nop_reward = oracle_reward = None
                    else:
                        nop_reward, oracle_reward, harbor_runs = validate_with_harbor(
                            package_dir,
                            harbor_output,
                        )
                        harbor_status = "passed"

                    report = {
                        "task_id": draft.task_id,
                        "title": draft.title,
                        "repository": profile.repository,
                        "base_commit": profile.base_commit,
                        "variation_axis": draft.axis,
                        "generation_attempts": attempt,
                        "local_validation": local_report.to_dict(),
                        "harbor_validation": {
                            "status": harbor_status,
                            "nop_reward": nop_reward,
                            "oracle_reward": oracle_reward,
                            "runs": harbor_runs,
                        },
                    }
                    final_dir = output_root / draft.task_id
                    shutil.move(str(package_dir), str(final_dir))
                    _write_report(evidence_dir / f"{draft.task_id}.json", report)
                    completed.add(draft.task_id)
                    validation_reports.append(report)
                    _write_validation_report(
                        output_root / "validation_report.md",
                        validation_reports,
                        complete=set(report["variation_axis"] for report in validation_reports)
                        == set(TASK_AXES),
                        local_only=args.local_only,
                    )
                    print(
                        f"  validated {draft.task_id}: mutations "
                        f"{local_report.mutations_killed}/{local_report.mutations_total}; "
                        f"Harbor {harbor_status}",
                        flush=True,
                    )
                    accepted = True
                    break
                except HarborValidationError:
                    if package_dir and package_dir.exists():
                        shutil.rmtree(package_dir)
                    raise
                except (GenerationError, ValidationError, OSError) as exc:
                    if package_dir and package_dir.exists():
                        shutil.rmtree(package_dir)
                    feedback = str(exc)[:12000]
                    excerpt = (
                        feedback
                        if len(feedback) <= 1800
                        else feedback[:300] + "\n...\n" + feedback[-1400:]
                    )
                    print(f"  rejected: {excerpt}", file=sys.stderr, flush=True)
            if not accepted:
                raise ValidationError(
                    f"Could not produce a valid task for axis {idea['axis']!r} in three attempts."
                )

    _write_validation_report(
        output_root / "validation_report.md",
        validation_reports,
        complete=set(report["variation_axis"] for report in validation_reports)
        == set(TASK_AXES),
        local_only=args.local_only,
    )
    if args.allow_existing_axis:
        print(
            f"Generated {len(completed) - initial_completed_count} new packages; "
            f"{len(completed)} unique packages across {len(completed_axes)} axes in {output_root}"
        )
    else:
        print(
            f"Generated {len(completed) - initial_completed_count} new packages; "
            f"{len(completed)}/{len(TASK_AXES)} total in {output_root}"
        )
    print(f"Validation evidence: {evidence_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        try:
            return _generate(args)
        except (ValueError, RepositoryError, GenerationError, ValidationError, OSError) as exc:
            print(f"task-factory: error: {exc}", file=sys.stderr)
            return 2
    parser.error(f"unknown command {args.command!r}")
    return 2
