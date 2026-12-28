"""`bash_login`: whether the model's commands read the person's shell profile, and what the model is told about it."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import test_server as api
from fakes import FakeResponses, call, make_session, say, transcript
from freehand import inputs, session
from freehand.runtime import agent as runtime, osutil
from repl_driver import wait_until

client = api.client
ASK = "echo profile=${FROM_PROFILE-none}"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    """A shell profile of the test's own: the developer's is neither read nor needed."""
    home = tmp_path / "shell-home"
    home.mkdir()
    (home / ".bash_profile").write_text("export FROM_PROFILE=read\n", newline="\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("FROM_PROFILE", raising=False)


def outputs(items):
    return [i["output"] for i in items if i.get("type") == "function_call_output"]


@pytest.mark.parametrize("setting, flag, said", [({}, "-lc", "read"), ({"bash_login": None}, "-lc", "read"),
                                                 ({"bash_login": True}, "-lc", "read"),
                                                 ({"bash_login": False}, "-c", "none")])
def test_commands_read_the_profile_unless_the_setting_is_off_and_the_tool_says_which(
        tmp_path, profile, setting, flag, said):
    srv = FakeResponses([[call("bash", 1, command=ASK)], [say("Done.")]])
    try:
        h = make_session(tmp_path, srv.url, **setting)
        assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    assert outputs(transcript(h))[0].startswith(f"profile={said}\n[exit 0")
    assert f"Run a bash command (bash {flag}) as" in srv.requests[0]["tools"][0]["description"]


def test_a_new_conversation_takes_the_setting_and_an_open_one_keeps_its_own(client, profile):
    script = [[call("bash", 1, command=ASK)], [say("Done.")]]
    srv = FakeResponses(script * 2)
    try:
        session.save_setting("api_base", srv.url)
        opened = [client.request("/api/sessions", {"no_project": True})[1]["id"]]
        assert client.request("/api/workbench/advanced", {"values": {"bash_login": False}})[0] == 200
        opened.append(client.request("/api/sessions", {"no_project": True})[1]["id"])
        for sid in opened:
            c = client.hub.controller(sid)
            assert c.send("go") == "started"
            wait_until(lambda: not c.busy, what="the turn to end")
    finally:
        srv.close()
    for body, flag, said in ((srv.requests[1], "-lc", "read"), (srv.requests[3], "-c", "none")):
        assert f"(commands run in bash {flag})" in body["input"][0]["content"][0]["text"]
        assert f"(bash {flag})" in body["tools"][0]["description"]
        assert outputs(body["input"])[0].startswith(f"profile={said}\n")


def test_a_headless_run_takes_the_setting_too(tmp_path, monkeypatch, capsys, profile):
    from freehand import cli
    srv = FakeResponses([[call("bash", 1, command=ASK)], [say("Done.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("bash_login", False)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "go"]) == 0
    finally:
        srv.close()
    assert "(commands run in bash -c)" in srv.requests[0]["input"][0]["content"][0]["text"]
    assert outputs(srv.requests[1]["input"])[0].startswith("profile=none\n")


def test_the_persons_own_commands_always_read_their_profile(tmp_path, profile):
    session.save_setting("bash_login", False)
    assert inputs.run_shell(ASK, tmp_path) == (0, "profile=read\n")


def test_only_true_or_false_is_taken(client, tmp_path):
    def save(value):
        return client.request("/api/workbench/advanced", {"values": {"bash_login": value}})[0]
    assert [save(v) for v in ("false", 0, [])] == [400, 400, 400]
    assert "bash_login" not in session.read_settings()
    assert save(False) == 200 and session.read_settings()["bash_login"] is False
    assert save(None) == 200 and "bash_login" not in session.read_settings()
    agent = runtime.Agent(make_session(tmp_path, "http://127.0.0.1:9", bash_login=False))
    agent.load_config()
    assert agent.bash_login is False
    (agent.h / "config.json").write_text(json.dumps({**agent.cfg, "bash_login": "no"}))
    agent.load_config()
    assert agent.bash_login is False and "bash_login must be true or false" in agent.notes[-1]


def test_windows_gets_the_tools_and_the_text_encoding_that_the_profile_would_have_set(tmp_path, monkeypatch):
    usr, wrapper = tmp_path / "usr" / "bin", tmp_path / "bin"
    for folder in (usr, wrapper):
        folder.mkdir(parents=True)
        (folder / "bash.exe").touch()
    (usr / "ls.exe").touch()
    shell = str(usr / "bash.exe")
    monkeypatch.setattr(osutil, "WINDOWS", True)
    utf8 = {"CHERE_INVOKING": "1", "LANG": "C.UTF-8"}
    assert osutil.bash_env({"PATH": "x"}, shell, False) == {"PATH": f"{usr}{os.pathsep}x", **utf8}
    assert osutil.bash_env({}, shell, False) == {"PATH": str(usr), **utf8}
    assert osutil.bash_env({"PATH": "x"}, str(wrapper / "bash.exe"), False) == {"PATH": "x", **utf8}
    for name in ("LC_ALL", "LC_CTYPE", "LANG"):                      # the person's own choice stays
        assert osutil.bash_env({name: "de_DE"}, None, False) == {name: "de_DE", "CHERE_INVOKING": "1"}
    assert osutil.bash_env({"PATH": "x"}, shell) == {"PATH": "x", "CHERE_INVOKING": "1"}
    monkeypatch.setattr(osutil, "WINDOWS", False)
    assert osutil.bash_env({"PATH": "x"}, shell, False) == {"PATH": "x"}


@pytest.mark.skipif(not osutil.WINDOWS, reason="Git Bash")
@pytest.mark.parametrize("which", ["found", "usr"])
def test_git_bash_without_its_profile_finds_its_tools_and_counts_characters(tmp_path, monkeypatch, which):
    shell = Path(osutil.find_bash())
    if which == "usr":
        shell = shell.parent.parent / "usr" / "bin" / "bash.exe"
        if not shell.is_file():
            pytest.skip("another layout than Git for Windows")
    for name in ("LC_ALL", "LC_CTYPE", "LANG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", os.path.join(os.environ["SYSTEMROOT"], "System32"))      # nothing of Git's
    env = osutil.bash_env(dict(os.environ), str(shell), False)
    argv = osutil.bash_argv(str(shell), "touch 'é汉.txt'; ls | cat; printf 'é汉' | wc -m; pwd", env, False)
    done = subprocess.run(argv, cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    listed, count, cwd = done.stdout.decode("utf-8").split()[-3:]
    assert (listed, count) == ("é汉.txt", "2") and cwd.endswith(tmp_path.name), done
