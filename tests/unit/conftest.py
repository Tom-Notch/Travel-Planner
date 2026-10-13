"""Shared fixtures for unit tests that need an isolated plans/ tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.plan_fixtures import ISOLATED_VARIABLES, PlanWorkspace, write_plan


@pytest.fixture
def plan_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PlanWorkspace:
    """Run the test from a temp directory whose ``plans/`` has snapshot ``alpha`` active.

    Provider keys and server variables are cleared so nothing reaches the
    network, and the repository's real ``plans/`` and ``.env`` are never read.

    Args:
        tmp_path (Path): Pytest temporary directory.
        monkeypatch (pytest.MonkeyPatch): Fixture for the working directory and env.

    Returns:
        PlanWorkspace: Handle to the temporary plans tree.
    """
    monkeypatch.chdir(tmp_path)
    variable: str
    for variable in ISOLATED_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    workspace: PlanWorkspace = PlanWorkspace(root=tmp_path, plans=tmp_path / "plans")
    write_plan(workspace.snapshot("alpha"))
    workspace.activate("alpha")
    return workspace
