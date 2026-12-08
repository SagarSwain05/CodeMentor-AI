import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codementor.services import task_factory_ui_service as service


class TaskFactoryUIServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.tasks_dir = self.root / "output" / "tasks"
        self.harbor_dir = self.root / "validation" / "harbor"
        self.task_dir = self.tasks_dir / "example-task"
        self.task_dir.mkdir(parents=True)
        (self.task_dir / "task.toml").write_text("name = 'example-task'\n")
        (self.task_dir / "instruction.md").write_text("Task instructions\n")
        solution_dir = self.task_dir / "solution"
        solution_dir.mkdir()
        (solution_dir / "fix.patch").write_text("--- a/file\n+++ b/file\n")
        self.patches = [
            patch.object(service, "TASKS_DIR", self.tasks_dir),
            patch.object(service, "REPORT_PATH", self.tasks_dir / "validation_report.md"),
            patch.object(service, "HARBOR_DIR", self.harbor_dir),
            patch.object(service, "REPOSITORY_ROOT", self.root),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def test_lists_only_directories_with_task_manifests(self):
        (self.tasks_dir / "not-a-package").mkdir()
        outside = self.root / "outside-task"
        outside.mkdir()
        (outside / "task.toml").write_text("name = 'outside'\n")
        (self.tasks_dir / "linked-task").symlink_to(outside, target_is_directory=True)

        self.assertEqual(service.list_tasks(), ["example-task"])

    def test_task_file_reads_reject_traversal_and_symlinks(self):
        secret = self.root / "secret.txt"
        secret.write_text("not task content")
        (self.task_dir / "secret-link").symlink_to(secret)

        self.assertEqual(
            service.read_task_file("example-task", "instruction.md"),
            "Task instructions\n",
        )
        self.assertIn("unsafe path", service.read_task_file("example-task", "../secret.txt"))
        self.assertIn("unsafe path", service.read_task_file("example-task", "secret-link"))
        self.assertEqual(service.read_task_file("../outside-task", "task.toml"), "Invalid task.")

    def test_report_and_allowlisted_harbor_logs_are_readable(self):
        service.REPORT_PATH.write_text("# Validation\n")
        self.harbor_dir.mkdir(parents=True)
        (self.harbor_dir / "lint.json").write_text("[]\n")
        run_dir = self.harbor_dir / "example-task" / "nop" / "run-1" / "verifier"
        run_dir.mkdir(parents=True)
        (run_dir / "reward.txt").write_text("0.0\n")
        (run_dir / "test-stdout.txt").write_text("baseline result\n")
        (run_dir / "config.json").write_text('{"ignored": true}\n')

        log_path = "nop/run-1/verifier/reward.txt"
        self.assertEqual(service.read_validation_report(), "# Validation\n")
        self.assertEqual(service.read_harbor_lint_report(), "[]\n")
        self.assertEqual(service.list_harbor_logs("example-task"), [
            "nop/run-1/verifier/reward.txt",
            "nop/run-1/verifier/test-stdout.txt",
        ])
        self.assertEqual(service.read_harbor_log("example-task", log_path), "0.0\n")
        self.assertIn(
            "not allowed",
            service.read_harbor_log("example-task", "../secret.txt"),
        )

    def test_cloud_runtime_never_enables_local_harbor_execution(self):
        with (
            patch.dict(
                "os.environ",
                {
                    "FLY_APP_NAME": "codementor-ai",
                    "TASK_FACTORY_ENABLE_HARBOR_RUNNER": "1",
                },
                clear=True,
            ),
            patch.object(service.shutil, "which", return_value="/usr/bin/tool"),
        ):
            self.assertFalse(service.can_run_harbor_locally())
            self.assertEqual(service.harbor_execution_mode(), "Cloud Read-Only Mode")

    def test_local_harbor_execution_requires_explicit_opt_in_and_binaries(self):
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(service.shutil, "which", side_effect=lambda name: f"/bin/{name}"),
        ):
            self.assertFalse(service.can_run_harbor_locally())
            self.assertEqual(service.harbor_execution_mode(), "Local Runner Disabled")

        with (
            patch.dict(
                "os.environ",
                {"TASK_FACTORY_ENABLE_HARBOR_RUNNER": "1"},
                clear=True,
            ),
            patch.object(service.shutil, "which", side_effect=lambda name: f"/bin/{name}"),
        ):
            self.assertTrue(service.can_run_harbor_locally())
            self.assertEqual(service.harbor_execution_mode(), "Local Docker Mode")
            command = service.build_harbor_command("example-task", "oracle")
            lint_command = service.build_harbor_command("example-task", "lint")
            nop_command = service.build_harbor_command("example-task", "nop")

        self.assertEqual(command[1:6], [
            "run",
            "-p",
            str(self.task_dir.resolve()),
            "-a",
            "oracle",
        ])
        self.assertIn("--no-delete", command)
        self.assertEqual(
            lint_command,
            ["/bin/harbor", "lint", str(self.task_dir.resolve())],
        )
        self.assertIn("nop", nop_command)

    def test_harbor_command_rejects_untrusted_task_and_mode(self):
        with patch.object(service, "can_run_harbor_locally", return_value=True):
            with self.assertRaises(ValueError):
                service.build_harbor_command("../outside-task", "oracle")
            with self.assertRaises(ValueError):
                service.build_harbor_command("example-task", "echo injected")


if __name__ == "__main__":
    unittest.main()
