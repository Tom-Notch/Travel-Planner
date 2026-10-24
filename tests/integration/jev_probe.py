"""Explicit live Jev smoke probe; never collected by the offline test suite.

Run with the declared environment and a server-side TYPESAFE_API_KEY:
    python -m tests.integration.jev_probe --output /absolute/path/jev-live.json
Only synthetic descriptions leave the machine; no itinerary is activated.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from travel_planner.decisions import CandidateScores, JevDecisions
from travel_planner.planning_models import VisitCandidate, VisitWindow


def synthetic_candidates() -> list[VisitCandidate]:
    """Build synthetic descriptions without real availability or price claims.

    Returns:
        list[VisitCandidate]: Three contrasting semantic options.
    """
    start = datetime(2026, 11, 3, 9, tzinfo=UTC)
    return [
        VisitCandidate(
            id=name,
            place_id=name,
            title=title,
            source=description,
            duration_seconds=3600,
            windows=[VisitWindow(start=start, end=start + timedelta(hours=8))],
        )
        for name, title, description in [
            (
                "museum",
                "Local history museum",
                "An indoor museum with local history exhibits and a quiet guided tour.",
            ),
            (
                "nightclub",
                "Loud dance nightclub",
                "A loud nightclub with dancing, crowds, and late-night entertainment.",
            ),
            (
                "park",
                "Riverside park",
                "A quiet outdoor riverside park with a walking path and gardens.",
            ),
        ]
    ]


async def probe(api_key: str) -> dict[str, Any]:
    """Exercise the production adapter and actual MCP stdio credential routing.

    Args:
        api_key: Upstream server-side credential, never serialized.

    Returns:
        dict[str, Any]: Credential-free observations and evidence boundaries.
    """
    candidates = synthetic_candidates()
    preferences = "I love quiet indoor history museums. I dislike loud nightlife and crowds."
    reverse = "I love loud dance clubs, nightlife, and crowds. I dislike quiet history exhibits."
    direct = JevDecisions(api_key).score(preferences, candidates)
    reversed_scores = JevDecisions(api_key).score(reverse, candidates)
    first = {score.candidate_id: score.utility for score in direct.scores}
    second = {score.candidate_id: score.utility for score in reversed_scores.scores}
    assert first["museum"] > first["nightclub"], "Museum preference did not rank correctly"
    assert second["nightclub"] > second["museum"], "Reversed preference did not rank correctly"

    repository = Path(__file__).resolve().parents[2]
    evidence: dict[str, Any] = {
        "kind": "live_jev_synthetic_smoke",
        "observed_at": datetime.now(UTC).isoformat(),
        "private_itinerary_sent": False,
        "active_plan_changed": False,
        "scope": "Preference scoring and MCP transport only; not a planning benchmark",
        "direct": direct.model_dump(mode="json"),
        "reversed_preferences": reversed_scores.model_dump(mode="json"),
    }
    with tempfile.TemporaryDirectory(prefix="travel-jev-probe-") as temporary:
        for network in (False, True):
            parameters = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-c",
                    "from pathlib import Path; import travel_planner.mcp_server as s; "
                    f"assert Path(s.__file__).resolve() == {str(repository)!r} "
                    "/ Path('travel_planner/mcp_server.py'); s.main()",
                    "--workspace",
                    temporary,
                    *(["--allow-network"] if network else []),
                ],
                cwd=repository,
                env={
                    "PATH": os.environ.get("PATH", ""),
                    "PYTHONPATH": str(repository),
                    "TYPESAFE_API_KEY": api_key,
                },
            )
            async with Client(parameters, read_timeout_seconds=60) as client:
                tools = (await client.list_tools()).tools
                tool = next(item for item in tools if item.name == "plan_score_candidates")
                assert "api_key" not in json.dumps(tool.input_schema).lower()
                result = await client.call_tool(
                    "plan_score_candidates",
                    {
                        "preferences": preferences,
                        "candidates": [item.model_dump(mode="json") for item in candidates],
                        "backend": "jev",
                    },
                )
                if not network:
                    assert result.is_error
                    assert "network_disabled" in str(result.content)
                    evidence["offline_policy"] = "network_disabled (no inference)"
                else:
                    assert not result.is_error, "Live MCP scoring failed"
                    scores = CandidateScores.model_validate(result.structured_content)
                    utilities = {item.candidate_id: item.utility for item in scores.scores}
                    assert utilities["museum"] > utilities["nightclub"]
                    evidence["mcp_stdio"] = scores.model_dump(mode="json")
    evidence["status"] = "passed"
    assert api_key not in json.dumps(evidence), "Credential must not enter probe evidence"
    return evidence


def main() -> None:
    """Run an explicitly invoked network probe and save sanitized evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    credential = os.environ.get("TYPESAFE_API_KEY", "")
    if not credential:
        parser.error("Set TYPESAFE_API_KEY server-side before running the live probe")
    evidence = asyncio.run(probe(credential))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, indent=2) + "\n")
    print(f"Live Jev adapter and MCP stdio probe: {evidence['status']}")


if __name__ == "__main__":
    main()
