"""Dispatch task generation to the repository's isolated GitHub Actions worker."""

from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass

import httpx

from task_factory.config import TASK_AXES

GITHUB_REPOSITORY = "SagarSwain05/CodeMentor-AI"
WORKFLOW_FILE = "task-factory-generate.yml"
DEFAULT_REF = "main"
GITHUB_API = "https://api.github.com"


class TaskFactoryDispatchError(RuntimeError):
    """A safe, user-facing task-generation dispatch error."""


@dataclass(frozen=True)
class WorkflowDispatch:
    request_id: str
    workflow_url: str


def task_factory_generation_enabled() -> bool:
    """Return whether both server-side credentials required for dispatch exist."""
    return bool(
        os.environ.get("TASK_FACTORY_ADMIN_TOKEN")
        and os.environ.get("TASK_FACTORY_GITHUB_TOKEN")
    )


def _validate_request(axis: str, request_id: str) -> None:
    if not isinstance(axis, str) or axis not in TASK_AXES:
        raise TaskFactoryDispatchError("Choose one of the supported task variation axes.")
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise TaskFactoryDispatchError("Invalid task-generation request identifier.")


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _raise_for_github_error(response: httpx.Response, action: str) -> None:
    if response.status_code >= 400:
        raise TaskFactoryDispatchError(
            f"GitHub could not {action} (HTTP {response.status_code}). "
            "Check the configured fine-grained token permissions and repository Actions settings."
        )


async def dispatch_task_generation(
    axis: str,
    request_id: str,
    admin_token: str,
) -> WorkflowDispatch:
    """Validate the shared admin token and dispatch one allowlisted workflow job."""
    _validate_request(axis, request_id)
    expected_admin_token = os.environ.get("TASK_FACTORY_ADMIN_TOKEN", "")
    github_token = os.environ.get("TASK_FACTORY_GITHUB_TOKEN", "")
    if not expected_admin_token or not github_token:
        raise TaskFactoryDispatchError(
            "Hosted task generation is not configured on this deployment."
        )
    if (
        not isinstance(admin_token, str)
        or not admin_token
        or len(admin_token) > 512
        or not hmac.compare_digest(admin_token, expected_admin_token)
    ):
        raise TaskFactoryDispatchError("The task-factory admin token is invalid.")

    workflow_api = (
        f"{GITHUB_API}/repos/{GITHUB_REPOSITORY}/actions/workflows/"
        f"{WORKFLOW_FILE}"
    )
    headers = _headers(github_token)
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            for status in ("queued", "in_progress", "waiting"):
                active_response = await client.get(
                    f"{workflow_api}/runs",
                    headers=headers,
                    params={
                        "event": "workflow_dispatch",
                        "status": status,
                        "per_page": "1",
                    },
                )
                _raise_for_github_error(active_response, "check active task-generation jobs")
                try:
                    total_count = active_response.json().get("total_count", 0)
                except (ValueError, AttributeError) as exc:
                    raise TaskFactoryDispatchError(
                        "GitHub returned an unreadable workflow status."
                    ) from exc
                if total_count:
                    raise TaskFactoryDispatchError(
                        "A task-generation job is already queued or running. "
                        "Wait for it to finish before starting another."
                    )

            response = await client.post(
                f"{workflow_api}/dispatches",
                headers=headers,
                json={
                    "ref": DEFAULT_REF,
                    "inputs": {
                        "axis": axis,
                        "request_id": request_id,
                    },
                },
            )
    except httpx.TimeoutException as exc:
        raise TaskFactoryDispatchError(
            "The GitHub Actions request timed out. Check the Actions page before retrying."
        ) from exc
    except httpx.RequestError as exc:
        raise TaskFactoryDispatchError(
            "Could not connect to GitHub Actions. Please try again later."
        ) from exc

    if response.status_code != 204:
        _raise_for_github_error(response, "dispatch the task-generation workflow")
        raise TaskFactoryDispatchError(
            f"GitHub did not accept the workflow dispatch (HTTP {response.status_code})."
        )

    return WorkflowDispatch(
        request_id=request_id,
        workflow_url=(
            f"https://github.com/{GITHUB_REPOSITORY}/actions/workflows/{WORKFLOW_FILE}"
        ),
    )
