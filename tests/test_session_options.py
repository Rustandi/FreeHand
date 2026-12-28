"""A model, a reasoning effort and instructions given to POST /api/sessions: for that conversation, all of it, alone."""
from __future__ import annotations

import json
import subprocess

import pytest

import test_server as api
from fakes import FakeResponses, call, say
from freehand import server, session
from repl_driver import wait_until

client = api.client
KIMI = {"provider": "openai-chat", "api_base": "https://api.moonshot.ai/v1", "model": "kimi-k3.1-pro"}
OPTIONS = {"model": "quick-model", "reasoning_effort": "low", "instructions": "Answer in one short sentence."}


def made(client, **data):
    status, reply = client.request("/api/sessions", {"no_project": True, **data})
    assert status == 200, reply
    return client.hub.controller(reply["id"])


def sessions():
    root = session.sessions_dir()
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def ask(controller, text):
    assert controller.send(text) == "started"
    wait_until(lambda: not controller.busy, what="the turn to end")


def test_the_options_hold_for_every_call_of_the_conversation_and_no_other(client, tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("One.")], [say("Two.")], [say("Three.")]])
    try:
        session.save_setting("api_base", srv.url)
        before = session.read_settings()
        c = made(client, **OPTIONS)
        state = c.state()
        assert (state["model"], state["reasoning_effort"]) == ("quick-model", "low")
        ask(c, "first")
        again = server.Hub(tmp_path).controller(c.dir.name)      # the service was started again meanwhile
        ask(again, "second")
        assert session.read_settings() == before
        ask(made(client), "in another conversation")
    finally:
        srv.close()
    assert len(srv.requests) == 4
    for body in srv.requests[:3]:
        assert body["model"] == "quick-model" and body["reasoning"]["effort"] == "low"
        assert "\n## Instructions for this conversation\n\nAnswer in one short sentence.\n" in body["instructions"]
    other = srv.requests[3]
    assert other["model"] == session.DEFAULT_MODEL
    assert other["reasoning"]["effort"] == session.DEFAULT_CONFIG["reasoning_effort"]
    assert "Instructions for this conversation" not in other["instructions"]


@pytest.mark.parametrize("data", [{}, {"model": None, "reasoning_effort": None, "instructions": None}])
def test_a_request_without_them_starts_a_session_as_before(client, data):
    c = made(client, **data)
    plain = session.create(None, interactive=True, web=True)
    assert (c.dir / "prompt.md").read_bytes() == (plain / "prompt.md").read_bytes()
    configs = [json.loads((d / "config.json").read_text()) for d in (c.dir, plain)]
    assert [cfg.pop("workdir") != "" for cfg in configs] == [True, True]
    assert configs[0] == configs[1]


@pytest.mark.parametrize("key, value", [
    ("model", ""), ("model", " \n"), ("model", 5), ("model", ["m"]), ("model", "m" * 201),
    ("reasoning_effort", ""), ("reasoning_effort", True), ("reasoning_effort", {"effort": "low"}),
    ("instructions", ""), ("instructions", ["Be brief."]), ("instructions", "x" * 40_001),
    ("instructions", "half \ud800 of a pair")], ids=lambda value: str(value)[:16].strip())
def test_a_value_that_is_not_a_usable_text_is_refused(client, key, value):
    status, error = client.request("/api/sessions", {"no_project": True, key: value})
    assert status == 400 and error["error"].startswith(f"{key} ")
    assert sessions() == []


def test_an_effort_the_model_does_not_take_is_refused_with_the_ones_it_does(client):
    for key, value in KIMI.items():
        session.save_setting(key, value)
    status, error = client.request("/api/sessions", {"no_project": True, "reasoning_effort": "medium"})
    assert status == 400 and error["code"] == "invalid_effort" and error["efforts"] == ["low", "high", "max"]
    assert error["error"] == "kimi-k3.1-pro takes the reasoning effort low, high, max."
    status, error = client.request("/api/sessions", {"no_project": True, "model": "kimi-k2.7-code",
                                                     "reasoning_effort": "low"})      # judged by the model asked for
    assert status == 400 and error["code"] == "invalid_effort" and error["efforts"] == []
    assert "kimi-k2.7-code cannot be set" in error["error"]
    assert sessions() == []
    assert made(client, reasoning_effort="low").state()["reasoning_effort"] == "low"


def test_a_folder_nobody_decided_about_is_still_asked_about(client):
    status, error = client.request("/api/sessions", OPTIONS)
    assert status == 409 and error["code"] == "needs_trust" and sessions() == []
    assert session.trust(client.hub.cwd) is None
    (client.hub.cwd / "AGENTS.md").write_text("Use tabs.")
    session.set_trust(client.hub.cwd, False)
    status, reply = client.request("/api/sessions", OPTIONS)
    assert status == 200
    assert client.hub.controller(reply["id"]).agent.cfg["project_instructions"] is False


def test_a_worktree_gets_them_too_and_a_refused_request_makes_none(client):
    cwd = client.hub.cwd
    for args in (["init", "-q", "-b", "main"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
                                                "--allow-empty", "-m", "first"]):
        subprocess.run(["git", *args], cwd=cwd, check=True)
    session.set_trust(cwd, True)
    data = {"worktree": {"branch": "fh/task"}, **OPTIONS}
    assert client.request("/api/sessions", {**data, "reasoning_effort": "loud"})[0] == 400
    branches = subprocess.run(["git", "branch", "--list", "fh/*"], cwd=cwd, capture_output=True, text=True, check=True)
    assert branches.stdout == ""
    status, reply = client.request("/api/sessions", data)
    assert status == 200, reply
    c = client.hub.controller(reply["id"])
    assert c.cwd != cwd and c.agent.cfg["model"] == "quick-model" and c.agent.cfg["reasoning_effort"] == "low"
    assert OPTIONS["instructions"] in c.agent.prompt


def test_a_branch_of_the_conversation_keeps_them_and_the_person_can_still_choose(client):
    srv = FakeResponses([[say("One.")]])
    try:
        session.save_setting("api_base", srv.url)
        c = made(client, **OPTIONS)
        ask(c, "first")
        c.configure("reasoning_effort", "medium")
        assert c.state()["reasoning_effort"] == "medium" and c.state()["model"] == "quick-model"
        copy = client.hub.controller(c.branch(0).name)
    finally:
        srv.close()
    assert OPTIONS["instructions"] in copy.agent.prompt
    assert copy.agent.cfg["model"] == "quick-model" and copy.agent.cfg["reasoning_effort"] == "medium"
