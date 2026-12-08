"""State and local-only Harbor runner for the task factory inspector."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import reflex as rx

from codementor.services.task_factory_dispatch_service import (
    TaskFactoryDispatchError,
    dispatch_task_generation,
    task_factory_generation_enabled,
)
from codementor.services.task_factory_ui_service import (
    REPOSITORY_ROOT,
    build_harbor_command,
    can_run_harbor_locally,
    harbor_execution_mode,
    list_harbor_logs,
    list_tasks,
    read_harbor_log,
    read_harbor_lint_report,
    read_task_file,
    read_validation_report,
)

_HARBOR_RUN_LOCK = asyncio.Lock()
_TASK_FACTORY_DISPATCH_LOCK = asyncio.Lock()
_HARBOR_TIMEOUT_SECONDS = 45 * 60
_MAX_LIVE_LOG_CHARS = 64_000


async def _stop_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        process.kill()
    except ProcessLookupError:
        pass
    await process.wait()


class TaskFactoryState(rx.State):
    tasks: list[str] = []
    selected_task: str = ""
    instruction_md: str = ""
    task_manifest: str = ""
    patch_diff: str = ""
    report_md: str = ""
    harbor_lint_report: str = ""
    saved_log_paths: list[str] = []
    selected_saved_log: str = ""
    saved_log_content: str = ""
    live_logs: str = ""
    is_running: bool = False
    docker_ready: bool = False
    runner_mode: str = "Local Read-Only Mode"
    last_exit_code: int = -1
    run_status: str = "Idle"
    generation_enabled: bool = False
    generation_dispatching: bool = False
    generation_status: str = "Idle"
    generation_message: str = ""
    generation_request_id: str = ""
    generation_workflow_url: str = ""

    def _load_selected_task(self, task_name: str) -> None:
        self.selected_task = task_name
        self.instruction_md = read_task_file(task_name, "instruction.md")
        self.task_manifest = read_task_file(task_name, "task.toml")
        self.patch_diff = read_task_file(task_name, "solution/fix.patch")
        self.saved_log_paths = list_harbor_logs(task_name)
        self.selected_saved_log = (
            self.saved_log_paths[0] if self.saved_log_paths else ""
        )
        self.saved_log_content = (
            read_harbor_log(task_name, self.selected_saved_log)
            if self.selected_saved_log
            else "No saved Harbor evidence is available for this task."
        )

    @rx.event
    def load_page(self) -> None:
        self.tasks = list_tasks()
        self.docker_ready = can_run_harbor_locally()
        self.runner_mode = harbor_execution_mode()
        self.generation_enabled = task_factory_generation_enabled()
        self.report_md = read_validation_report()
        self.harbor_lint_report = read_harbor_lint_report()
        selected_task = (
            self.selected_task
            if self.selected_task in self.tasks
            else self.tasks[0] if self.tasks else ""
        )
        if selected_task:
            self._load_selected_task(selected_task)
        else:
            self.selected_task = ""
            self.instruction_md = "No task packages found."
            self.task_manifest = ""
            self.patch_diff = ""
            self.saved_log_paths = []
            self.selected_saved_log = ""
            self.saved_log_content = ""

    @rx.event
    def select_task(self, task_name: str) -> None:
        self.tasks = list_tasks()
        if task_name not in self.tasks:
            self.selected_task = ""
            self.instruction_md = "Invalid task."
            self.task_manifest = ""
            self.patch_diff = ""
            self.saved_log_paths = []
            self.selected_saved_log = ""
            self.saved_log_content = ""
            return
        self._load_selected_task(task_name)

    @rx.event
    def select_saved_log(self, rel_path: str) -> None:
        if rel_path not in self.saved_log_paths:
            self.saved_log_content = "Harbor evidence file not found or not allowed."
            return
        self.selected_saved_log = rel_path
        self.saved_log_content = read_harbor_log(self.selected_task, rel_path)

    @rx.event(background=True)
    async def start_task_generation(self, form_data: dict[str, Any]) -> None:
        async with self:
            if self.generation_dispatching:
                return
            request_id = uuid.uuid4().hex
            axis_value = form_data.get("axis", "")
            token_value = form_data.get("admin_token", "")
            axis = axis_value if isinstance(axis_value, str) else ""
            admin_token = token_value if isinstance(token_value, str) else ""
            self.generation_dispatching = True
            self.generation_status = "Submitting"
            self.generation_message = "Checking access and submitting the task request..."
            self.generation_request_id = request_id
            self.generation_workflow_url = ""

        try:
            async with _TASK_FACTORY_DISPATCH_LOCK:
                dispatch = await dispatch_task_generation(
                    axis=axis,
                    request_id=request_id,
                    admin_token=admin_token,
                )
        except TaskFactoryDispatchError as exc:
            async with self:
                self.generation_status = "Failed"
                self.generation_message = str(exc)
        else:
            async with self:
                self.generation_status = "Dispatched"
                self.generation_message = (
                    "GitHub Actions accepted the request. If validation succeeds, the package "
                    "and Harbor evidence will be available as a workflow artifact for 30 days."
                )
                self.generation_workflow_url = dispatch.workflow_url
        finally:
            async with self:
                self.generation_dispatching = False

    async def _stream_harbor_output(
        self,
        process: asyncio.subprocess.Process,
    ) -> int:
        if process.stdout is None:
            raise RuntimeError("Harbor process did not provide an output stream.")
        async for raw_line in process.stdout:
            line = raw_line.decode("utf-8", errors="replace")
            async with self:
                self.live_logs = (
                    self.live_logs + line
                )[-_MAX_LIVE_LOG_CHARS:]
        return await process.wait()

    @rx.event(background=True)
    async def run_harbor_check(self, mode: str) -> None:
        async with self:
            if self.is_running:
                return
            self.docker_ready = can_run_harbor_locally()
            self.runner_mode = harbor_execution_mode()
            task_name = self.selected_task
            if not self.docker_ready:
                self.live_logs = (
                    "Live Harbor execution is disabled. Run this page locally "
                    "with Docker and Harbor; hosted deployments are read-only."
                )
                self.run_status = "Read-only"
                return
            if task_name not in list_tasks():
                self.live_logs = "Select a valid task before starting Harbor."
                self.run_status = "Error"
                return

        if _HARBOR_RUN_LOCK.locked():
            async with self:
                self.live_logs = "Another Harbor check is already running on this server."
                self.run_status = "Busy"
            return

        await _HARBOR_RUN_LOCK.acquire()
        process: asyncio.subprocess.Process | None = None
        try:
            try:
                command = build_harbor_command(task_name, mode)
            except (RuntimeError, ValueError) as exc:
                async with self:
                    self.live_logs = f"Cannot start Harbor check: {exc}"
                    self.run_status = "Error"
                return

            async with self:
                if self.selected_task != task_name:
                    self.live_logs = "Task selection changed; start the check again."
                    self.run_status = "Cancelled"
                    return
                self.is_running = True
                self.last_exit_code = -1
                self.run_status = "Running"
                self.live_logs = (
                    f"$ {' '.join(command)}\n\n"
                )

            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=REPOSITORY_ROOT,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            exit_code = await asyncio.wait_for(
                self._stream_harbor_output(process),
                timeout=_HARBOR_TIMEOUT_SECONDS,
            )

            async with self:
                self.last_exit_code = exit_code
                self.run_status = "Succeeded" if exit_code == 0 else "Failed"
                self.live_logs += f"\n--- Finished with exit code {exit_code} ---\n"
                self.saved_log_paths = list_harbor_logs(task_name)
                if self.selected_saved_log not in self.saved_log_paths:
                    self.selected_saved_log = (
                        self.saved_log_paths[0] if self.saved_log_paths else ""
                    )
                self.saved_log_content = (
                    read_harbor_log(task_name, self.selected_saved_log)
                    if self.selected_saved_log
                    else "No saved Harbor evidence is available for this task."
                )
        except asyncio.TimeoutError:
            if process is not None:
                await _stop_process(process)
            async with self:
                self.last_exit_code = -1
                self.run_status = "Timed out"
                self.live_logs = (
                    self.live_logs
                    + f"\nHarbor check exceeded {_HARBOR_TIMEOUT_SECONDS} seconds and was stopped.\n"
                )[-_MAX_LIVE_LOG_CHARS:]
        except (OSError, RuntimeError) as exc:
            if process is not None:
                await _stop_process(process)
            async with self:
                self.last_exit_code = -1
                self.run_status = "Failed to launch"
                self.live_logs = f"{self.live_logs}\nCould not launch Harbor: {exc}\n"
        except asyncio.CancelledError:
            if process is not None:
                await _stop_process(process)
            async with self:
                self.last_exit_code = -1
                self.run_status = "Cancelled"
                self.live_logs += "\nHarbor check was cancelled.\n"
            raise
        finally:
            _HARBOR_RUN_LOCK.release()
            async with self:
                self.is_running = False
