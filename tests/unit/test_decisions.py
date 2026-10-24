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

    def __init__(
        self,
        fail: bool = False,
        *,
        score: float = 2.0,
        probabilities: dict[int, float] | None = None,
    ) -> None:
        """Set whether to simulate a credential-bearing provider error.

        Args:
            fail: Trigger the redaction path.
            score: Provider's returned score, independently rounded.
            probabilities: Provider's displayed level probabilities.
        """
        self.fail = fail
        self.score = score
        self.probabilities = (
            probabilities if probabilities is not None else {0: 0.0, 1: 0.0, 2: 1.0}
        )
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
                    score=self.score, confidence=1.0, probabilities=self.probabilities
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


@pytest.mark.parametrize(
    ("score", "probabilities"),
    [
        (1.98, {0: 0.0, 1: 0.01, 2: 0.99}),
        (0.01, {0: 1.0, 1: 0.0, 2: 0.0}),
        (0.86, {0: 0.16, 1: 0.81, 2: 0.03}),
        (0.99, {0: 0.33, 1: 0.33, 2: 0.33}),
        (1.00, {0: 0.33, 1: 0.34, 2: 0.34}),
    ],
)
def test_jev_accepts_independently_rounded_scores(
    score: float, probabilities: dict[int, float]
) -> None:
    """Keep provider scores and probabilities without manufacturing extra precision."""
    pytest.importorskip("typesafe_sdk")
    client = FixtureClient(score=score, probabilities=probabilities)
    result = JevDecisions("fixture-only", client=client).score("museum lover", candidates())
    assert all(answer.utility == score / 2 for answer in result.scores)
    assert all(answer.probabilities == probabilities for answer in result.scores)


@pytest.mark.parametrize(
    ("score", "probabilities"),
    [
        (1.5, {0: 0.0, 1: 0.01, 2: 0.99}),
        (1.0, {0: 0.3, 1: 0.3, 2: 0.3}),
        (2.01, {0: 0.0, 1: 0.0, 2: 1.0}),
        (-0.01, {0: 1.0, 1: 0.0, 2: 0.0}),
        (float("nan"), {0: 0.0, 1: 0.0, 2: 1.0}),
        (float("inf"), {0: 0.0, 1: 0.0, 2: 1.0}),
        (1.0, {0: float("nan"), 1: 1.0, 2: 0.0}),
        (1.0, {0: -0.01, 1: 1.0, 2: 0.01}),
        (1.0, {0: 0.0, 1: 1.0}),
    ],
)
def test_jev_still_rejects_invalid_or_inconsistent_scores(
    score: float, probabilities: dict[int, float]
) -> None:
    """Rounding compatibility must not admit nonfinite or inconsistent model output."""
    pytest.importorskip("typesafe_sdk")
    client = FixtureClient(score=score, probabilities=probabilities)
    with pytest.raises(ValueError, match="jev_request_failed"):
        JevDecisions("fixture-only", client=client).score("museum lover", candidates())
