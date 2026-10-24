"""Semantic-model adapters cannot replace deterministic travel constraints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from travel_planner.decisions import ConfiguredDecisions, JevDecisions
from travel_planner.planning_models import VisitCandidate, VisitWindow


def candidates() -> list[VisitCandidate]:
    """Construct a small researched-description fixture.

    Returns:
        list[VisitCandidate]: Two options with explicitly configured utilities.
    """
    start = datetime(2026, 11, 3, 9, tzinfo=UTC)
    return [
        VisitCandidate(
            id=name,
            place_id=name,
            title=name,
            duration_seconds=60,
            windows=[VisitWindow(start=start, end=start + timedelta(hours=1))],
            utility=value,
        )
        for name, value in [("museum", 2), ("park", 1)]
    ]


class FixtureClient:
    """SDK-shaped double with inspectable atomic questions; no model inference."""

    def __init__(self, fail: bool = False) -> None:
        """Set whether to simulate a credential-bearing provider error.

        Args:
            fail: Trigger the redaction path.
        """
        self.fail = fail
        self.questions: dict[str, Any] = {}

    def system_one(self, *, state: dict[str, Any], questions: dict[str, Any]) -> Any:
        """Return a typed probability fixture, never a live-model claim.

        Args:
            state: Compact preference/candidate data.
            questions: One atomic score per candidate.

        Returns:
            Any: SDK-shaped controlled answer fixture.
        """
        if self.fail:
            raise RuntimeError("untrusted SDK error containing fixture-secret-do-not-echo")
        self.questions = questions
        return SimpleNamespace(
            model="fixture-jev",
            scores={
                key: SimpleNamespace(
                    score=2.0, confidence=1.0, probabilities={0: 0.0, 1: 0.0, 2: 1.0}
                )
                for key in questions
            },
        )


def test_configured_backend_does_not_pretend_to_interpret_language() -> None:
    """Configured priorities are normalized deterministically, not inferred."""
    result = ConfiguredDecisions().score("ignored by this backend", candidates())
    assert result.backend == "configured"
    assert [score.utility for score in result.scores] == [1, 0.5]
    assert all(score.confidence is None for score in result.scores)


def test_jev_uses_atomic_questions_and_normalizes_sdk_scale() -> None:
    """The official SDK's 0..2 rubric is not mistaken for a 0..1 probability."""
    pytest.importorskip("typesafe_sdk")
    client = FixtureClient()
    result = JevDecisions("fixture-only", client=client).score("museum lover", candidates())
    assert result.backend == "jev"
    assert result.model == "fixture-jev"
    assert set(client.questions) == {"museum", "park"}
    assert [score.utility for score in result.scores] == [1, 1]


def test_jev_failure_never_exposes_keys_or_silently_falls_back() -> None:
    """A failed semantic backend remains a failed backend, not fabricated success."""
    pytest.importorskip("typesafe_sdk")
    with pytest.raises(ValueError, match="jev_request_failed") as error:
        JevDecisions("fixture-secret", client=FixtureClient(fail=True)).score(
            "museum", candidates()
        )
    assert "fixture-secret" not in str(error.value)
    assert "jev_request_failed" in str(error.value)


def test_jev_requires_server_side_credentials() -> None:
    """Empty credentials do not trigger a remote request."""
    with pytest.raises(ValueError, match="jev_credentials_missing"):
        JevDecisions("")
