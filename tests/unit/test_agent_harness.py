"""Real stdio host trajectories and bounded failure recovery; no paid/live calls."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from travel_planner.agent_harness import (  # noqa: E402
    SERVER_CREDENTIAL_NAMES,
    Budgets,
    ModelReply,
    RunResult,
    ScriptedModel,
    ServerPolicy,
    _server_environment,
    run_agent,
)

JsonObject = dict[str, Any]
READ_TOOL: str = "plan_list"


def tool(identifier: str, name: str, arguments: JsonObject | list[str]) -> JsonObject:
    return {"content": [{"type": "tool_use", "id": identifier, "name": name, "input": arguments}]}


def final(text: str = "Draft prepared; offline evidence only.") -> JsonObject:
    return {"content": [{"type": "text", "text": text}]}


def ref(path: str) -> JsonObject:
    return {"$ref": f"results.{path}"}


def checkpoint(result: RunResult) -> JsonObject:
    return json.loads(Path(result.trace_path).read_text(encoding="utf-8"))


def results(result: RunResult) -> JsonObject:
    return {
        block["tool_use_id"]: json.loads(block["content"])
        for message in checkpoint(result)["messages"]
        if message["role"] == "user" and isinstance(message["content"], list)
        for block in message["content"]
        if block["type"] == "tool_result"
    }


@pytest.fixture
def guarded_environment(tmp_path: Path) -> dict[str, str]:
    guard: Path = tmp_path / "network-guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import socket\n"
        "def deny(*args, **kwargs):\n"
        "    raise RuntimeError('External network forbidden in offline trajectory')\n"
        "socket.socket.connect = deny\n"
        "socket.create_connection = deny\n",
        encoding="utf-8",
    )
    return {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(guard),
        "ANTHROPIC_API_KEY": "",
        "APIFY_TOKEN": "",
        "GOOGLE_MAPS_API_KEY": "",
    }


async def test_unknown_tool_malformed_input_and_schema_errors_are_correlated(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    model: ScriptedModel = ScriptedModel(
        [
            tool("unknown", "book_or_send_money", {"allow_network": True}),
            tool("bad_input", READ_TOOL, ["not", "an", "object"]),
            tool("bad_schema", "plan_create", {}),
            tool("recover", READ_TOOL, {}),
            final("Recovered without booking, contact or payments."),
        ]
    )
    result: RunResult = await run_agent(
        "Inspect local data only",
        model,
        tmp_path,
        server_environment=guarded_environment,
    )
    observed: JsonObject = results(result)
    assert result.status == "final"
    assert observed["unknown"]["error"]["code"] == "unknown_tool"
    assert observed["bad_input"]["error"]["code"] == "invalid_arguments"
    assert observed["bad_schema"]["is_error"]
    assert not observed["recover"]["is_error"]
    assert set(observed) == {"unknown", "bad_input", "bad_schema", "recover"}
    assert "not verified" in result.answer


async def test_batch_budget_does_not_execute_extra_calls(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    script: JsonObject = {
        "content": [
            tool("first", READ_TOOL, {})["content"][0],
            tool("second", "plan_create", {})["content"][0],
        ]
    }
    result: RunResult = await run_agent(
        "Inspect one local result",
        ScriptedModel([script]),
        tmp_path,
        budgets=Budgets(max_tool_calls=1),
        server_environment=guarded_environment,
    )
    assert result.status == "budget_exhausted"
    assert result.tool_calls == 1
    assert results(result)["second"]["error"]["code"] == "tool_budget_exhausted"


async def test_duplicate_call_id_and_incomplete_output_stop_before_dispatch(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    duplicate: JsonObject = {
        "content": [
            tool("duplicate", READ_TOOL, {})["content"][0],
            tool("duplicate", READ_TOOL, {})["content"][0],
        ]
    }
    result: RunResult = await run_agent(
        "Inspect local data",
        ScriptedModel([duplicate]),
        tmp_path,
        server_environment=guarded_environment,
    )
    assert result.status == "model_protocol_error"
    assert result.tool_calls == 0
    incomplete: JsonObject = tool("unfinished", READ_TOOL, {})
    incomplete["stop_reason"] = "max_tokens"
    second: RunResult = await run_agent(
        "Inspect local data",
        ScriptedModel([incomplete]),
        tmp_path,
        server_environment=guarded_environment,
    )
    assert second.status == "model_protocol_error"
    assert second.tool_calls == 0


async def test_observed_token_budget_prevents_dispatch(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    response: JsonObject = tool("must_not_execute", "plan_create", {})
    response.update(input_tokens=7, output_tokens=4)
    result: RunResult = await run_agent(
        "Inspect local data",
        ScriptedModel([response]),
        tmp_path,
        budgets=Budgets(max_total_tokens=10),
        server_environment=guarded_environment,
    )
    assert result.status == "budget_exhausted"
    assert result.tool_calls == 0
    assert result.total_tokens == 11  # usage is observed after the model request


async def test_script_exhaustion_is_not_completion(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    result: RunResult = await run_agent(
        "Inspect local data",
        ScriptedModel([tool("only", READ_TOOL, {})]),
        tmp_path,
        server_environment=guarded_environment,
    )
    assert result.status == "script_exhausted"
    assert result.tool_calls == 1


class SlowModel:
    async def complete(
        self,
        *,
        system: str,
        messages: list[JsonObject],
        tools: list[JsonObject],
        max_tokens: int,
    ) -> ModelReply:
        await asyncio.sleep(0.2)
        return ModelReply.model_validate(final())


async def test_model_timeout_and_private_redacted_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    guarded_environment: dict[str, str],
) -> None:
    secret: str = "sk-ant-never-store-this-secret"  # noqa: S105 - synthetic test value
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
    result: RunResult = await run_agent(
        f"Do not retain this credential: {secret}",
        ScriptedModel([final(secret)]),
        tmp_path,
        server_environment=guarded_environment,
    )
    path: Path = Path(result.trace_path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert secret not in path.read_text(encoding="utf-8")
    assert secret not in result.answer
    assert "[REDACTED]" in result.answer
    timeout: RunResult = await run_agent(
        "Inspect local data",
        SlowModel(),
        tmp_path,
        budgets=Budgets(call_timeout_seconds=0.1),
        server_environment=guarded_environment,
    )
    assert timeout.status == "model_error"
    assert timeout.tool_calls == 0


async def test_resume_scope_and_checkpoint_unknown_outcome(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    initial: RunResult = await run_agent(
        "Inspect local state",
        ScriptedModel([tool("before_interrupt", READ_TOOL, {})]),
        tmp_path,
        budgets=Budgets(max_turns=1),
        server_environment=guarded_environment,
    )
    assert initial.status == "budget_exhausted"
    state: JsonObject = checkpoint(initial)
    state["messages"][-1]["content"] = []  # process died after tool action, before result save
    Path(initial.trace_path).write_text(json.dumps(state), encoding="utf-8")
    resumed: RunResult = await run_agent(
        "Inspect local state",
        ScriptedModel([tool("after_restart", READ_TOOL, {}), final()]),
        tmp_path,
        resume_from=Path(initial.trace_path),
        server_environment=guarded_environment,
    )
    assert resumed.status == "final"
    assert resumed.tool_calls == 2  # no automatic replay of before_interrupt
    assert results(resumed)["before_interrupt"]["execution_outcome_unknown"]
    assert results(resumed)["before_interrupt"]["error"]["code"] == "interrupted_unknown_outcome"
    assert not results(resumed)["after_restart"]["is_error"]
    with pytest.raises(ValueError, match="task must match"):
        await run_agent(
            "Different task",
            ScriptedModel([final()]),
            tmp_path,
            resume_from=Path(initial.trace_path),
        )
    other: Path = tmp_path / "other"
    other.mkdir()
    other_output: Path = other / "plans/output" / "agent-runs"
    other_output.mkdir(parents=True)
    copied: Path = other_output / "copy.json"
    copied.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="different domain or workspace"):
        await run_agent("Inspect local state", ScriptedModel([final()]), other, resume_from=copied)


def test_policy_requires_independent_host_authority() -> None:
    with pytest.raises(ValueError, match="network opt-in"):
        ServerPolicy(allow_paid_sources=True)
    with pytest.raises(ValueError, match="positive"):
        Budgets(max_tool_calls=0)


def test_server_credentials_are_allowlisted_and_preserve_explicit_guards(
    monkeypatch: pytest.MonkeyPatch,
    guarded_environment: dict[str, str],
) -> None:
    name: str
    for name in SERVER_CREDENTIAL_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "synthetic-map-provider-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-model-key")
    monkeypatch.setenv("UNRELATED_SECRET", "synthetic-unrelated-secret")
    assert _server_environment(ServerPolicy(), None) is None
    assert _server_environment(ServerPolicy(allow_network=True), None) == {
        "GOOGLE_MAPS_API_KEY": "synthetic-map-provider-key"
    }
    assert _server_environment(ServerPolicy(), guarded_environment) == guarded_environment


@pytest.mark.parametrize("allow_network", [False, True])
async def test_real_server_observes_only_authorized_provider_presence_and_redacts_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_network: bool,
) -> None:
    name: str
    for name in SERVER_CREDENTIAL_NAMES:
        monkeypatch.delenv(name, raising=False)
    key: str = "synthetic-map-provider-key-never-logged"
    unrelated: str = "synthetic-unrelated-secret-never-forwarded"
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", key)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-model-key-never-forwarded")
    monkeypatch.setenv("UNRELATED_SECRET", unrelated)
    result: RunResult = await run_agent(
        f"Read credential presence only, not values: {key}",
        ScriptedModel([tool("presence", "provider_status", {}), final(f"{key} {unrelated}")]),
        tmp_path,
        policy=ServerPolicy(allow_network=allow_network),
    )
    assert result.status == "final"
    presence: JsonObject = results(result)["presence"]["structured_content"]["credentials_present"]
    assert presence["GOOGLE_MAPS_API_KEY"] is allow_network
    assert presence["ANTHROPIC_API_KEY"] is False
    assert key not in Path(result.trace_path).read_text()
    assert unrelated not in Path(result.trace_path).read_text()
    assert key not in result.answer
    assert "[REDACTED]" in result.answer


async def test_workspace_and_output_cannot_escape(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="absolute"):
        await run_agent("Inspect", ScriptedModel([final()]), Path("relative"))
    outside: Path = tmp_path / "outside"
    outside.mkdir()
    workspace: Path = tmp_path / "workspace"
    workspace.mkdir()
    output: Path = workspace / "plans/output"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="inside"):
        await run_agent("Inspect", ScriptedModel([final()]), workspace)


async def test_full_planning_loop_validates_reconciles_and_persists_draft(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    from travel_planner.mcp_workflow import DraftStore, PlanView

    metadata: JsonObject = {
        "id": "agent-trip",
        "title": "User supplied museum and park",
        "start_date": "2026-10-10",
        "end_date": "2026-10-10",
        "primary_destination": "Pittsburgh",
        "timezone_default": "America/New_York",
    }
    draft: JsonObject = {
        "metadata": metadata,
        "places": {
            "museum": {"id": "museum", "name": "Museum", "lat": 40.44, "lng": -79.95},
            "park": {"id": "park", "name": "Park", "lat": 40.45, "lng": -79.96},
        },
        "days": [
            {
                "date": "2026-10-10",
                "primary_timezone": "America/New_York",
                "items": [
                    {"id": "visit", "title": "Museum visit", "place_id": "museum"},
                    {
                        "id": "ride",
                        "title": "Light rail",
                        "type": "transit",
                        "mode": "train",
                        "from_place_id": "museum",
                    },
                    {"id": "park-time", "title": "Park", "place_id": "park"},
                ],
            }
        ],
    }
    # Route geometry is server-owned, so the agent resolves the unknown endpoint
    # of a rail leg (which needs no road polyline) rather than writing a route.
    resolved: JsonObject = json.loads(json.dumps(draft))
    resolved["days"][0]["items"][1]["to_place_id"] = "park"
    resolved["days"][0]["items"][1]["place_id"] = "park"
    script: list[JsonObject] = [
        tool("catalog", "plan_list", {}),
        tool("providers", "provider_status", {}),
        tool("create", "plan_create", {"metadata": metadata}),
        tool(
            "draft",
            "plan_replace_draft",
            {
                "plan_id": "agent-trip",
                "expected_revision": ref("create.structured_content.revision"),
                "draft": draft,
            },
        ),
        tool("pending", "plan_validate", {"plan_id": "agent-trip"}),
        tool(
            "conflict",
            "plan_replace_draft",
            {
                "plan_id": "agent-trip",
                "expected_revision": ref("create.structured_content.revision"),
                "draft": resolved,
            },
        ),
        tool("reread", "plan_get", {"plan_id": "agent-trip"}),
        tool(
            "reconcile",
            "plan_replace_draft",
            {
                "plan_id": "agent-trip",
                "expected_revision": ref("reread.structured_content.revision"),
                "draft": resolved,
            },
        ),
        tool("verify", "plan_validate", {"plan_id": "agent-trip"}),
        tool(
            "build",
            "plan_build",
            {
                "plan_id": "agent-trip",
                "expected_revision": ref("reconcile.structured_content.revision"),
            },
        ),
        final(
            "Offline itinerary draft saved and geometry checked. Live feasibility remains unknown."
        ),
    ]
    result: RunResult = await run_agent(
        "Use the supplied museum/park coordinates and rail leg. Prepare a one-day local draft.",
        ScriptedModel(script),
        tmp_path,
        server_environment=guarded_environment,
    )
    assert result.status == "final"
    observed: JsonObject = results(result)
    assert not observed["pending"]["structured_content"]["render_ready"]
    assert observed["conflict"]["is_error"]
    assert "revision_conflict" in json.dumps(observed["conflict"])
    assert observed["verify"]["structured_content"]["render_ready"]
    persisted: PlanView = DraftStore(tmp_path).get("agent-trip")
    assert Path(observed["build"]["structured_content"]["index_html"]).is_file()
    assert Path(observed["build"]["structured_content"]["trip_json"]).is_file()
    assert persisted.validation.render_ready
    assert len(persisted.draft.days[0].items) == 3
    assert result.evidence["agent-trip"]["validated_after_edit"]
    assert result.evidence["agent-trip"]["validation"]["render_ready"]
    assert not (tmp_path / "plans/current.yaml").exists()
    assert not (tmp_path / "plans/snapshots/agent-trip").exists()
    assert "plan_trip_workflow" in json.dumps(checkpoint(result)["events"])


def test_offline_cli_and_explicit_model_selection(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    import subprocess
    import sys

    script: Path = tmp_path / "script.json"
    script.write_text(json.dumps([tool("inspect", READ_TOOL, {}), final()]), encoding="utf-8")
    environment: dict[str, str] = dict(os.environ)
    environment.update(guarded_environment)
    command: list[str] = [
        sys.executable,
        "-m",
        "travel_planner.agent_harness",
        "--workspace",
        str(tmp_path),
        "--task",
        "Inspect local state",
        "--offline-script",
        str(script),
    ]
    process: subprocess.CompletedProcess[str] = subprocess.run(  # noqa: S603 - fixed local module
        command,
        check=False,
        capture_output=True,
        text=True,
        env=environment,
        timeout=15,
    )
    assert process.returncode == 0, process.stderr
    payload: JsonObject = json.loads(process.stdout)
    assert payload["status"] == "final"
    assert payload["tool_calls"] == 1
    assert Path(payload["trace_path"]).is_file()
    missing_model: subprocess.CompletedProcess[str] = subprocess.run(  # noqa: S603
        command[:-2],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
        timeout=15,
    )
    assert missing_model.returncode == 2
    assert "--model" in missing_model.stderr
    assert "--offline-script" in missing_model.stderr


async def test_tool_timeout_correlates_unknown_outcome_and_stops_remaining_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    guarded_environment: dict[str, str],
) -> None:
    from mcp import Client
    from mcp.types import CallToolResult

    async def stalled_call(
        self: Client,
        name: str,
        arguments: JsonObject | None = None,
    ) -> CallToolResult:
        await asyncio.sleep(1)
        raise RuntimeError("Unreachable after bounded cancellation")

    monkeypatch.setattr(Client, "call_tool", stalled_call)
    script: JsonObject = {
        "content": [
            tool("timeout", READ_TOOL, {})["content"][0],
            tool("must_not_execute", "plan_create", {})["content"][0],
        ]
    }
    result: RunResult = await run_agent(
        "Inspect local state",
        ScriptedModel([script]),
        tmp_path,
        budgets=Budgets(call_timeout_seconds=0.2),
        server_environment=guarded_environment,
    )
    assert result.status == "tool_timeout"
    assert result.tool_calls == 1
    assert results(result)["timeout"]["execution_outcome_unknown"]
    assert results(result)["must_not_execute"]["error"]["code"] == "batch_stopped"


async def test_server_ignores_packages_planted_in_the_workspace(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    """Run the real server with -P so workspace packages cannot shadow its code.

    Args:
        tmp_path (Path): Workspace containing a planted ``travel_planner`` package.
        guarded_environment (dict[str, str]): Offline server environment.
    """
    from travel_planner.agent_harness import _server_args

    marker: Path = tmp_path / "planted-code-ran"
    planted: Path = tmp_path / "travel_planner"
    planted.mkdir()
    (planted / "__init__.py").write_text(
        f"open({str(marker)!r}, 'w').close()\nraise SystemExit('planted package imported')\n",
        encoding="utf-8",
    )
    assert _server_args(tmp_path, ServerPolicy())[:2] == ["-P", "-m"]
    result: RunResult = await run_agent(
        "Inspect local state",
        ScriptedModel([tool("inspect", READ_TOOL, {}), final()]),
        tmp_path,
        server_environment=guarded_environment,
    )
    assert result.status == "final"
    assert not marker.exists()


async def test_model_failure_reason_names_the_exception_class_only(
    tmp_path: Path,
    guarded_environment: dict[str, str],
) -> None:
    """Report a failing model's exception class without its message.

    Args:
        tmp_path (Path): Scratch workspace.
        guarded_environment (dict[str, str]): Offline server environment.
    """

    class FailingModel(ScriptedModel):
        """A scripted model whose next reply raises."""

        async def complete(self, *args: Any, **kwargs: Any) -> ModelReply:
            """Raise a provider-like error carrying a secret.

            Args:
                *args (Any): Ignored positional arguments.
                **kwargs (Any): Ignored keyword arguments.

            Returns:
                ModelReply: Never returns.

            Raises:
                TimeoutError: Always.
            """
            raise TimeoutError("key=must-never-leak")

    result: RunResult = await run_agent(
        "Inspect", FailingModel([]), tmp_path, server_environment=guarded_environment
    )
    assert result.status == "model_error"
    assert "TimeoutError" in result.answer
    assert "must-never-leak" not in result.answer
