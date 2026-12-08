"""Task package inspector and local Harbor validation page."""

import reflex as rx

from codementor.components.navbar import navbar, notification_toast
from codementor.components.theme import COLORS
from codementor.states.task_factory_state import TaskFactoryState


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
