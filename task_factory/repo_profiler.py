from __future__ import annotations

import ast
import json
import os
import subprocess
import venv
from dataclasses import dataclass
from pathlib import Path

from task_factory.config import RepositoryConfig, validate_commit


class RepositoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class RepositoryProfile:
    repository: str
    base_commit: str
    license: str
    public_symbols: tuple[str, ...]
    test_files: tuple[str, ...]
    regression_test_ids: tuple[str, ...]
    recent_history: tuple[str, ...]
    rag_context: str

    def as_prompt_context(self) -> str:
        def sample(values: tuple[str, ...], limit: int) -> list[str]:
            if len(values) <= limit:
                return list(values)
            stride = (len(values) - 1) // (limit - 1)
            return list(values[::stride][:limit])

        return json.dumps(
            {
                "repository": self.repository,
                "base_commit": self.base_commit,
                "public_symbols": sample(self.public_symbols, 80),
                "test_files": sample(self.test_files, 12),
                "recent_history": sample(self.recent_history, 8),
                "related_code_and_test_context": self.rag_context[:4000],
            },
            indent=2,
        )


def _run(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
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
        raise RepositoryError(f"Command failed ({result.returncode}): {' '.join(args)}\n{result.stdout}")
    return result


def clone_at_commit(config: RepositoryConfig, commit: str, destination: Path) -> Path:
    commit = validate_commit(commit)
    if destination.exists() and any(destination.iterdir()):
        raise RepositoryError(f"Clone destination is not empty: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    _run(["git", "clone", "--filter=blob:none", "--no-checkout", config.url, str(destination)])
    actual_remote = _run(["git", "remote", "get-url", "origin"], cwd=destination).stdout.strip()
    if actual_remote.rstrip("/").removesuffix(".git") != config.url.removesuffix(".git"):
        raise RepositoryError(f"Clone origin does not match the approved repository: {actual_remote}")
    _run(["git", "fetch", "--depth=1", "origin", commit], cwd=destination)
    resolved = _run(["git", "rev-parse", f"{commit}^{{commit}}"], cwd=destination).stdout.strip()
    if resolved != commit:
        raise RepositoryError(f"Resolved commit {resolved} does not match requested {commit}.")
    _run(["git", "checkout", "--detach", commit], cwd=destination)
    return destination


def create_test_environment(repo_root: Path, venv_path: Path) -> Path:
    if not venv_path.exists():
        venv.EnvBuilder(with_pip=True).create(venv_path)
    python = venv_path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    _run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-e",
            ".",
            "pytest==8.3.5",
        ],
        cwd=repo_root,
    )
    return python


def collect_regression_tests(repo_root: Path, python: Path, source_root: Path) -> tuple[str, ...]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(source_root.parent)
    result = _run(
        [str(python), "-m", "pytest", "--collect-only", "-q", "tests"],
        cwd=repo_root,
        env=env,
    )
    test_ids = tuple(
        line.strip()
        for line in result.stdout.splitlines()
        if line.startswith("tests/") and "::" in line and not line.startswith("tests/__pycache__/")
    )
    if not test_ids:
        raise RepositoryError("pytest collected no existing regression tests from the baseline.")
    return test_ids


def run_baseline_tests(repo_root: Path, python: Path, source_root: Path) -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(source_root.parent)
    _run([str(python), "-m", "pytest", "-q", "tests"], cwd=repo_root, env=env)


def _public_python_symbols(source_root: Path) -> tuple[str, ...]:
    symbols: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        relative = path.relative_to(source_root.parent.parent).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        except (OSError, SyntaxError) as exc:
            raise RepositoryError(f"Cannot profile {relative}: {exc}") from exc
        module_path = path.relative_to(source_root).with_suffix("")
        module = "click" + (
            "." + ".".join(module_path.parts[:-1] + (module_path.name,))
            if module_path.name != "__init__"
            else ""
        )
        if module_path.name == "__init__" and module_path.parent != Path("."):
            module = "click." + ".".join(module_path.parent.parts)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if not node.name.startswith("_"):
                    symbols.append(f"{module}.{node.name}")
                if isinstance(node, ast.ClassDef):
                    symbols.extend(
                        f"{module}.{node.name}.{child.name}"
                        for child in node.body
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and not child.name.startswith("_")
                    )
    return tuple(symbols)


def build_profile(
    config: RepositoryConfig,
    repo_root: Path,
    commit: str,
    python: Path,
    source_root: Path,
) -> RepositoryProfile:
    commit = validate_commit(commit)
    resolved = _run(["git", "rev-parse", "HEAD"], cwd=repo_root).stdout.strip()
    if resolved != commit:
        raise RepositoryError(f"Repository is at {resolved}, not the requested baseline {commit}.")

    regression_ids = collect_regression_tests(repo_root, python, source_root)
    run_baseline_tests(repo_root, python, source_root)
    test_files = tuple(
        path.relative_to(repo_root).as_posix()
        for path in sorted((repo_root / "tests").rglob("test_*.py"))
    )
    history = _run(["git", "log", "-8", "--format=%h %s"], cwd=repo_root).stdout.splitlines()

    source_files = []
    for path in sorted(source_root.rglob("*.py")):
        source_files.append(
            {
                "path": path.relative_to(repo_root).as_posix(),
                "code": path.read_text(encoding="utf-8"),
            }
        )
    for path in sorted((repo_root / "tests").rglob("test_*.py")):
        source_files.append(
            {
                "path": path.relative_to(repo_root).as_posix(),
                "code": path.read_text(encoding="utf-8"),
            }
        )
    rag_context = _retrieve_rag_context(config.name, source_files)
    return RepositoryProfile(
        repository=config.name,
        base_commit=commit,
        license=config.license,
        public_symbols=_public_python_symbols(source_root),
        test_files=test_files,
        regression_test_ids=regression_ids,
        recent_history=tuple(history),
        rag_context=rag_context,
    )


def _retrieve_rag_context(repo_id: str, files: list[dict[str, str]]) -> str:
    try:
        from codementor.services.rag_service import index_repo, retrieve_context
    except ImportError as exc:
        raise RepositoryError(f"CodeMentor RAG dependencies are unavailable: {exc}") from exc
    index_repo(repo_id, files)
    query = "Click parameter types command groups context environment variables prompts help formatting tests"
    return retrieve_context(repo_id, query, top_k=5)[:5000]
