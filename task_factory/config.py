from __future__ import annotations

import re
from dataclasses import dataclass


CLICK_REPOSITORY = "pallets/click"
CLICK_URL = f"https://github.com/{CLICK_REPOSITORY}.git"
CLICK_LICENSE = "BSD-3-Clause"
DEFAULT_BASE_COMMIT = "fd183b2ced1cb5857784fe7fb22f4982f671f098"

TASK_AXES = (
    "type-validation",
    "command-routing-lifecycle",
    "input-precedence-environment",
    "cli-output-formatting",
    "error-handling-interactive-ux",
)


@dataclass(frozen=True)
class RepositoryConfig:
    name: str
    url: str
    license: str
    python_package: bool = True


REPOSITORIES = {
    CLICK_REPOSITORY: RepositoryConfig(
        name=CLICK_REPOSITORY,
        url=CLICK_URL,
        license=CLICK_LICENSE,
    )
}


def validate_repository(name: str) -> RepositoryConfig:
    try:
        return REPOSITORIES[name]
    except KeyError as exc:
        allowed = ", ".join(sorted(REPOSITORIES))
        raise ValueError(f"Unsupported repository {name!r}; configured repository: {allowed}") from exc


def validate_commit(commit: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("The starting commit must be a full 40-character lowercase Git SHA.")
    return commit


def safe_task_id(value: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    if not result or len(result) > 60:
        raise ValueError(f"Task id must normalize to 1-60 characters: {value!r}")
    return result
