"""Private, version-bound preview and inverse edits, never client-supplied routes."""

from __future__ import annotations

import hashlib
from pathlib import Path

from travel_planner.mcp_workflow import DraftStore, DraftTrip, PlanView, WorkflowError, require_id
from travel_planner.planning_models import PlanningModel
from travel_planner.storage import _atomic_write_text


class Change(PlanningModel):
    """Bind one server-produced proposal to exactly one plan and input revision."""

    plan_id: str
    revision: str
    draft: DraftTrip
    changes: list[str]

    def save(self, store: DraftStore) -> str:
        """Stage a local proposal outside drafts, snapshots and published artifacts.

        Args:
            store: Workspace-bound store.

        Returns:
            Opaque content identifier for the reviewed change.
        """
        body: str = self.model_dump_json()
        token: str = hashlib.sha256(body.encode()).hexdigest()
        _atomic_write_text(_path(store, self.plan_id, token), body)
        return token


def _path(store: DraftStore, plan_id: str, token: str) -> Path:
    """Resolve a validated preview ID inside the private workspace."""
    return store._contained(
        store.workspace / "plans" / ".on-trip" / require_id(plan_id) / f"{require_id(token)}.json"
    )


def read_change(store: DraftStore, current: PlanView, token: str) -> Change:
    """Refuse tampered previews and stale or cross-plan replays.

    Args:
        store: Local draft repository.
        current: Plan under the writer lock.
        token: Previously issued proposal or undo identifier.

    Returns:
        Exact reviewed data; never accepts route edits from the caller.
    """
    path: Path = _path(store, current.plan_id, token)
    if not path.is_file():
        raise WorkflowError("unknown proposal")
    body: bytes = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != token:
        raise WorkflowError("invalid proposal")
    patch: Change = Change.model_validate_json(body)
    if patch.plan_id != current.plan_id or patch.revision != current.revision:
        raise WorkflowError("revision_conflict: preview again before applying")
    return patch
