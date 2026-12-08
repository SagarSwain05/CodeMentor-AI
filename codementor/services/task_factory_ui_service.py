"""Safe access to the generated task packages and their Harbor evidence."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPOSITORY_ROOT / "output" / "tasks"
REPORT_PATH = TASKS_DIR / "validation_report.md"
HARBOR_DIR = REPOSITORY_ROOT / "validation" / "harbor"

_MAX_TEXT_BYTES = 512_000
_HARBOR_EVIDENCE_NAMES = {
    "oracle.txt",
    "result.json",
    "reward.txt",
    "solution.patch",
    "test-stdout.txt",
}
_HARBOR_MODES = {"lint", "nop", "oracle"}


def list_tasks() -> list[str]:
    """Return only task folders with a manifest, excluding symlinked folders."""
    if not TASKS_DIR.is_dir():
        return []
    return sorted(
        entry.name
        for entry in TASKS_DIR.iterdir()
        if entry.is_dir()
        and not entry.is_symlink()
        and (entry / "task.toml").is_file()
        and not (entry / "task.toml").is_symlink()
    )


def _is_within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _task_root(parent: Path, task_name: str) -> Path | None:
    if task_name not in list_tasks():
        return None
    candidate = parent / task_name
    if candidate.is_symlink():
        return None
    try:
        root = candidate.resolve(strict=True)
        allowed_root = parent.resolve(strict=True)
    except OSError:
        return None
    return root if _is_within(root, allowed_root) and root.is_dir() else None


def _safe_file(root: Path, relative_path: str) -> Path | None:
    relative = Path(relative_path)
    if relative.is_absolute() or ".." in relative.parts:
        return None

    candidate = root
    for part in relative.parts:
        if part in ("", "."):
            continue
        candidate = candidate / part
        if candidate.is_symlink():
            return None

    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not _is_within(resolved, root) or not resolved.is_file():
        return None
    return resolved


def _read_text(path: Path, label: str) -> str:
    try:
        if path.stat().st_size > _MAX_TEXT_BYTES:
            return f"File too large to display: {label}"
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return f"Could not read {label}: {exc}"


def read_task_file(task_name: str, rel_path: str) -> str:
    task_root = _task_root(TASKS_DIR, task_name)
    if task_root is None:
        return "Invalid task."
    target = _safe_file(task_root, rel_path)
    if target is None:
        return f"File not found or unsafe path: {rel_path}"
    return _read_text(target, rel_path)


def read_validation_report() -> str:
    if not REPORT_PATH.is_file():
        return "No validation report found."
    if REPORT_PATH.is_symlink():
        return "Validation report path is not a regular file."
    return _read_text(REPORT_PATH, "validation report")


def read_harbor_lint_report() -> str:
    report_path = HARBOR_DIR / "lint.json"
    if not report_path.is_file():
        return "No saved Harbor lint report found."
    if report_path.is_symlink():
        return "Harbor lint report path is not a regular file."
    return _read_text(report_path, "Harbor lint report")


def list_harbor_logs(task_name: str) -> list[str]:
    """List a small allowlist of text evidence files for one generated task."""
    task_root = _task_root(HARBOR_DIR, task_name)
    if task_root is None:
        return []

    paths: list[str] = []
    for candidate in task_root.rglob("*"):
        if (
            candidate.name not in _HARBOR_EVIDENCE_NAMES
            or candidate.is_symlink()
            or not candidate.is_file()
        ):
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if _is_within(resolved, task_root):
            paths.append(resolved.relative_to(task_root).as_posix())
    return sorted(paths)


def read_harbor_log(task_name: str, rel_path: str) -> str:
    if rel_path not in list_harbor_logs(task_name):
        return "Harbor evidence file not found or not allowed."
    task_root = _task_root(HARBOR_DIR, task_name)
    if task_root is None:
        return "Invalid task."
    target = _safe_file(task_root, rel_path)
    if target is None:
        return "Harbor evidence path is not a regular file."
    return _read_text(target, rel_path)


def _is_cloud_runtime() -> bool:
    return (
        bool(os.environ.get("FLY_APP_NAME"))
        or bool(os.environ.get("FLY_ALLOC_ID"))
        or os.environ.get("REFLEX_CLOUD", "").lower() in {"1", "true", "yes"}
    )


def harbor_execution_mode() -> str:
    """Describe whether this host is local, configured, and ready to run Harbor."""
    if _is_cloud_runtime():
        return "Cloud Read-Only Mode"
    if os.environ.get("TASK_FACTORY_ENABLE_HARBOR_RUNNER") != "1":
        return "Local Runner Disabled"
    if shutil.which("harbor") is None or shutil.which("docker") is None:
        return "Local Read-Only Mode"
    return "Local Docker Mode"


def can_run_harbor_locally() -> bool:
    """Enable execution only on an opted-in local host with Docker and Harbor."""
    return harbor_execution_mode() == "Local Docker Mode"


def build_harbor_command(task_name: str, mode: str) -> list[str]:
    """Build a fixed Harbor argv for one allowlisted task and mode."""
    if mode not in _HARBOR_MODES:
        raise ValueError(f"Unsupported Harbor mode: {mode}")
    task_root = _task_root(TASKS_DIR, task_name)
    if task_root is None:
        raise ValueError("Invalid task.")
    if not can_run_harbor_locally():
        raise RuntimeError("Local Harbor execution is disabled or unavailable.")

    harbor_executable = shutil.which("harbor")
    if harbor_executable is None:
        raise RuntimeError("Harbor executable is unavailable.")
    if mode == "lint":
        return [harbor_executable, "lint", str(task_root)]

    output_dir = Path("validation") / "harbor" / task_name / f"{mode}-web"
    return [
        harbor_executable,
        "run",
        "-p",
        str(task_root),
        "-a",
        mode,
        "-k",
        "1",
        "-o",
        output_dir.as_posix(),
        "--no-delete",
        "-y",
    ]
