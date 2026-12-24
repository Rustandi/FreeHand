"""No Google account, CLI installation or live model required."""
import base64
import io
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace as NS

import pytest

from freehand import cli, connections, questions, session, ui
from freehand.runtime import agent, agy, auth, cli_auth, compaction, providers
from freehand.workbench import WorkbenchError
from test_anthropic_images import GIF, JPEG, PNG, WEBP


@pytest.fixture
def account(monkeypatch):
    state = NS(signed_in=True, forgotten=[],
               rows=b"gemini-4-neon-high\tGemini Neon (High)\ngemini-4-carbon-low  Gemini Carbon (Low)\n")

    def run(args, **kwargs):
        assert args[0] == "fake-agy" and Path(kwargs["cwd"]) != Path.cwd()
        assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
        assert not {"GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"}.intersection(kwargs["env"])
        if args[-2:] == ["login", "--status"]:
            assert kwargs["stdout"] == subprocess.DEVNULL
            return NS(returncode=0 if state.signed_in else 1, stdout=None)
        if "conversations" in args:
            assert args[-4:-1] == ["conversations", "clean", "--yes"] and kwargs["stdout"] == subprocess.DEVNULL
            state.forgotten.append(args[-1])
            return NS(returncode=0, stdout=None)
        assert args[-1] == "models" and state.signed_in
        return NS(returncode=0, stdout=state.rows)

    for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
        monkeypatch.setenv(key, "unused")
    monkeypatch.setattr(cli_auth, "executable", lambda name: "fake-agy")
    monkeypatch.setattr(agy, "subprocess", NS(run=run, DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE,
                                            TimeoutExpired=subprocess.TimeoutExpired))
    return state


def test_google_login_and_models(account, isolated_home, capsys):
    assert cli.main(["login", "google", "--key-env", "CUSTOM"]) == 2
    assert cli.main(["login", "google"]) == 0
    assert agy.verified() and not session.read_settings().get("provider")
    assert (isolated_home / "antigravity-verified").read_bytes() == b""
    assert cli.main(["login", "antigravity", "--default"]) == 0
    assert cli.main(["status"]) == 0
    assert "Google AI sign-in verified" in capsys.readouterr().out
    assert cli.main(["models", "--provider", "antigravity"]) == 0
    cfg = session.new_config(isolated_home, interactive=True)
    assert cfg["provider"] == "antigravity" and cfg["model"] == "gemini-4-neon-high"
    assert not cfg["api_key_env"] and agy.valid(cfg) and not (isolated_home / "auth.json").exists()
    assert capsys.readouterr().out.splitlines() == ui._fetch_models(cfg) == [cfg["model"], "gemini-4-carbon-low"]
    assert ui.service_text(cfg) in ui.PLAN_SERVICES and not session.model_efforts(cfg)
    assert connections.credential(cfg)["ready"]
    provider = providers.get(cfg["provider"])
    assert agent.Agent.credentials(NS(provider=provider)) == (None, "antigravity")
    before = session.read_settings()
    account.signed_in = False
    assert cli.main(["login", "google", "--default"]) == 1
    assert not agy.verified() and session.read_settings() == before and "agy login" in capsys.readouterr().err


def test_missing_cli_and_empty_models(account, monkeypatch, isolated_home, capsys):
    account.rows = b""
    assert cli.main(["login", "google", "--default"]) == 1
    assert "agy models" in capsys.readouterr().err and not agy.verified()
    monkeypatch.setattr(cli_auth, "executable", lambda name: None)
    assert cli.main(["login", "google", "--default"]) == 1
    assert agy.INSTALL in capsys.readouterr().err and not session.read_settings().get("provider")


@pytest.mark.parametrize("field,value", [("gateway", {"api_base": "custom"}), ("auth", "google"),
                                         ("api_base", "https://example.org"), ("api_key_env", "GEMINI_API_KEY"),
                                         ("request_extra", {"model": "other"}), ("max_output_tokens", 32)])
def test_reject_api_config(field, value):
    config = {"provider": "antigravity", field: value}
    with pytest.raises(WorkbenchError):
        connections.validate(config)
    with pytest.raises(providers.HTTPStatusError):
        providers.Antigravity().send(NS(cfg=config, tools=agent.tool_specs()), None, "antigravity")


def result(reply):
    usage = {"input_tokens": 23, "cache_read_tokens": 12, "output_tokens": 5, "thinking_tokens": 3}
    return json.dumps({"event": "result", "result": {"status": "SUCCESS", "structured_output": reply,
                                                       "usage": usage}}).encode() + b"\n"


def test_tool_round_trip_and_compaction(account, monkeypatch, tmp_path):
    requests, events = [], []
    command = {"command": "printf ok", "description": "Print a greeting"}
    replies = iter([{"content": "", "bash": command}, {"content": "done"}, {"content": "summary"}])

    class Process:
        returncode = 0

        def __init__(self, args, cwd, **kwargs):
            assert args[0] == "fake-agy" and "--disable-slash-commands" in args
            assert "question" not in str(args) and "--dangerously-skip-permissions" not in args
            self.path = Path(cwd) / ".agents" / "agents" / "freehand.md"
            contents = self.path.read_text(encoding="utf-8")
            # The CLI returns structured_output only when the agent may call its built-in finish tool.
            assert "excludeDefaultComponents: true" in contents and "tools: [finish]" in contents
            # Without the note a model calls `bash` as a function, which the CLI does not have.
            assert "inheritMcp: false" in contents and "calling the `finish` function" in contents
            assert ("`bash`" in contents) == ("bash" in args[args.index("--json-schema") + 1])
            settings = json.loads(args[args.index("--settings") + 1])
            assert settings["toolPermission"] == "strict" and settings["modelProvider"] == ""
            self.schema = json.loads(args[args.index("--json-schema") + 1])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def communicate(self, data, timeout):
            message = json.loads(data)
            assert message["event"] == "user"
            items = [json.loads(line) for line in message["message"]["content"].splitlines()]
            requests.append((self.path, self.schema["properties"], items))
            return result(next(replies)), None

    monkeypatch.setattr(agy.osutil, "popen", Process)
    cfg = session.new_config(tmp_path, interactive=True, overrides={"provider": "antigravity"})
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    a = agent.Agent(tmp_path)
    a.start()
    a.stream_listener = lambda kind, data: events.append(kind)
    a.items = [a.provider.note("/question")]
    first = a.call_model()
    # Freehand's input count includes cached tokens; the CLI reports them apart.
    assert first["usage"]["input_tokens"] == 35 and first["usage"]["input_tokens_details"]["cached_tokens"] == 12
    rows, calls, _ = a.provider.digest(first)
    assert json.loads(calls[0]["arguments"]) == command and calls[0]["name"] == "bash"
    a.items.extend(rows + [a.provider.tool_result(calls[0]["call_id"], "ok")])
    a.items[0] = a.provider.note("edited question")
    assert a.provider.digest(a.call_model())[2] == "done" and "response.completed" in events
    assert requests[1][2] == a.items and not requests[1][0].exists()
    assert requests[0][1]["bash"]["description"] == a.tools[0]["description"]
    converted = providers.convert(a.items, "antigravity", "openai-responses")
    assert providers.convert(converted, "openai-responses", "antigravity")[-1]["content"] == "ok"
    summary = compaction.SummaryRequest(a)
    summary.items = [a.provider.note(compaction.serialize(a.items, a.provider))]
    assert "printf ok" in summary.items[0]["content"]
    assert a.provider.send(summary, None, "antigravity")["output"]["content"] == "summary"
    assert "bash" not in requests[2][1]
    account.signed_in = False
    with pytest.raises(auth.NeedLogin):
        a.provider.send(a, None, "antigravity")


def test_untrusted_output_is_not_a_command_or_error_message():
    for raw in (b"private", b'{"event":"result","result":{"status":"ERROR","error":"private"}}',
                result({"content": "private", "bash": {"command": "private"}})):
        with pytest.raises(cli_auth.Error) as caught:
            agy.response(raw, {"tools": []})
        assert "private" not in str(caught.value)


@pytest.mark.parametrize("cancel", [False, True])
def test_abort_stops_cli_and_cleans_up(account, monkeypatch, tmp_path, cancel):
    a = agent.Agent(tmp_path)
    stopped = []

    class Process:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def communicate(self, data, timeout):
            if cancel:
                a.cancel()
                return b"", None
            raise subprocess.TimeoutExpired("agy", timeout)

    monkeypatch.setattr(agy.osutil, "popen", lambda *args, **kwargs: Process())
    monkeypatch.setattr(agy.osutil, "kill_tree", stopped.append)
    body = {"items": [], "tools": [], "prompt": "test", "model": "gemini-4-neon-high"}
    with pytest.raises(agent.Cancelled if cancel else cli_auth.Error):
        agy.request(a, body, 1)
    assert len(stopped) == 1 and a._abort is None


def test_connection_cannot_store_key(isolated_home):
    config = {"provider": "antigravity", "auth": "auto"}
    with pytest.raises(WorkbenchError, match="agy login"):
        connections.mutate({"name": "Google AI", "config": config, "key": "unused"})
    assert not (isolated_home / "auth.json").exists()


def test_image_replay_over_acp(account, monkeypatch, tmp_path):
    requests, stopped = [], []
    native = ["bash", {"command": "ls", "description": "List files"}]

    class Process:
        def __init__(self, args, cwd, **kwargs):
            assert args[-4:] == ["acp", "--agent", "freehand", "--stdio"]
            assert "--dangerously-skip-permissions" not in args and "base64" not in str(args)
            assert json.loads(args[args.index("--settings") + 1])["toolPermission"] == "strict"
            contents = (Path(cwd) / ".agents/agents/freehand.md").read_text(encoding="utf-8")
            assert "tools: []" in contents and "excludeDefaultComponents: true" in contents
            envelope = json.loads(contents.splitlines()[-1])
            key = envelope["required"][0]
            assert "bash" in envelope["properties"][key]["properties"]
            self.stdin = io.BytesIO()
            self.cwd = cwd
            self.stdout = self.events(key)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def events(self, key):
            def notice(data):
                return json.dumps({"method": "session/update", "params": {"sessionId": "s", "update": data}}).encode()

            def update(kind, text):
                return notice({"sessionUpdate": kind, "content": {"type": "text", "text": text}})

            yield b'{"id":1,"result":{"agentCapabilities":{"promptCapabilities":{"image":true}}}}'
            yield b'{"id":2,"result":{"sessionId":"s"}}'
            yield b'{"id":3,"result":{}}'
            messages = [json.loads(line) for line in self.stdin.getvalue().splitlines()]
            assert [m["method"] for m in messages] == ["initialize", "session/new", "session/set_model",
                                                       "session/prompt"]
            assert messages[1]["params"] == {"cwd": self.cwd, "mcpServers": []}
            assert messages[2]["params"] == {"sessionId": "s", "modelId": "gemini-4-carbon-low"}
            requests.append(messages[3]["params"]["prompt"])
            yield update("agent_thought_chunk", "not in reply")
            if len(requests) == 1:
                text = json.dumps({key: {"content": "", "bash": {"command": "printf ok"}}})
            elif len(requests) == 2:
                text = '{"content":"quoted","bash":{"command":"never run"}}'
            else:
                # Claude calls the tool as a function. The CLI refuses it; nothing after the refusal is read.
                yield update("agent_message_chunk", "Checking.")
                yield notice({"sessionUpdate": "usage_update", "used": 150, "_meta": {"antigravity": {"turnUsage": {
                    "inputTokens": 100, "cachedReadTokens": 40, "outputTokens": 10}}}})
                yield notice({"sessionUpdate": "tool_call", "status": "failed", "name": native[0], "args": native[1]})
                raise AssertionError("read past the refused call")
            yield update("agent_message_chunk", text[:10])
            yield update("agent_message_chunk", text[10:])
            yield b'{"id":4,"result":{"stopReason":"end_turn","usage":{"inputTokens":120,"outputTokens":9}}}'

    monkeypatch.setattr(agy.osutil, "popen", Process)
    monkeypatch.setattr(agy.osutil, "kill_tree", stopped.append)
    cfg = session.new_config(tmp_path, interactive=True, overrides={"provider": "antigravity",
                                                                   "model": "gemini-4-carbon-low"})
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    a = agent.Agent(tmp_path)
    a.start()
    path = tmp_path / "screenshot.png"
    path.write_bytes(PNG)
    a.items = [a.provider.user([{"type": "input_text", "text": "compare"},
                                {"type": "input_image", "image_url": str(path)}, agent.image_part(JPEG)])]
    a.save_transcript()
    path.unlink()
    first = a.call_model()
    assert first["usage"]["input_tokens"] == 120 and first["usage"]["output_tokens"] == 9
    rows, calls, _ = a.provider.digest(first)
    assert json.loads(calls[0]["arguments"]) == {"command": "printf ok"}
    a.items.extend(rows + [a.provider.tool_result(calls[0]["call_id"], "ok"), a.provider.note("follow up")])
    _, calls, text = a.provider.digest(a.call_model())
    assert not calls and text == '{"content":"quoted","bash":{"command":"never run"}}'
    assert len(stopped) == 2 and a._abort is None and a._last_transport == "antigravity-acp"
    third = a.call_model()
    _, calls, text = a.provider.digest(third)
    assert text == "Checking." and json.loads(calls[0]["arguments"]) == native[1] and calls[0]["name"] == "bash"
    assert third["usage"]["input_tokens"] == 140 and third["_provider_context_tokens"] == 150
    # A built-in function, or anything that is not one of this request's tools, still ends the request.
    native[0] = "list_resources"
    with pytest.raises(agent.ModelError, match="built-in tool"):
        a.call_model()
    assert len(stopped) == 4
    for blocks in requests:
        assert [part["type"] for part in blocks] == ["text", "image", "image"]
        assert [part["mimeType"] for part in blocks[1:]] == ["image/png", "image/jpeg"]
        assert [base64.b64decode(part["data"]) for part in blocks[1:]] == [PNG, JPEG]
        assert "base64" not in blocks[0]["text"] and "freehand-image:" not in blocks[0]["text"]
        parts = json.loads(blocks[0]["text"].splitlines()[0])["content"]
        assert parts[0]["text"] == "compare" and [p["attachment"] for p in parts[1:]] == [1, 2]
    assert "follow up" in requests[1][0]["text"] and "printf ok" in requests[1][0]["text"]
    assert account.forgotten == []  # "s" is not a conversation ID, so nothing is passed to the delete command.
    assert a.items[0]["content"][1]["image_url"]["url"].startswith("freehand-image:")


@pytest.mark.parametrize("image", [PNG, JPEG, GIF, WEBP])
def test_image_only_and_text_parts(image):
    item = providers.Antigravity().user([agent.image_part(image)])
    history, blocks = agy.prompt([item])
    assert "base64" not in history and base64.b64decode(blocks[0]["data"]) == image
    message = {"role": "user", "content": [{"type": "text", "text": "hello"}]}
    history, blocks = agy.prompt([message])
    assert json.loads(history) == message and not blocks


@pytest.mark.parametrize("url", ["https://example.invalid/a.png", "file:///not-an-attachment.png",
                                 "data:image/png;base64,!!!", "data:image/jpeg;base64,iVBORw0KGgo="])
def test_invalid_image_is_not_sent(url):
    with pytest.raises(cli_auth.Error):
        agy.prompt([providers.Antigravity().user([{"type": "input_image", "image_url": url}])])


def test_acp_requires_native_images_and_never_grants_permissions():
    for event, expected in [(b'{"id":1,"result":{"agentCapabilities":{}}}', "image support"),
                            (b'{"id":1,"method":"session/request_permission"}', "unavailable")]:
        proc = NS(stdin=io.BytesIO(), stdout=[event])
        with pytest.raises(cli_auth.Error, match=expected):
            agy.exchange(proc, "scratch", "model", [])
        assert len(proc.stdin.getvalue().splitlines()) == 1


@pytest.mark.parametrize("cancel", [True, False])
def test_image_request_stops_acp(account, tmp_path, monkeypatch, cancel):
    import threading

    a = agent.Agent(tmp_path)
    stopped = threading.Event()

    class Process:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def exchange(*args):
        if cancel:
            a.cancel()
        assert stopped.wait(2)
        raise ValueError

    monkeypatch.setattr(agy, "exchange", exchange)
    monkeypatch.setattr(agy.osutil, "popen", lambda *args, **kwargs: Process())
    monkeypatch.setattr(agy.osutil, "kill_tree", lambda proc: stopped.set())
    body = {"items": [providers.Antigravity().user([agent.image_part(PNG)])], "tools": [], "prompt": "", "model": "m"}
    with pytest.raises(agent.Cancelled if cancel else cli_auth.Error) as caught:
        agy.request(a, body, 5 if cancel else 0.01)
    assert a._abort is None and (cancel or caught.value.status == 408)


CONVERSATION = "0f8fad5b-d9cb-469f-a165-70867728950e"


def stream(reply, steps=((2000, 60000), (49, 61951))):
    """What the CLI prints: the conversation it saved, each model step it took, then their total."""
    rows = [{"event": "init", "conversation_id": CONVERSATION}]
    rows += [{"event": "step_update", "step_update": {"step_type": "agent_response", "usage": {
        "input_tokens": plain, "cache_read_tokens": cached}}} for plain, cached in steps]
    usage = {"input_tokens": sum(s[0] for s in steps), "cache_read_tokens": sum(s[1] for s in steps)}
    rows.append({"event": "result", "result": {"status": "SUCCESS", "structured_output": reply, "usage": usage}})
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


def session_agent(tmp_path):
    cfg = session.new_config(tmp_path, interactive=True, overrides={"provider": "antigravity"})
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    a = agent.Agent(tmp_path)
    a.start()
    return a


def test_long_history_every_tool_and_context_count(account, monkeypatch, tmp_path):
    seen = []
    question = {"questions": [{"title": "Which one?"}]}
    replies = iter([{"content": "asking", "request_user_input": question, "bash": None},
                    {"content": "done", "bash": {}}])

    class Process:
        returncode = 0

        def __init__(self, args, cwd, **kwargs):
            assert kwargs["stderr"] == subprocess.PIPE
            self.contents = (Path(cwd) / ".agents" / "agents" / "freehand.md").read_text(encoding="utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def communicate(self, data, timeout):
            seen.append((json.loads(data)["message"]["content"], self.contents))
            return stream(next(replies)), b""

    monkeypatch.setattr(agy.osutil, "popen", Process)
    a = session_agent(tmp_path)
    a.user_input = NS(spec=questions.SPEC)  # As in a web or desktop session, where the person can be asked.
    # The CLI keeps the first 192,000 bytes of a message and drops the rest: the person's latest request.
    a.items = [a.provider.note("first"), a.provider.note("x" * agy.MESSAGE_LIMIT), a.provider.note("latest request")]
    first = a.call_model()
    message, contents = seen[0]
    assert message == agy.POINTER and "x" * 100 not in message
    record = contents.split("<conversation>\n")[1].split("\n</conversation>")[0]
    assert [json.loads(line) for line in record.splitlines()] == a.items
    assert contents.index("calling the `finish` function") < contents.index("<conversation>")
    assert "`bash` or `request_user_input`" in contents
    usage = first["usage"]
    assert usage["input_tokens"] == 124000 and usage["input_tokens_details"]["cached_tokens"] == 121951
    a.account(first)
    # Two CLI steps read the history twice. The conversation holds what the last step read, cached or not.
    assert a.meta["last_context_tokens"] == 62000 and a.meta["input_tokens"] == 124000
    _, calls, text = a.provider.digest(first)
    assert text == "asking" and [call["name"] for call in calls] == ["request_user_input"]
    assert json.loads(calls[0]["arguments"]) == question
    assert account.forgotten == [CONVERSATION]
    a.items = [a.provider.note("short")]
    _, calls, text = a.provider.digest(a.call_model())
    assert text == "done" and not calls
    assert json.loads(seen[1][0]) == a.items[0] and "<conversation>" not in seen[1][1]


def test_long_history_with_images_goes_to_agent_file(account, monkeypatch):
    seen = {}

    def image_request(agent, args, cwd, body, blocks, key, timeout):
        contents = (Path(cwd) / ".agents" / "agents" / "freehand.md").read_text(encoding="utf-8")
        seen.update(blocks=blocks, contents=contents, key=key)
        return {}

    monkeypatch.setattr(agy, "image_request", image_request)
    image = providers.Antigravity().user([agent.image_part(PNG)])["content"][0]
    items = [{"role": "user", "content": [{"type": "text", "text": "y" * agy.MESSAGE_LIMIT}, image]}]
    agy.request(NS(), {"items": items, "tools": agent.tool_specs(), "prompt": "p", "model": "m"}, 5)
    assert seen["blocks"][0] == {"type": "text", "text": agy.POINTER} and seen["blocks"][1]["type"] == "image"
    contents = seen["contents"]
    assert '"attachment": 1' in contents and "tools: []" in contents and "inheritMcp: false" in contents
    assert contents.index("<conversation>") < contents.index("no callable functions")
    assert seen["key"] in json.loads(contents.splitlines()[-1])["required"]
    # A summary or title request has no tools to explain.
    assert "callable" not in agy.instructions({"prompt": "", "tools": []}, None, {})
    assert "no tools" in agy.instructions({"prompt": "", "tools": []}, None)


@pytest.mark.parametrize("reply", [{"content": "", "bash": {"command": " "}}, {"content": "", "bash": {"cmd": "ls"}},
                                   {"content": "", "bash": {"command": "ls", "timeout_s": True}},
                                   {"content": "", "bash": "ls"}, {"content": "", "bash": []},
                                   {"content": "x", "request_user_input": {"questions": "one"}},
                                   {"content": "x", "manage_task": {"Action": "list"}}, {"content": ""},
                                   {"content": "", "bash": None}, {"bash": {"command": "ls"}}])
def test_malformed_tool_fields_are_not_calls(reply):
    with pytest.raises(cli_auth.Error):
        agy.assistant(reply, {"tools": agent.tool_specs(), "model": "m"}, {})


def test_tool_arguments_as_json_text():
    out = agy.assistant({"content": "", "bash": '{"command": "ls", "timeout_s": 5}'},
                        {"tools": agent.tool_specs(), "model": "m"}, {})
    assert json.loads(out["output"]["tool_calls"][0]["function"]["arguments"]) == {"command": "ls", "timeout_s": 5}
    assert "_provider_context_tokens" not in out


@pytest.mark.parametrize("error,status,expected", [
    ("serializing trajectory: maxMessageTokens must be positive, got 0 private", "UNKNOWN", (413, agy.OVERFLOW)),
    ("private request failed", "RESOURCE_EXHAUSTED", (429, agy.QUOTA)),
    ("private: you have exhausted your quota of tokens", "UNKNOWN", (429, agy.QUOTA)),
    ("private", "UNKNOWN", (0, "Antigravity failed. Check `agy login --status`, `agy models` and `agy usage`."))])
def test_cli_failures_are_named_without_their_text(account, monkeypatch, tmp_path, error, status, expected):
    class Process:
        returncode = 3

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def communicate(self, data, timeout):
            out = [{"event": "init", "conversation_id": "../" + CONVERSATION},
                   {"event": "result", "result": {"status": "ERROR", "error": error}}]
            report = b"error: private\nAGY_ERROR: " + json.dumps({"short_error": error, "status": status}).encode()
            return b"".join(json.dumps(row).encode() + b"\n" for row in out), report + b"\n"

    monkeypatch.setattr(agy.osutil, "popen", Process)
    a = session_agent(tmp_path)
    a.items = [a.provider.note("question")]
    with pytest.raises(providers.HTTPStatusError) as caught:
        a.provider.send(a, None, "antigravity")
    assert (caught.value.status, caught.value.body) == expected and "private" not in caught.value.body
    # An overflow sends the agent to compaction instead of ending the turn.
    assert compaction.overflow(agent.ModelError(caught.value.status, caught.value.body)) == (expected[0] == 413)
    assert not account.forgotten  # Only an ID in the CLI's own format is ever passed to its delete command.
