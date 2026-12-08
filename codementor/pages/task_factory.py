"""Task package inspector and local Harbor validation page."""

import reflex as rx

from codementor.components.navbar import navbar, notification_toast
from codementor.components.theme import COLORS
from codementor.states.task_factory_state import TaskFactoryState
from task_factory.config import TASK_AXES


def _task_button(task_name: str) -> rx.Component:
    active = TaskFactoryState.selected_task == task_name
    return rx.button(
        task_name,
        on_click=TaskFactoryState.select_task(task_name),
        disabled=TaskFactoryState.is_running,
        width="100%",
        justify_content="flex-start",
        text_align="left",
        white_space="normal",
        word_break="break-word",
        background=rx.cond(active, COLORS["bg_tertiary"], "transparent"),
        color=rx.cond(active, COLORS["text_primary"], COLORS["text_secondary"]),
        border="1px solid",
        border_color=rx.cond(active, COLORS["accent_blue"], COLORS["border"]),
        _hover={"background": COLORS["bg_tertiary"]},
    )


def _saved_log_button(path: str) -> rx.Component:
    active = TaskFactoryState.selected_saved_log == path
    return rx.button(
        path,
        on_click=TaskFactoryState.select_saved_log(path),
        width="100%",
        justify_content="flex-start",
        text_align="left",
        white_space="normal",
        word_break="break-all",
        background=rx.cond(active, COLORS["bg_tertiary"], "transparent"),
        color=rx.cond(active, COLORS["text_primary"], COLORS["text_secondary"]),
        variant="ghost",
        size="1",
    )


def _actions() -> rx.Component:
    buttons_disabled = rx.cond(
        TaskFactoryState.docker_ready,
        TaskFactoryState.is_running,
        True,
    )
    return rx.hstack(
        rx.badge(
            TaskFactoryState.runner_mode,
            color_scheme=rx.cond(
                TaskFactoryState.docker_ready,
                "green",
                "gray",
            ),
            variant="soft",
        ),
        rx.spacer(),
        rx.button(
            "Run Lint",
            on_click=TaskFactoryState.run_harbor_check("lint"),
            disabled=buttons_disabled,
            variant="outline",
        ),
        rx.button(
            "Run NOP (0.0)",
            on_click=TaskFactoryState.run_harbor_check("nop"),
            disabled=buttons_disabled,
            variant="outline",
        ),
        rx.button(
            "Run Oracle (1.0)",
            on_click=TaskFactoryState.run_harbor_check("oracle"),
            disabled=buttons_disabled,
            color_scheme="green",
        ),
        rx.button(
            "Refresh",
            on_click=TaskFactoryState.load_page,
            disabled=TaskFactoryState.is_running,
            variant="ghost",
        ),
        width="100%",
        wrap="wrap",
        align="center",
        padding="12px",
        background=COLORS["bg_secondary"],
        border=f"1px solid {COLORS['border']}",
        border_radius="8px",
    )


def _generation_panel() -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.hstack(
                rx.heading(
                    "Generate a new task",
                    size="4",
                    color=COLORS["text_primary"],
                ),
                rx.badge(
                    "GitHub Actions worker",
                    color_scheme="blue",
                    variant="soft",
                ),
                spacing="2",
                align="center",
                wrap="wrap",
            ),
            rx.text(
                "Choose one Click feature axis. The hosted worker generates and validates "
                "one task; its package and Harbor logs are saved as a workflow artifact.",
                color=COLORS["text_secondary"],
                font_size="13px",
            ),
            rx.form(
                rx.hstack(
                    rx.select(
                        list(TASK_AXES),
                        name="axis",
                        default_value=TASK_AXES[0],
                        width="100%",
                    ),
                    rx.input(
                        name="admin_token",
                        type="password",
                        required=True,
                        placeholder="Task Factory admin token",
                        width="100%",
                        background=COLORS["bg_primary"],
                        border_color=COLORS["border"],
                        color=COLORS["text_primary"],
                    ),
                    rx.button(
                        "Generate and validate",
                        type="submit",
                        disabled=rx.cond(
                            TaskFactoryState.generation_enabled,
                            TaskFactoryState.generation_dispatching,
                            True,
                        ),
                        color_scheme="blue",
                        flex_shrink="0",
                    ),
                    width="100%",
                    wrap="wrap",
                    align="center",
                ),
                on_submit=TaskFactoryState.start_task_generation,
                reset_on_submit=True,
                width="100%",
            ),
            rx.cond(
                TaskFactoryState.generation_enabled,
                rx.text(
                    "Protected by the configured admin token. Model-provider keys are kept "
                    "in GitHub Actions secrets and are never sent by the browser; at least "
                    "one provider key is required there.",
                    color=COLORS["text_muted"],
                    font_size="11px",
                ),
                rx.text(
                    "Generation is disabled until TASK_FACTORY_ADMIN_TOKEN and "
                    "TASK_FACTORY_GITHUB_TOKEN are configured on the app backend.",
                    color=COLORS["text_muted"],
                    font_size="11px",
                ),
            ),
            rx.cond(
                TaskFactoryState.generation_status != "Idle",
                rx.vstack(
                    rx.hstack(
                        rx.badge(
                            TaskFactoryState.generation_status,
                            color_scheme=rx.cond(
                                TaskFactoryState.generation_status == "Dispatched",
                                "green",
                                rx.cond(
                                    TaskFactoryState.generation_status == "Failed",
                                    "red",
                                    "blue",
                                ),
                            ),
                            variant="soft",
                        ),
                        rx.text(
                            "Request:",
                            color=COLORS["text_muted"],
                            font_size="11px",
                        ),
                        rx.code(
                            TaskFactoryState.generation_request_id,
                            font_size="11px",
                        ),
                        spacing="2",
                        align="center",
                        wrap="wrap",
                    ),
                    rx.text(
                        TaskFactoryState.generation_message,
                        color=COLORS["text_secondary"],
                        font_size="12px",
                    ),
                    rx.cond(
                        TaskFactoryState.generation_workflow_url != "",
                        rx.link(
                            "Open GitHub Actions",
                            href=TaskFactoryState.generation_workflow_url,
                            color=COLORS["accent_blue"],
                            text_decoration="underline",
                        ),
                        rx.box(),
                    ),
                    align="start",
                    width="100%",
                ),
                rx.box(),
            ),
            spacing="3",
            align="stretch",
            width="100%",
        ),
        padding="14px",
        background=COLORS["bg_secondary"],
        border=f"1px solid {COLORS['border']}",
        border_radius="8px",
        width="100%",
    )


def _workspace() -> rx.Component:
    return rx.tabs.root(
        rx.tabs.list(
            rx.tabs.trigger("Instruction", value="instruction"),
            rx.tabs.trigger("Task Manifest", value="manifest"),
            rx.tabs.trigger("Reference Patch", value="patch"),
            rx.tabs.trigger("Validation Report", value="report"),
            rx.tabs.trigger("Harbor Lint", value="lint"),
            rx.tabs.trigger("Saved Harbor Evidence", value="saved"),
            rx.tabs.trigger("Live Logs", value="live"),
        ),
        rx.tabs.content(
            rx.scroll_area(
                rx.markdown(TaskFactoryState.instruction_md),
                height="64vh",
                padding="16px",
            ),
            value="instruction",
        ),
        rx.tabs.content(
            rx.code_block(
                TaskFactoryState.task_manifest,
                language="toml",
                can_copy=True,
                font_size="12px",
            ),
            value="manifest",
        ),
        rx.tabs.content(
            rx.code_block(
                TaskFactoryState.patch_diff,
                language="diff",
                can_copy=True,
                font_size="12px",
            ),
            value="patch",
        ),
        rx.tabs.content(
            rx.scroll_area(
                rx.markdown(TaskFactoryState.report_md),
                height="64vh",
                padding="16px",
            ),
            value="report",
        ),
        rx.tabs.content(
            rx.code_block(
                TaskFactoryState.harbor_lint_report,
                language="json",
                can_copy=True,
                font_size="12px",
            ),
            value="lint",
        ),
        rx.tabs.content(
            rx.hstack(
                rx.scroll_area(
                    rx.vstack(
                        rx.foreach(TaskFactoryState.saved_log_paths, _saved_log_button),
                        spacing="1",
                        width="100%",
                    ),
                    width="34%",
                    height="64vh",
                    padding="8px",
                ),
                rx.scroll_area(
                    rx.code_block(
                        TaskFactoryState.saved_log_content,
                        language="log",
                        can_copy=True,
                        font_size="11px",
                    ),
                    width="66%",
                    height="64vh",
                    padding="8px",
                ),
                align="start",
                width="100%",
            ),
            value="saved",
        ),
        rx.tabs.content(
            rx.vstack(
                rx.hstack(
                    rx.text("Status:", color=COLORS["text_muted"]),
                    rx.text(TaskFactoryState.run_status, color=COLORS["text_secondary"]),
                    rx.text("Exit code:", color=COLORS["text_muted"]),
                    rx.text(TaskFactoryState.last_exit_code, color=COLORS["text_secondary"]),
                    spacing="2",
                ),
                rx.code_block(
                    TaskFactoryState.live_logs,
                    language="log",
                    can_copy=True,
                    font_size="12px",
                ),
                width="100%",
                height="64vh",
            ),
            value="live",
        ),
        default_value="instruction",
        width="100%",
    )


def task_factory() -> rx.Component:
    return rx.box(
        navbar(),
        notification_toast(),
        rx.box(
            rx.vstack(
                rx.hstack(
                    rx.vstack(
                        rx.heading(
                            "Coding Task Factory",
                            color=COLORS["text_primary"],
                            size="7",
                        ),
                        rx.text(
                            "Inspect the generated Click tasks and their validation evidence.",
                            color=COLORS["text_secondary"],
                            font_size="14px",
                        ),
                        spacing="1",
                        align="start",
                    ),
                    rx.spacer(),
                    rx.badge(
                        "Harbor 0.25.x",
                        color_scheme="blue",
                        variant="soft",
                    ),
                    width="100%",
                    align="center",
                ),
                rx.hstack(
                    rx.vstack(
                        rx.text(
                            "TASK PACKAGES",
                            color=COLORS["text_muted"],
                            font_size="11px",
                            font_weight="700",
                            letter_spacing="0.8px",
                        ),
                        rx.foreach(TaskFactoryState.tasks, _task_button),
                        spacing="2",
                        width="100%",
                        max_width="280px",
                        min_width="220px",
                        flex_shrink="0",
                        align="stretch",
                    ),
                    rx.vstack(
                        _actions(),
                        _generation_panel(),
                        _workspace(),
                        spacing="3",
                        width="100%",
                        min_width="0",
                        align="stretch",
                    ),
                    spacing="4",
                    align="start",
                    width="100%",
                ),
                spacing="4",
                width="100%",
                max_width="1440px",
                margin="0 auto",
                padding="24px",
            ),
            margin_top="56px",
            min_height="calc(100vh - 56px)",
        ),
        background=COLORS["bg_primary"],
        color=COLORS["text_primary"],
        min_height="100vh",
        on_mount=TaskFactoryState.load_page,
    )
