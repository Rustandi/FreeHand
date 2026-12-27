"""Switch a live session, not the default for new sessions."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, say
from freehand import connections, session
from freehand.runtime import agy, auth, claude, providers
from freehand.runtime.agent import Agent
from repl_driver import Driver, wait_until
from test_connections import add, post
import test_workbench as wb

client = wb.client


def switch(client, sid, cid, model):
    return client.request(f"/api/sessions/{sid}/config",
                          {"key": "model", "value": model, "connection": cid})


def test_claude_subscription_handoff_sends_history_and_resumes_in_both_directions(client, monkeypatch):
    monkeypatch.setattr(claude, "problem", lambda cfg: None)
    claude.remember(True)
    source = add(client, "Claude", {"provider": "claude-agent", "model": "opus"}, default=True)
    sid = wb.create(client)
    agent = client.hub.controller(sid).agent
    agent.items = [{"role": "user", "content": "check the build"},
                   {"role": "assistant", "content": "checking", "reasoning_content": "private",
                    "tool_calls": [{"id": "call_1", "type": "function",
                                    "function": {"name": "bash", "arguments": "{}"}}]},
                   {"role": "tool", "tool_call_id": "call_1", "content": "build passed"}]
    agent.meta.update(status="stopped_usage_limit", auth="claude-agent")
    agent.save_transcript()
    agent.save_meta()
    other = Agent(agent.h)
    other.start()
    service = FakeResponses([[say("ready")]])
    try:
        target = add(client, "GPT", {"provider": "openai-responses", "api_base": service.url + "/v1",
                                     "auth": "none", "model": "gpt-default", "context_window": 80000,
                                     "model_options": {"gpt-test": {"context_window": 60000,
                                                                    "reasoning_effort": "low"}}})
        defaults = session.read_settings()
        status, data = switch(client, sid, target, "gpt-test")
        assert status == 200, data
        state = data["state"]
        assert state["connection"] == target and state["id"] == sid and state["model"] == "gpt-test"
        assert state["context_window"] == 60000 and state["reasoning_effort"] == "low"
        assert agent.cfg["model_defaults"]["context_window"] == 80000 and agent.meta["auth"] is None
        assert other.sync() and other.provider.name == providers.RESPONSES and other.items == agent.items
        assert not service.requests
        assert agent.submit("continue") == ("replied", "ready")
    finally:
        service.close()
    sent = service.requests[0]["input"]
    assert "check the build" in str(sent) and "private" not in str(sent)
    assert [i["call_id"] for i in sent if i.get("type", "").startswith("function_call")] == ["call_1", "call_1"]
    assert any(i.get("output") == "build passed" for i in sent)
    assert switch(client, sid, source, "sonnet")[0] == 200
    resumed = Agent(agent.h)
    assert resumed.start() and resumed.provider.name == providers.CLAUDE_AGENT
    assert resumed.cfg["model"] == "sonnet" and resumed.cfg["connection_id"] == source
    assert "ready" in str(resumed.items) and "build passed" in str(resumed.items)
    assert not resumed.cfg.get("model_options") and claude.valid(resumed.cfg)
    assert session.read_settings() == defaults


def test_switch_resets_gateway_and_auth_even_for_same_api_and_model(client, monkeypatch):
    monkeypatch.setenv("GW_KEY", "gw-secret")
    session.write_settings({**session.read_settings(),
                            "gateway": {"api_base": "https://gw.example/v1", "api_key_env": "GW_KEY",
                                        "accounts": {"gpt": "team"}}, "model": "gpt", "request_extra": {"x": 1},
                            "service_tier": "flex", "max_output_tokens": 4096, "bash_timeout_s": 77})
    sid = wb.create(client)
    agent = client.hub.controller(sid).agent
    agent.items = [{"role": "user", "content": "test"}, {"type": "reasoning", "summary": []}]
    agent.save_transcript()
    agent.save_meta()
    cfg = {"provider": "openai-responses", "auth": "chatgpt", "model": "gpt"}
    target = add(client, "ChatGPT", cfg)
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    assert switch(client, sid, target, "gpt")[0] == 200
    assert agent.items == [{"role": "user", "content": "test"}, {"type": "reasoning", "summary": []}]
    expected = session.read_settings()["connections"][target]["config"]["api_key_env"]
    assert agent.cfg["auth"] == "chatgpt" and agent.cfg["api_key_env"] == expected
    assert agent.cfg["bash_timeout_s"] == 77 and agent.cfg["api_base"] == providers.Responses.api_base
    saved = json.loads((agent.h / "config.json").read_text())
    for key in ("gateway", "accounts", "service_tier", "max_output_tokens", "request_extra"):
        assert not agent.cfg.get(key) and not saved.get(key)
    assert switch(client, sid, "current", "claude-test")[0] == 200
    assert agent.provider.name == providers.ANTHROPIC and agent.cfg["api_key_env"] == "GW_KEY"
    assert agent.cfg["api_base"] == "https://gw.example" and agent.cfg["accounts"] == {"gpt": "team"}


def test_invalid_or_busy_switch_leaves_session_untouched(client, monkeypatch):
    sid = wb.create(client)
    controller = client.hub.controller(sid)
    agent = controller.agent
    agent.add_user_context("keep this")
    path = agent.h / "config.json"
    original = path.read_bytes(), (agent.h / "transcript.json").read_bytes(), agent.provider
    cid = add(client, "Other", {"provider": "openai-chat", "auth": "none", "model": "next"})
    for connection, model in [("missing", "next"), (cid, "  "), (cid, {"api_base": "other"})]:
        assert switch(client, sid, connection, model)[0] == 409
    controller.busy = True
    try:
        assert switch(client, sid, cid, "next")[0] == 200
        assert controller.pending == {"model": "next", "connection": cid}
        assert (path.read_bytes(), (agent.h / "transcript.json").read_bytes(), agent.provider) == original
        controller.pending.clear()
    finally:
        controller.busy = False
    monkeypatch.setattr(providers, "convert", lambda *args: None)
    assert switch(client, sid, cid, "next")[0] == 409
    assert (path.read_bytes(), (agent.h / "transcript.json").read_bytes(), agent.provider) == original

    changes, removed = connections.session_route(cid, "next", client.hub.cwd, agent.cfg.get("reasoning_effort"))

    def fail_write(*args):
        raise OSError("read-only")

    monkeypatch.setattr(session, "_atomic_write_json", fail_write)
    with pytest.raises(OSError, match="read-only"):
        connections.persist_session_move(agent, changes, removed)
    assert agent.provider is original[2]


def test_metadata_write_failure_rolls_back_live_and_persisted_connection(client, monkeypatch):
    agent = client.hub.controller(wb.create(client)).agent
    agent.add_user_context("keep this")
    agent.save_meta()
    original = agent.cfg.copy(), agent.items.copy(), agent.notes.copy()
    cid = add(client, "Other", {"provider": "openai-chat", "auth": "none", "model": "next"})
    changes, removed = connections.session_route(cid, "next", client.hub.cwd, agent.cfg.get("reasoning_effort"))

    def fail():
        raise OSError("metadata unavailable")

    monkeypatch.setattr(agent, "save_meta", fail)
    with pytest.raises(OSError, match="metadata unavailable"):
        connections.persist_session_move(agent, changes, removed)
    assert (agent.cfg, agent.items, agent.notes) == original
    reopened = Agent(agent.h)
    assert reopened.start() and reopened.provider.name == agent.provider.name == providers.RESPONSES
    assert reopened.items == agent.items and reopened.cfg == agent.cfg


def test_terminal_model_picker_browses_another_saved_connection(client, monkeypatch):
    monkeypatch.setattr(claude, "problem", lambda cfg: None)
    claude.remember(True)
    source = add(client, "Claude", {"provider": "claude-agent", "model": "opus"}, default=True)
    cid = add(client, "Other", {"provider": "openai-chat", "auth": "none", "model": "other"})
    for key, names in [(source, ["opus"]), (cid, ["other", "second"])]:
        assert post(client, operation="models", id=key, models=names)[0] == 200
    d = session.create(client.hub.cwd, interactive=True)
    drv = Driver(d, client.hub.cwd)
    try:
        drv.app.agent.add_user_context("keep this conversation")
        drv.send("/model\r")
        wait_until(lambda: drv.app.asking == "Model", what="model picker")
        drv.send("second\r")
        wait_until(lambda: drv.app.asking is None and drv.app.prompt.app.is_running, what="model choice")
        assert drv.app.agent.provider.name == providers.CHAT and drv.app.agent.cfg["model"] == "second"
        assert session.read_settings()["active_connection"] == source
    finally:
        drv.quit()


@pytest.mark.parametrize("service", [providers.CLAUDE_AGENT, providers.ANTIGRAVITY])
def test_cli_provider_override_does_not_hide_the_actual_saved_connection(client, monkeypatch, service):
    monkeypatch.setattr(agy, "problem", lambda cfg: None)
    monkeypatch.setattr(claude, "problem", lambda cfg: None)
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    path = session.create(client.hub.cwd, interactive=True, overrides={"provider": service})
    ctrl = client.hub.controller(path.name)
    assert ctrl.state()["connection"] != "current"
    other = Agent(path)
    other.start()
    assert other.provider.name == service
    assert switch(client, path.name, "current", "gpt-test")[0] == 200
    assert ctrl.state()["connection"] == "current"
    assert other.sync() and other.provider.name == providers.RESPONSES
    assert not other.items
