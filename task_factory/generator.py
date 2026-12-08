from __future__ import annotations

import ast
import asyncio
import json
import re
import subprocess
import tempfile
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from task_factory.config import TASK_AXES, safe_task_id
from task_factory.repo_profiler import RepositoryProfile


class GenerationError(RuntimeError):
    pass


@dataclass(frozen=True)
class TaskDraft:
    task_id: str
    title: str
    axis: str
    instruction: str
    solution_patch: str
    test_source: str
    feature_test_ids: tuple[str, ...]
    mutants: tuple[dict[str, str], ...]


_AXIS_CONTEXT_SYMBOLS = {
    "type-validation": ("ParamType", "Parameter", "type_cast_value", "convert"),
    "command-routing-lifecycle": ("Group", "Command", "Context", "resolve_command", "get_command"),
    "input-precedence-environment": ("Parameter", "Context", "value_from_envvar", "get_default"),
    "cli-output-formatting": ("HelpFormatter", "Command", "Context", "get_help", "format_help"),
    "error-handling-interactive-ux": ("UsageError", "BadParameter", "Prompt", "Choice", "confirm"),
}
_AXIS_SOURCE_PATHS = {
    "type-validation": ("src/click/types.py",),
    "command-routing-lifecycle": ("src/click/core.py",),
    "input-precedence-environment": ("src/click/core.py",),
    "cli-output-formatting": ("src/click/core.py", "src/click/formatting.py"),
    "error-handling-interactive-ux": (
        "src/click/core.py",
        "src/click/exceptions.py",
        "src/click/termui.py",
    ),
}
_AST_REPLACEMENT_GUIDANCE = """Each `new_source` must contain exactly one complete top-level
class, function, or async function definition, named exactly as the final component of `symbol`.
Do not include imports, assignments, additional definitions, code fences, or prose. Put required
imports inside the changed function or method, and keep helpers nested inside a replaced class.
For `Class.method`, provide a complete definition named `method`; for `Class`, provide a complete
class definition named `Class`."""


def _call_model(system_prompt: str, user_prompt: str, max_tokens: int = 3000) -> str:
    from codementor.services.gemini_service import AIUnavailable, generate_text

    try:
        return asyncio.run(
            generate_text(
                system_prompt,
                user_prompt,
                max_tokens=max_tokens,
                json_mode=True,
            )
        )
    except AIUnavailable as exc:
        raise GenerationError(str(exc)) from exc


def _json_object(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end < start:
        raise GenerationError("The model response did not contain a JSON object.")
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise GenerationError(f"The model returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise GenerationError("The model response must be a JSON object.")
    return data


def _json_list(value: object, key: str) -> list:
    if not isinstance(value, list):
        raise GenerationError(f"The model response must include a {key!r} array.")
    return value


def _without_fence(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GenerationError(f"The model response is missing {field!r}.")
    text = value.strip()
    if text.startswith("```"):
        match = re.fullmatch(r"```(?:diff|patch|python|md|markdown)?\s*\n(.*?)\n```", text, re.S)
        if match:
            text = match.group(1).strip()
    return text


def _markdown_instruction(value: object, title: str) -> str:
    instruction = _without_fence(value, "instruction")
    if not instruction.startswith("#"):
        instruction = f"# {title}\n\n{instruction}"
    return instruction


def _solution_patch(value: object) -> str:
    patch = _without_fence(value, "solution_patch")
    match = re.search(r"(?m)^diff --git ", patch)
    if match is not None:
        return _normalize_hunk_counts(patch[match.start() :].strip())
    unified = re.search(r"(?m)^--- a/(.+)\n\+\+\+ b/(.+)\n", patch)
    if unified is None:
        raise GenerationError("Generated solution must contain a unified git diff.")
    old_path, new_path = unified.groups()
    return _normalize_hunk_counts(
        f"diff --git a/{old_path} b/{new_path}\n"
        + patch[unified.start() :]
    ).strip()


def _normalize_hunk_counts(patch: str) -> str:
    lines = patch.splitlines(keepends=True)
    normalized: list[str] = []
    index = 0
    while index < len(lines):
        header = lines[index]
        match = re.match(
            r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*?)(\r?\n)?$",
            header,
        )
        if match is None:
            normalized.append(header)
            index += 1
            continue

        old_start, new_start, suffix, newline = match.groups()
        newline = newline or ""
        index += 1
        body: list[str] = []
        old_count = 0
        new_count = 0
        while index < len(lines) and not lines[index].startswith(("diff --git ", "@@ ")):
            line = lines[index]
            if line in ("\n", "\r\n"):
                line = " " + line
            if line.startswith(" "):
                old_count += 1
                new_count += 1
            elif line.startswith("-"):
                old_count += 1
            elif line.startswith("+"):
                new_count += 1
            elif not line.startswith("\\"):
                line = " " + line
                old_count += 1
                new_count += 1
            body.append(line)
            index += 1
        if body:
            normalized.append(
                f"@@ -{old_start},{old_count} +{new_start},{new_count} @@{suffix}{newline}"
            )
        else:
            normalized.append(header)
        normalized.extend(body)
    return "".join(normalized)


def _invoke_model(
    model_call: Callable[[str, str], str],
    system_prompt: str,
    user_prompt: str,
) -> dict:
    return _json_object(model_call(system_prompt, user_prompt))


def generate_ideas(
    profile: RepositoryProfile,
    *,
    axes: tuple[str, ...] = TASK_AXES,
    model_call: Callable[[str, str], str] = _call_model,
) -> list[dict[str, str]]:
    if not axes or len(set(axes)) != len(axes) or any(axis not in TASK_AXES for axis in axes):
        raise GenerationError("Requested idea axes must be a non-empty subset of the configured axes.")
    system = (
        "You are a senior maintainer proposing realistic feature-development tasks "
        "for an AI coding benchmark. Never propose bug fixes, refactors, documentation-only "
        "changes, or behavior that already exists. Return only one JSON object whose sole "
        "top-level property is 'tasks', an array containing one idea per required axis."
    )
    user = f"""Create exactly {len(axes)} distinct, independently implementable feature ideas for the
repository described below. Use each required architectural axis exactly once; task behavior,
not wording or names, must differ. Each idea must be a new user-visible behavior and suitable
for implementation with focused tests. Do not use network access or credentials.

Required axes: {json.dumps(axes)}

Return exactly {len(axes)} entries in this JSON shape:
{{"tasks":[{{"axis":"one required axis","title":"short title","idea":"observable behavior and edge cases"}}]}}

Repository profile:
{profile.as_prompt_context()}
"""
    data = _invoke_model(model_call, system, user)
    items = _json_list(data.get("tasks"), "tasks")
    by_axis: dict[str, dict[str, str]] = {}
    idea_tokens: list[set[str]] = []
    for item in items:
        if not isinstance(item, dict):
            raise GenerationError("Each idea must be a JSON object.")
        axis = item.get("axis")
        title = item.get("title")
        idea = item.get("idea")
        if axis not in axes or not isinstance(title, str) or not title.strip():
            raise GenerationError("Each idea needs a known axis and a non-empty title.")
        if not isinstance(idea, str) or not idea.strip():
            raise GenerationError(f"Idea {title!r} needs a behavior description.")
        if axis in by_axis:
            raise GenerationError(f"The model duplicated the {axis!r} variation axis.")
        if re.search(r"\b(bug[\s-]*fix|regression fix|repair an existing bug)\b", idea, re.I):
            raise GenerationError(f"Idea {title!r} is a bug-fix task, which is out of scope.")
        tokens = {
            token for token in re.findall(r"[a-z0-9]+", f"{title} {idea}".lower())
            if token not in {"a", "an", "and", "for", "in", "of", "on", "or", "the", "to", "with", "click", "command"}
        }
        for existing in idea_tokens:
            similarity = len(tokens & existing) / max(len(tokens | existing), 1)
            if similarity >= 0.55:
                raise GenerationError("Two task ideas are too similar in their described behavior.")
        idea_tokens.append(tokens)
        by_axis[axis] = {"axis": axis, "title": title.strip(), "idea": idea.strip()}
    if set(by_axis) != set(axes) or len(items) != len(axes):
        raise GenerationError("The model must return one task for each requested variation axis.")
    return [by_axis[axis] for axis in axes]


def synthesize_task(
    idea: dict[str, str],
    profile: RepositoryProfile,
    repo_root: Path,
    *,
    model_call: Callable[[str, str], str] = _call_model,
    repair_feedback: str = "",
) -> TaskDraft:
    allowed_paths = set(_AXIS_SOURCE_PATHS[idea["axis"]])
    profile_context = json.loads(profile.as_prompt_context())
    profile_context["related_code_and_test_context"] = _feature_code_context(
        repo_root, profile, idea, allowed_paths
    )
    system = (
        "You are implementing a small, production-quality feature in the supplied repository. "
        "Do not fix unrelated bugs. Do not add network access, secrets, or external credentials. "
        "Return one JSON object only, with no prose outside it."
    )
    user = f"""Implement this feature idea against the exact checked-out repository and baseline.
    Make the smallest production change that satisfies the behavior; avoid rewriting unrelated
    functions. Keep the patch focused, the test module to two or three independent tests, and each
    mutation to a minimal change that breaks one required behavior.

Idea:
{json.dumps(idea, indent=2)}

Repository profile:
{json.dumps(profile_context, indent=2)}

Relevant source snippets are included above. Only edit the listed files and symbols shown there.
Use the exact qualified class or function names; do not invent symbols. The only allowed source
paths are: {", ".join(sorted(allowed_paths))}.

Validation feedback to address on this attempt:
{repair_feedback or "None; this is the initial synthesis attempt."}

Return JSON with exactly these fields:
{{
  "instruction": "self-contained behavioral requirements in Markdown; describe what is required, not implementation steps. Do not mention hidden test names or include code/patches.",
  "solution_changes": [
    {{"path":"src/click/module.py","symbol":"ClassName.method_name","new_source":"complete replacement definition, without leading indentation"}}
  ],
  "test_source": "a complete Python pytest module with focused positive, edge, and error tests"
}}

Use AST symbol replacements rather than unified-diff syntax. Each symbol must identify an
existing class or function, or a new method on an existing class in the supplied source.
Preserve existing decorators unless the feature intentionally changes them. Keep changes small
and confined to the allowed paths. Return only these three fields.
AST replacement contract:
{_AST_REPLACEMENT_GUIDANCE}
Do not omit any field.
The test module must use only local deterministic behavior; no network, credentials, sleeps, or
environment-specific assumptions. Tests must collect on the unmodified baseline and fail through
assertions rather than import errors; exercise the new behavior through an existing import surface
or guard newly introduced symbols. Do not add test files to solution_changes. Provide at least two
independent tests. The instruction must fully
specify inputs, outputs, defaults, and relevant error behavior, without prescribing implementation.
"""
    data = _invoke_model(model_call, system, user)
    instruction = _markdown_instruction(data.get("instruction"), idea["title"])
    patch = _changes_to_patch(
        repo_root,
        data.get("solution_changes"),
        allowed_prefix="src/click/",
        allowed_paths=allowed_paths,
    )
    test_source = _without_fence(data.get("test_source"), "test_source")
    try:
        test_tree = ast.parse(test_source)
    except SyntaxError as exc:
        raise GenerationError(f"Generated test module has a syntax error: {exc}") from exc
    test_names, test_node_ids = _pytest_test_nodes(test_tree)
    if not test_names:
        raise GenerationError("Generated feature tests need top-level tests or methods in Test* classes.")
    if len(test_names) < 2:
        raise GenerationError("Generated feature tests must contain at least two test functions.")
    if any(name in instruction for name in test_names):
        raise GenerationError("The instruction leaks hidden feature-test names.")
    if re.search(r"\b(?:requests|urllib|socket|httpx)\b|(?:API_KEY|SECRET|TOKEN)", test_source, re.I):
        raise GenerationError("Generated feature tests must not use network APIs or credentials.")

    patch = _check_patch(repo_root, patch, allowed_prefix="src/click/")
    task_id = safe_task_id(f"{idea['axis']}-{idea['title']}")
    mutant_system = (
        "You create minimal, independent mutation tests for a feature implementation. "
        "Return one JSON object only, with no prose."
    )
    mutant_user = f"""Create exactly two independent production-code mutations for this task.
Each mutation must break a different behavior explicitly required by the instruction. Return:
{{
  "mutants": [
    {{"name":"short label","changes":[{{"path":"one allowed source path","symbol":"Class.method","new_source":"complete replacement definition without indentation"}}]}},
    {{"name":"different label","changes":[{{"path":"one allowed source path","symbol":"Class.method","new_source":"a different complete behavior-breaking replacement"}}]}}
  ]
}}

Feature idea:
{json.dumps(idea, indent=2)}

Behavioral requirements:
{instruction}

Validated solution patch:
{patch}

Feature tests:
{test_source}

Allowed source paths: {", ".join(sorted(allowed_paths))}
Every symbol must be in the validated solution or an existing class in the source snippets.
Use valid Python definitions and follow this replacement contract:
{_AST_REPLACEMENT_GUIDANCE}
Do not mutate tests, add network behavior, or change unrelated code.

Repair feedback:
{repair_feedback or "None"}
"""
    mutant_data = _invoke_model(model_call, mutant_system, mutant_user)
    mutants = _json_list(mutant_data.get("mutants"), "mutants")
    if len(mutants) < 2:
        raise GenerationError("At least two independent mutation patches are required.")
    clean_mutants: list[dict[str, str]] = []
    for mutant in mutants[:3]:
        if not isinstance(mutant, dict):
            raise GenerationError("Each mutation must have a name and source changes.")
        name = mutant.get("name")
        mutant_patch = _changes_to_patch(
            repo_root,
            mutant.get("changes"),
            allowed_prefix="src/click/",
            allowed_paths=allowed_paths,
            base_patch=patch,
        )
        if not isinstance(name, str) or not name.strip():
            raise GenerationError("Each mutation must have a descriptive name.")
        _check_patch_paths(mutant_patch, allowed_prefix="src/click/")
        clean_mutants.append({"name": name.strip(), "patch": mutant_patch})

    return TaskDraft(
        task_id=task_id,
        title=idea["title"],
        axis=idea["axis"],
        instruction=instruction,
        solution_patch=patch,
        test_source=test_source,
        feature_test_ids=tuple(
            f"test_feature_{task_id}.py::{node_id}" for node_id in test_node_ids
        ),
        mutants=tuple(clean_mutants),
    )


def _pytest_test_nodes(tree: ast.Module) -> tuple[list[str], list[str]]:
    names: list[str] = []
    node_ids: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            names.append(node.name)
            node_ids.append(node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test_"):
                    names.append(member.name)
                    node_ids.append(f"{node.name}::{member.name}")
    return names, node_ids


def _feature_code_context(
    repo_root: Path,
    profile: RepositoryProfile,
    idea: dict[str, str],
    allowed_paths: set[str],
) -> str:
    try:
        from codementor.services.rag_service import retrieve_context
    except ImportError as exc:
        raise GenerationError(f"CodeMentor RAG retrieval is unavailable: {exc}") from exc
    context = retrieve_context(
        profile.repository,
        f"{idea['title']} {idea['idea']}",
        top_k=5,
    )
    description = f"{idea['title']} {idea['idea']}"
    mentioned = [
        symbol.rsplit(".", 1)[-1]
        for symbol in profile.public_symbols
        if re.search(rf"\b{re.escape(symbol.rsplit('.', 1)[-1])}\b", description)
    ]
    axis_symbols = _AXIS_CONTEXT_SYMBOLS.get(idea["axis"], ())
    identifiers = set(mentioned) | set(axis_symbols)
    source_root = repo_root / "src" / "click"
    snippets_by_name: dict[str, list[str]] = {}
    for path in sorted(source_root.rglob("*.py")):
        relative_path = path.relative_to(repo_root).as_posix()
        if relative_path not in allowed_paths:
            continue
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError) as exc:
            raise GenerationError(f"Cannot read relevant source {path}: {exc}") from exc
        source_lines = source.splitlines()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name not in identifiers:
                continue
            start = min(
                [node.lineno, *(decorator.lineno for decorator in node.decorator_list)]
            )
            end = min(getattr(node, "end_lineno", node.lineno), start + 99)
            code = "\n".join(source_lines[start - 1 : end])
            snippets_by_name.setdefault(node.name, []).append(
                f"{relative_path}:{start}\n{code}"
            )
    names = list(dict.fromkeys((*mentioned, *axis_symbols)))
    snippets = [
        snippets_by_name[name][0]
        for name in names
        if name in snippets_by_name
    ][:6]
    source_context = "\n\n".join(snippets)[:3000]
    related_context = (context or profile.rag_context)[:1000]
    if source_context:
        return f"Exact public-symbol source:\n{source_context}\n\nRelated retrieval:\n{related_context}"[:4000]
    return related_context[:4000]


def _changes_to_patch(
    repo_root: Path,
    value: object,
    *,
    allowed_prefix: str,
    allowed_paths: set[str] | None = None,
    base_patch: str = "",
) -> str:
    changes = _json_list(value, "source changes")
    if not changes:
        raise GenerationError("At least one source change is required.")
    with tempfile.TemporaryDirectory(prefix="task-factory-changes-") as temporary:
        worktree = Path(temporary) / "repo"
        result = subprocess.run(
            ["git", "worktree", "add", "--detach", str(worktree), "HEAD"],
            cwd=repo_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if result.returncode:
            raise GenerationError(f"Could not create an isolated change worktree:\n{result.stdout}")
        try:
            if base_patch:
                patch_file = Path(temporary) / "base.patch"
                patch_file.write_text(base_patch, encoding="utf-8")
                result = subprocess.run(
                    ["git", "apply", str(patch_file)],
                    cwd=worktree,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    check=False,
                )
                if result.returncode:
                    raise GenerationError(f"Could not apply the solution before mutations:\n{result.stdout}")
                result = subprocess.run(
                    ["git", "add", "-A", "--", allowed_prefix],
                    cwd=worktree,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    check=False,
                )
                if result.returncode:
                    raise GenerationError(f"Could not stage the solution for mutation generation:\n{result.stdout}")

            for change in changes:
                if not isinstance(change, dict):
                    raise GenerationError("Each source change must be an object.")
                path = change.get("path")
                symbol = change.get("symbol")
                new_source = change.get("new_source")
                if (
                    not isinstance(path, str)
                    or not path.startswith(allowed_prefix)
                    or (allowed_paths is not None and path not in allowed_paths)
                    or Path(path).is_absolute()
                    or ".." in Path(path).parts
                    or not path.endswith(".py")
                ):
                    raise GenerationError(f"Source changes may only modify Python files under {allowed_prefix}.")
                if not isinstance(symbol, str) or not isinstance(new_source, str):
                    raise GenerationError("Each source change needs a symbol and replacement definition.")
                module_name = ".".join(Path(path).with_suffix("").parts[1:])
                symbol = symbol.removeprefix(module_name + ".")
                target = worktree / path
                try:
                    target.resolve().relative_to(worktree.resolve())
                except ValueError as exc:
                    raise GenerationError("Source change path resolves outside the repository.") from exc
                if not target.is_file() or target.is_symlink():
                    raise GenerationError(f"Source change target is not a regular file: {path}")
                _replace_ast_symbol(target, symbol, new_source)

            result = subprocess.run(
                ["git", "diff", "--binary"],
                cwd=worktree,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            if result.returncode or not result.stdout.strip():
                raise GenerationError(f"Could not create a patch from source changes:\n{result.stdout}")
            _check_patch_paths(result.stdout, allowed_prefix)
            return _normalize_hunk_counts(result.stdout)
        finally:
            cleanup = subprocess.run(
                ["git", "worktree", "remove", "--force", str(worktree)],
                cwd=repo_root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            if cleanup.returncode:
                raise GenerationError(f"Could not remove temporary change worktree:\n{cleanup.stdout}")


def _replace_ast_symbol(source_path: Path, symbol: str, new_source: str) -> None:
    components = symbol.split(".")
    if not components or any(not component.isidentifier() for component in components):
        raise GenerationError(f"Invalid AST symbol path: {symbol!r}")
    source = source_path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(source_path))
    except SyntaxError as exc:
        raise GenerationError(f"Cannot parse source file {source_path}: {exc}") from exc

    replacement = textwrap.dedent(new_source).strip("\n")
    try:
        replacement_tree = ast.parse(replacement, filename=str(source_path))
    except SyntaxError as exc:
        raise GenerationError(f"Replacement for {symbol!r} has a syntax error: {exc}") from exc
    replacement_node = replacement_tree.body[0] if len(replacement_tree.body) == 1 else None
    if (
        not isinstance(
            replacement_node,
            (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        )
        or replacement_node.name != components[-1]
    ):
        found = ", ".join(
            f"{type(node).__name__} {getattr(node, 'name', '')}".strip()
            for node in replacement_tree.body
        ) or "nothing"
        raise GenerationError(
            f"Replacement for {symbol!r} must contain exactly one top-level class/function "
            f"named {components[-1]!r}; found: {found}. Include no imports or other top-level "
            "statements in new_source; place imports inside a method and keep helpers nested "
            "inside the replacement class."
        )

    nodes = tree.body
    parent: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef | None = None
    target: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for index, component in enumerate(components):
        matches = [
            node
            for node in nodes
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == component
        ]
        if not matches and index == len(components) - 1 and isinstance(parent, ast.ClassDef):
            if not isinstance(replacement_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                raise GenerationError("Only a new method can be added inside an existing class.")
            _insert_class_method(
                source_path,
                source,
                parent=parent,
                replacement=replacement,
            )
            return
        if len(matches) != 1:
            raise GenerationError(
                f"AST symbol {symbol!r} must resolve uniquely in {source_path}; found {len(matches)}."
            )
        target = matches[0]
        parent = target
        nodes = getattr(target, "body", [])
    if target is None:
        raise GenerationError(f"AST symbol path is empty: {symbol!r}")

    original_lines = source.splitlines(keepends=True)
    start = min([target.lineno, *(decorator.lineno for decorator in target.decorator_list)])
    end = getattr(target, "end_lineno", target.lineno)
    indent = re.match(r"[ \t]*", original_lines[start - 1]).group(0)
    if target.decorator_list and not replacement_node.decorator_list:
        decorators = textwrap.dedent(
            "".join(original_lines[start - 1 : target.lineno - 1])
        )
        replacement = decorators + replacement
    replacement_source = textwrap.indent(replacement, indent)
    if original_lines[end - 1].endswith(("\n", "\r")):
        replacement_source += "\n"
    original_lines[start - 1 : end] = replacement_source.splitlines(keepends=True)
    updated = "".join(original_lines)
    try:
        ast.parse(updated, filename=str(source_path))
    except SyntaxError as exc:
        raise GenerationError(f"Replacement made {source_path} invalid: {exc}") from exc
    source_path.write_text(updated, encoding="utf-8")


def _insert_class_method(
    source_path: Path,
    source: str,
    *,
    parent: ast.ClassDef,
    replacement: str,
) -> None:
    lines = source.splitlines(keepends=True)
    class_line = lines[parent.lineno - 1]
    class_indent = re.match(r"[ \t]*", class_line).group(0)
    member_indent = class_indent + "    "
    method = textwrap.indent(replacement, member_indent)
    insert_at = getattr(parent, "end_lineno", parent.lineno)
    if not lines[insert_at - 1].endswith(("\n", "\r")):
        lines[insert_at - 1] += "\n"
    lines.insert(insert_at, f"\n{method}\n")
    updated = "".join(lines)
    try:
        ast.parse(updated, filename=str(source_path))
    except SyntaxError as exc:
        raise GenerationError(f"Adding method made {source_path} invalid: {exc}") from exc
    source_path.write_text(updated, encoding="utf-8")


def _check_patch(repo_root: Path, patch: str, allowed_prefix: str) -> str:
    _check_patch_paths(patch, allowed_prefix)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".patch") as file:
        file.write(patch)
        file.flush()
        result = subprocess.run(
            ["git", "apply", "--check", file.name],
            cwd=repo_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if result.returncode:
        patch = _canonicalize_patch(repo_root, patch)
        _check_patch_paths(patch, allowed_prefix)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".patch") as file:
            file.write(patch)
            file.flush()
            result = subprocess.run(
                ["git", "apply", "--check", file.name],
                cwd=repo_root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
    if result.returncode:
        error_line = re.search(r"line (\d+)", result.stdout)
        excerpt = ""
        if error_line is not None:
            lines = patch.splitlines()
            line_number = int(error_line.group(1))
            start = max(line_number - 3, 1)
            end = min(line_number + 2, len(lines))
            excerpt = "\nPatch near the reported error:\n" + "\n".join(
                f"{index}: {lines[index - 1]}" for index in range(start, end + 1)
            )
        raise GenerationError(
            f"Generated patch does not apply cleanly:\n{result.stdout}{excerpt}"
        )
    return patch


def _canonicalize_patch(repo_root: Path, patch: str) -> str:
    with tempfile.TemporaryDirectory(prefix="task-factory-patch-") as temporary:
        worktree = Path(temporary) / "repo"
        result = subprocess.run(
            ["git", "worktree", "add", "--detach", str(worktree), "HEAD"],
            cwd=repo_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if result.returncode:
            raise GenerationError(f"Could not create an isolated patch worktree:\n{result.stdout}")
        try:
            patch_file = Path(temporary) / "candidate.patch"
            patch_file.write_text(patch, encoding="utf-8")
            result = subprocess.run(
                ["git", "apply", "--recount", str(patch_file)],
                cwd=worktree,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            if result.returncode:
                raise GenerationError(
                    f"Generated patch cannot be applied even with hunk recounting:\n{result.stdout}"
                )
            result = subprocess.run(
                ["git", "diff", "--binary"],
                cwd=worktree,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            if result.returncode or not result.stdout.strip():
                raise GenerationError(f"Could not produce a canonical patch:\n{result.stdout}")
            return _normalize_hunk_counts(result.stdout)
        finally:
            cleanup = subprocess.run(
                ["git", "worktree", "remove", "--force", str(worktree)],
                cwd=repo_root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            if cleanup.returncode:
                raise GenerationError(f"Could not remove temporary patch worktree:\n{cleanup.stdout}")


def _check_patch_paths(patch: str, allowed_prefix: str) -> None:
    old_paths = re.findall(r"^--- a/(.+)$", patch, re.M)
    new_paths = re.findall(r"^\+\+\+ b/(.+)$", patch, re.M)
    changed_paths = old_paths + new_paths
    unsafe_patch = re.search(
        r"^(?:new|deleted) file mode 120000$|^old mode 120000$|^new mode 120000$|"
        r"^deleted file mode |^rename from |^rename to |^copy from |^copy to |^GIT binary patch$",
        patch,
        re.M,
    )
    if unsafe_patch or not changed_paths or any(
        not path.startswith(allowed_prefix)
        or Path(path).is_absolute()
        or ".." in Path(path).parts
        or not path.endswith(".py")
        for path in changed_paths
    ):
        raise GenerationError(f"Generated patch may only change files under {allowed_prefix}.")
