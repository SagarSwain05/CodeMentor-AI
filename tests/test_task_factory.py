import asyncio
import ast
import json
import runpy
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from task_factory.config import (
    DEFAULT_BASE_COMMIT,
    TASK_AXES,
    safe_task_id,
    validate_commit,
    validate_repository,
)
from task_factory.cli import _validate_args, _write_validation_report, build_parser
from task_factory.generator import (
    GenerationError,
    _check_patch,
    _check_patch_paths,
    _changes_to_patch,
    _call_model,
    _feature_code_context,
    _markdown_instruction,
    _pytest_test_nodes,
    _replace_ast_symbol,
    _solution_patch,
    generate_ideas,
)
from task_factory.packager import write_task_package
from task_factory.repo_profiler import (
    RepositoryProfile,
    collect_regression_tests,
    create_test_environment,
    run_baseline_tests,
)
from task_factory.validator import _rewards_from_json, _task_result


class TaskFactoryTests(unittest.TestCase):
    def make_profile(self):
        return RepositoryProfile(
            repository="pallets/click",
            base_commit=DEFAULT_BASE_COMMIT,
            license="BSD-3-Clause",
            public_symbols=(
                "click.Command",
                "click.Context",
                "click.types.ParamType",
                "click.core.Parameter",
                "click.core.Parameter.type_cast_value",
            ),
            test_files=("tests/test_cli.py",),
            regression_test_ids=("tests/test_cli.py::test_cli",),
            recent_history=("fd183b2 Click 8.2.1",),
            rag_context="Click command and CLI tests",
        )

    def test_only_approved_repository_and_full_commit_are_accepted(self):
        self.assertEqual(validate_repository("pallets/click").name, "pallets/click")
        with self.assertRaises(ValueError):
            validate_repository("arbitrary/project")
        self.assertEqual(validate_commit(DEFAULT_BASE_COMMIT), DEFAULT_BASE_COMMIT)
        with self.assertRaises(ValueError):
            validate_commit("8.2.1")

    def test_task_ids_are_safe_and_bounded(self):
        self.assertEqual(safe_task_id("Type Validation: New Type"), "type-validation-new-type")
        with self.assertRaises(ValueError):
            safe_task_id("!!!")

    def test_test_commands_add_source_root_not_package_directory_to_pythonpath(self):
        source_root = Path("/repo/src/click")
        with patch("task_factory.repo_profiler._run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout="tests/test_sample.py::test_pass\n",
            )
            test_ids = collect_regression_tests(
                Path("/repo"), Path("/venv/bin/python"), source_root
            )
            collect_env = run.call_args.kwargs["env"]
            run_baseline_tests(Path("/repo"), Path("/venv/bin/python"), source_root)
            baseline_env = run.call_args.kwargs["env"]

        self.assertEqual(test_ids, ("tests/test_sample.py::test_pass",))
        self.assertEqual(collect_env["PYTHONPATH"], "/repo/src")
        self.assertEqual(baseline_env["PYTHONPATH"], "/repo/src")

    def test_test_environment_pins_pytest_to_the_container_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = Path(temporary) / "python-env"
            with (
                patch("task_factory.repo_profiler.venv.EnvBuilder") as builder,
                patch("task_factory.repo_profiler._run") as run,
            ):
                create_test_environment(Path("/repo"), environment)

        builder.return_value.create.assert_called_once_with(environment)
        self.assertIn("pytest==8.3.5", run.call_args.args[0])

    def test_prompt_context_is_bounded_for_local_models(self):
        profile = self.make_profile()
        profile = RepositoryProfile(
            repository=profile.repository,
            base_commit=profile.base_commit,
            license=profile.license,
            public_symbols=tuple(f"click.module.Symbol{index}" for index in range(1000)),
            test_files=tuple(f"tests/test_{index}.py" for index in range(100)),
            regression_test_ids=profile.regression_test_ids,
            recent_history=tuple(f"commit {index}" for index in range(20)),
            rag_context="context " * 1000,
        )

        context = json.loads(profile.as_prompt_context())

        self.assertEqual(len(context["public_symbols"]), 80)
        self.assertEqual(len(context["test_files"]), 12)
        self.assertEqual(len(context["recent_history"]), 8)
        self.assertEqual(len(context["related_code_and_test_context"]), 4000)
        self.assertLess(len(profile.as_prompt_context()), 10000)

    def test_synthesis_retrieves_compact_feature_specific_code_context(self):
        module = types.ModuleType("codementor.services.rag_service")
        retrieve = MagicMock(return_value="relevant source\n" * 400)
        module.retrieve_context = retrieve
        idea = {
            "axis": "type-validation",
            "title": "ParamType validation messages",
            "idea": "Allow custom errors during parameter conversion",
        }
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary) / "src/click"
            source_root.mkdir(parents=True)
            source = source_root / "types.py"
            source.write_text(
                "class ParamType:\n"
                "    def convert(self, value):\n"
                "        return value\n",
                encoding="utf-8",
            )
            with patch.dict(sys.modules, {module.__name__: module}):
                context = _feature_code_context(
                    Path(temporary),
                    self.make_profile(),
                    idea,
                    {"src/click/types.py"},
                )

        self.assertIn("src/click/types.py:1", context)
        self.assertIn("class ParamType:", context)
        self.assertIn("Related retrieval:", context)
        self.assertLessEqual(len(context), 4000)
        retrieve.assert_called_once_with(
            "pallets/click",
            "ParamType validation messages Allow custom errors during parameter conversion",
            top_k=5,
        )

    def test_cli_supports_single_axis_local_generation(self):
        args = build_parser().parse_args(
            ["run", "--axis", TASK_AXES[0], "--count", "1", "--local-only"]
        )
        self.assertEqual(args.axis, TASK_AXES[0])
        self.assertTrue(args.local_only)

    def test_cli_supports_one_additional_task_for_a_completed_axis(self):
        args = build_parser().parse_args(
            [
                "run",
                "--axis",
                TASK_AXES[0],
                "--count",
                "1",
                "--allow-existing-axis",
            ]
        )
        self.assertTrue(args.allow_existing_axis)

    def test_existing_axis_flag_requires_one_axis_and_one_task(self):
        parser = build_parser()
        no_axis = parser.parse_args(["run", "--allow-existing-axis"])
        with self.assertRaisesRegex(ValueError, "requires --axis"):
            _validate_args(no_axis)

        multiple_tasks = parser.parse_args(
            [
                "run",
                "--axis",
                TASK_AXES[0],
                "--count",
                "5",
                "--allow-existing-axis",
            ]
        )
        with self.assertRaisesRegex(ValueError, "requires --count 1"):
            _validate_args(multiple_tasks)

        one_task = parser.parse_args(
            [
                "run",
                "--axis",
                TASK_AXES[0],
                "--count",
                "1",
                "--allow-existing-axis",
            ]
        )
        with patch("task_factory.cli.shutil.which", return_value="/usr/bin/tool"):
            _validate_args(one_task)

    def test_validation_report_includes_task_rewards_and_timings(self):
        report = {
            "task_id": "sample-task",
            "repository": "pallets/click",
            "base_commit": DEFAULT_BASE_COMMIT,
            "variation_axis": TASK_AXES[0],
            "local_validation": {
                "commands": [{"duration_seconds": 2.5}],
                "mutations_killed": 2,
                "mutations_total": 2,
            },
            "harbor_validation": {
                "nop_reward": 0.0,
                "oracle_reward": 1.0,
                "runs": [{"duration_seconds": 3.0}, {"duration_seconds": 4.0}],
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "validation_report.md"
            _write_validation_report(path, [report], complete=False, local_only=True)
            rendered = path.read_text(encoding="utf-8")
        self.assertIn(DEFAULT_BASE_COMMIT, rendered)
        self.assertIn("0.0 | 1.0 | 2/2 | 2.5 | 7.0", rendered)
        self.assertIn("IN PROGRESS", rendered)

    def test_patch_paths_reject_escape_and_symlink_patches(self):
        patch = (
            "diff --git a/src/click/core.py b/src/click/core.py\n"
            "--- a/src/click/core.py\n+++ b/src/click/core.py\n"
        )
        _check_patch_paths(patch, "src/click/")
        with self.assertRaises(GenerationError):
            _check_patch_paths(
                patch.replace("src/click/core.py", "src/click/../../outside.py"),
                "src/click/",
            )
        with self.assertRaises(GenerationError):
            _check_patch_paths(
                patch.replace("--- a/src/click/core.py", "new file mode 120000\n--- a/src/click/core.py"),
                "src/click/",
            )

    def test_solution_patch_parser_removes_leading_prose_and_requires_a_diff(self):
        patch = "diff --git a/src/click/core.py b/src/click/core.py\n--- a/src/click/core.py\n"
        self.assertEqual(_solution_patch("Here is the patch:\n" + patch), patch.strip())
        classic_patch = "--- a/src/click/core.py\n+++ b/src/click/core.py\n@@ -1 +1 @@\n"
        self.assertEqual(
            _solution_patch(classic_patch),
            ("diff --git a/src/click/core.py b/src/click/core.py\n" + classic_patch).strip(),
        )
        with self.assertRaises(GenerationError):
            _solution_patch("The feature is already implemented.")

    def test_solution_patch_recounts_valid_unified_diff_hunks(self):
        context = " " * 32 + "unchanged\n"
        patch = (
            "diff --git a/src/click/types.py b/src/click/types.py\n"
            "--- a/src/click/types.py\n"
            "+++ b/src/click/types.py\n"
            "@@ -1,8 +1,9 @@\n"
            "-old\n"
            "+new\n"
            + context
            + "+added\n"
        )
        normalized = _solution_patch(patch)
        self.assertIn("@@ -1,2 +1,3 @@", normalized)
        self.assertIn(context, normalized)

    def test_patch_check_canonicalizes_wrong_hunk_counts_in_isolated_clone(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            source = repo / "src/click/types.py"
            source.parent.mkdir(parents=True)
            source.write_text("old\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "factory@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Task Factory Test"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "baseline"], check=True)
            patch = (
                "diff --git a/src/click/types.py b/src/click/types.py\n"
                "--- a/src/click/types.py\n"
                "+++ b/src/click/types.py\n"
                "@@ -1,3 +1,4 @@\n"
                "-old\n"
                "+new\n"
            )

            canonical = _check_patch(repo, patch, "src/click/")

            self.assertRegex(canonical, r"@@ -1(?:,1)? \+1(?:,1)? @@")
            self.assertEqual(source.read_text(encoding="utf-8"), "old\n")
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as file:
                file.write(canonical)
                file.flush()
                subprocess.run(
                    ["git", "apply", "--check", file.name],
                    cwd=repo,
                    check=True,
                )

    def test_source_changes_generate_solution_and_mutant_patches(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            source = repo / "src/click/types.py"
            source.parent.mkdir(parents=True)
            source.write_text(
                "class ParamType:\n"
                "    def convert(self, value):\n"
                "        return 'old'\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "factory@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Task Factory Test"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "baseline"], check=True)

            solution = _changes_to_patch(
                repo,
                [{
                    "path": "src/click/types.py",
                    "symbol": "click.types.ParamType.get_message",
                    "new_source": "def get_message(self):\n    return 'new'",
                }],
                allowed_prefix="src/click/",
            )
            mutant = _changes_to_patch(
                repo,
                [{
                    "path": "src/click/types.py",
                    "symbol": "click.types.ParamType.get_message",
                    "new_source": "def get_message(self):\n    return 'broken'",
                }],
                allowed_prefix="src/click/",
                base_patch=solution,
            )

            self.assertIn("+    def get_message(self):", solution)
            self.assertIn("-        return 'new'", mutant)
            self.assertEqual(
                source.read_text(encoding="utf-8"),
                "class ParamType:\n    def convert(self, value):\n        return 'old'\n",
            )
            subprocess.run(["git", "apply"], cwd=repo, input=solution, text=True, check=True)
            subprocess.run(["git", "apply"], cwd=repo, input=mutant, text=True, check=True)
            self.assertEqual(
                source.read_text(encoding="utf-8"),
                "class ParamType:\n"
                "    def convert(self, value):\n"
                "        return 'old'\n"
                "\n"
                "    def get_message(self):\n"
                "        return 'broken'\n",
            )

    def test_invalid_replacement_feedback_explains_single_symbol_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "types.py"
            source.write_text(
                "class IterableParamType:\n    pass\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                GenerationError,
                r"exactly one top-level.*Include no imports or other top-level statements",
            ):
                _replace_ast_symbol(
                    source,
                    "IterableParamType",
                    "from collections.abc import Iterable\n"
                    "class IterableParamType:\n    pass\n",
                )

    def test_instruction_without_heading_gets_a_title_heading(self):
        self.assertEqual(
            _markdown_instruction("Specify accepted values and errors.", "Typed values"),
            "# Typed values\n\nSpecify accepted values and errors.",
        )
        self.assertEqual(
            _markdown_instruction("# Requirements\n\nDetails.", "Ignored title"),
            "# Requirements\n\nDetails.",
        )

    def test_pytest_node_ids_include_test_class_methods(self):
        tree = ast.parse(
            "def test_top_level():\n    pass\n\n"
            "class TestParameter:\n"
            "    def test_valid(self):\n        pass\n"
            "    def test_invalid(self):\n        pass\n"
        )

        names, node_ids = _pytest_test_nodes(tree)

        self.assertEqual(names, ["test_top_level", "test_valid", "test_invalid"])
        self.assertEqual(
            node_ids,
            [
                "test_top_level",
                "TestParameter::test_valid",
                "TestParameter::test_invalid",
            ],
        )

    def test_model_provider_failures_are_reported_as_generation_errors(self):
        module = types.ModuleType("codementor.services.gemini_service")

        class FakeUnavailable(Exception):
            pass

        async def generate_text(*args, **kwargs):
            raise FakeUnavailable("No configured provider is available.")

        module.AIUnavailable = FakeUnavailable
        module.generate_text = generate_text
        with patch.dict(sys.modules, {module.__name__: module}):
            with self.assertRaisesRegex(GenerationError, "No configured provider"):
                _call_model("system", "prompt")

    def test_ollama_requests_structured_json_when_json_mode_is_enabled(self):
        from codementor.services import gemini_service

        provider = gemini_service.Provider("ollama", "qwen2.5-coder:7b", None, "ollama", "server")
        response = MagicMock()
        response.json.return_value = {"message": {"content": '{"tasks": []}'}}
        client = MagicMock()
        client.post = AsyncMock(return_value=response)
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        with (
            patch.object(gemini_service, "providers", return_value=[provider]),
            patch.object(gemini_service.httpx, "AsyncClient", return_value=client),
            patch.object(gemini_service, "OLLAMA_CONTEXT_SIZE", 8192),
        ):
            result = asyncio.run(
                gemini_service.generate_text("system", "prompt", json_mode=True)
            )

        self.assertEqual(result, '{"tasks": []}')
        url = client.post.call_args.args[0]
        request = client.post.call_args.kwargs["json"]
        self.assertTrue(url.endswith("/api/chat"))
        self.assertEqual(request["format"], "json")
        self.assertEqual(request["options"]["num_ctx"], 8192)

    def test_idea_generation_requires_all_distinct_axes(self):
        examples = (
            ("Typed values", "Accept and convert a bounded date parameter"),
            ("Fallback dispatch", "Route unrecognized subcommands to a configurable handler"),
            ("Environment precedence", "Resolve competing variable names using explicit priority"),
            ("Help sections", "Group options into caller-defined presentation sections"),
            ("Prompt confirmation", "Retry interactive input after a rejected choice"),
        )
        payload = {
            "tasks": [
                {
                    "axis": axis,
                    "title": examples[index][0],
                    "idea": examples[index][1],
                }
                for index, axis in enumerate(TASK_AXES)
            ]
        }
        ideas = generate_ideas(self.make_profile(), model_call=lambda *_: json.dumps(payload))
        self.assertEqual([idea["axis"] for idea in ideas], list(TASK_AXES))

        selected = TASK_AXES[1]
        single_payload = {
            "tasks": [
                {
                    "axis": selected,
                    "title": "Alias resolution",
                    "idea": "Resolve command aliases consistently in nested groups",
                }
            ]
        }
        single_idea = generate_ideas(
            self.make_profile(),
            axes=(selected,),
            model_call=lambda *_: json.dumps(single_payload),
        )
        self.assertEqual([idea["axis"] for idea in single_idea], [selected])

        payload["tasks"][1]["axis"] = payload["tasks"][0]["axis"]
        with self.assertRaises(GenerationError):
            generate_ideas(self.make_profile(), model_call=lambda *_: json.dumps(payload))

    def test_packager_emits_harbor_manifest_and_pinned_baseline(self):
        from task_factory.generator import TaskDraft

        draft = TaskDraft(
            task_id="type-validation-example",
            title="A new value type",
            axis=TASK_AXES[0],
            instruction="# Requirement\n\nSupport the specified input behavior.",
            solution_patch=(
                "diff --git a/src/click/types.py b/src/click/types.py\n"
                "--- a/src/click/types.py\n"
                "+++ b/src/click/types.py\n"
                "@@ -1,2 +1,2 @@\n-old\n+new\n \n"
            ),
            test_source="def test_accepts_value():\n    assert True\n\ndef test_rejects_value():\n    assert True\n",
            feature_test_ids=(
                "test_feature_type-validation-example.py::test_accepts_value",
                "test_feature_type-validation-example.py::test_rejects_value",
            ),
            mutants=(),
        )
        with tempfile.TemporaryDirectory() as temporary:
            task = write_task_package(Path(temporary), self.make_profile(), draft)
            manifest = json.loads((task / "tests/fail_to_pass.json").read_text())
            regression = json.loads((task / "tests/pass_to_pass.json").read_text())
            toml = (task / "task.toml").read_text()
            dockerfile = (task / "environment/Dockerfile").read_text()
            test_driver = (task / "tests/run_tests.py").read_text()
            solve_script = (task / "solution/solve.sh").read_text()
            self.assertEqual(len(manifest), 2)
            self.assertEqual(regression, ["tests/test_cli.py::test_cli"])
            self.assertIn(DEFAULT_BASE_COMMIT, toml)
            self.assertIn("base_commit", toml)
            self.assertNotIn("artifacts =", toml)
            self.assertIn(DEFAULT_BASE_COMMIT, dockerfile)
            self.assertTrue((task / "solution/solve.sh").stat().st_mode & 0o111)
            self.assertIn("/logs/verifier/reward.txt", test_driver)
            self.assertIn("/logs/artifacts/solution.patch", solve_script)
            self.assertIn("counts[\"passed\"] >= minimum_count", test_driver)
            self.assertTrue((task / "solution/fix.patch").read_text().endswith("+new\n \n"))

    def test_pytest_summary_classifies_passes_skips_assertions_and_errors(self):
        from task_factory.packager import render_test_driver

        with tempfile.TemporaryDirectory() as temporary:
            runner = Path(temporary) / "run_tests.py"
            runner.write_text(render_test_driver(), encoding="utf-8")
            run_pytest = runpy.run_path(str(runner))["run_pytest"]
            cases = (
                ("59 passed in 0.06s\n", 59, True, False),
                ("59 passed in 0.06s\n", 1, True, False),
                ("1 passed, 1 skipped in 0.06s\n", 1, False, False),
                ("1 failed in 0.06s\n", 1, False, True),
                ("1 error in 0.06s\n", 1, False, False),
            )
            for output, expected_count, expected_passed, expected_failure in cases:
                with self.subTest(output=output):
                    completed = subprocess.CompletedProcess(
                        args=[], returncode=0 if expected_passed else 1, stdout=output
                    )
                    with patch("subprocess.run", return_value=completed):
                        actual = run_pytest(["tests/test_sample.py"], "sample", expected_count)
                    self.assertEqual(actual, (expected_passed, expected_failure))

    def test_regressions_allow_only_preexisting_skip_and_xfail_outcomes(self):
        from task_factory.packager import render_test_driver

        with tempfile.TemporaryDirectory() as temporary:
            runner = Path(temporary) / "run_tests.py"
            runner.write_text(render_test_driver(), encoding="utf-8")
            run_pytest = runpy.run_path(str(runner))["run_pytest"]
            output = "2 passed, 1 skipped, 1 xfailed in 0.06s\n"
            result = subprocess.CompletedProcess(args=[], returncode=0, stdout=output)
            with patch("subprocess.run", return_value=result):
                self.assertEqual(
                    run_pytest(
                        ["a", "b", "c", "d"],
                        "regression",
                        1,
                        allow_expected_skips=True,
                        expected_total=4,
                    ),
                    (True, False),
                )

            failing = subprocess.CompletedProcess(
                args=[],
                returncode=1,
                stdout="2 passed, 1 failed, 1 skipped in 0.06s\n",
            )
            with patch("subprocess.run", return_value=failing):
                self.assertEqual(
                    run_pytest(
                        ["a", "b", "c", "d"],
                        "regression",
                        1,
                        allow_expected_skips=True,
                        expected_total=4,
                    ),
                    (False, True),
                )

    def test_isolated_result_parser_requires_a_structured_summary(self):
        parsed = _task_result(
            'TASK_FACTORY_RESULT={"regression_ok": true, "passed_features": 0, '
            '"failed_features": 2, "error_features": 0, "feature_count": 2, "reward": 0.0}'
        )
        self.assertEqual(parsed["failed_features"], 2)
        with self.assertRaises(RuntimeError):
            _task_result("pytest failed without producing the result summary")
        self.assertEqual(
            _rewards_from_json({"trials": [{"verifier_result": {"reward": 1.0}}]}),
            [1.0],
        )


if __name__ == "__main__":
    unittest.main()
