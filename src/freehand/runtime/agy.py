"""Google AI through the signed-in Antigravity CLI. No OAuth material passes through Freehand."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Any
import uuid

try:
    from . import cli_auth, imagefiles, osutil
except ImportError:
    import cli_auth
    import imagefiles
    import osutil

LABEL = "Google AI (Antigravity)"
ACCOUNT = "Google AI sign-in"
LOGIN = "agy login"
LOGOUT = "agy logout"
BASE = "https://antigravity.google"
INSTALL = "Install Antigravity CLI 1.6.1 or newer, then run `agy login`."
SIGN_IN = "Sign in with `agy login`, then run `freehand login google`."
CONFIG_ERROR = "Antigravity uses `agy login`, not an API key, gateway, request overrides or output token cap."
_verification = cli_auth.Verification("antigravity-verified")
verified = _verification.verified
remember = _verification.remember


def valid(cfg: dict) -> bool:
    return (cfg.get("auth") in (None, "auto") and not cfg.get("api_key_env") and not cfg.get("gateway")
            and not cfg.get("request_extra") and cfg.get("max_output_tokens") is None
            and (cfg.get("api_base") or BASE).rstrip("/") == BASE)


def problem(cfg: dict) -> str | None:
    if not valid(cfg):
        return CONFIG_ERROR
    return None if cli_auth.executable("agy") else INSTALL


def environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(
        ("GOOGLE_", "GEMINI_", "CLOUDSDK_", "VERTEX_", "ANTHROPIC_", "OPENAI_"))}


def command(cwd: str) -> list[str]:
    cli = cli_auth.executable("agy")
    if not cli:
        raise cli_auth.Error(INSTALL)
    # Don't inherit a Gemini key, Cloud project, custom model or auto-approved tools from the user's CLI settings.
    settings = {"modelProvider": "", "customModelsConfig": {}, "gcp": {}, "trustedWorkspaces": [cwd],
                "agentMode": "", "toolPermission": "strict"}
    return [cli, "--no-server", "--settings", json.dumps(settings)]


def inspect_cli(args: list[str], cwd: str, *, status: bool = False) -> bytes:
    try:
        result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, env=environment(), timeout=30,
                                stdout=subprocess.DEVNULL if status else subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise cli_auth.Error("Antigravity timed out. Check `agy login --status` and `agy models`.") from None
    except OSError:
        raise cli_auth.Error(INSTALL) from None
    if result.returncode:
        if status and result.returncode == 1:
            remember(False)
            raise cli_auth.Error(SIGN_IN, 401)
        raise cli_auth.Error("Could not check Antigravity. Check `agy --version` and `agy models`.")
    return result.stdout or b""


def signed_in(cwd: str) -> list[str]:
    args = command(cwd)
    inspect_cli([*args, "login", "--status"], cwd, status=True)
    return args


def models() -> list[str]:
    with tempfile.TemporaryDirectory() as cwd:
        raw = inspect_cli([*signed_in(cwd), "models"], cwd)
    # The first column is the exact model slug (including the reasoning level), not the display name.
    names = dict.fromkeys(match[1] for line in raw.decode("utf-8", "replace").splitlines()
                          if (match := re.match(r"^([a-z0-9][a-z0-9._-]*)\s+\S", line)))
    if not names:
        raise cli_auth.Error("Antigravity did not list any models. Check `agy models`.")
    return list(names)


def verify() -> list[str]:
    names = models()
    remember(True)
    return names


# The CLI accepts a single prompt, not native tool history. Ask it for one structured assistant
# message; only Freehand can execute a command. Do not interpret arbitrary assistant text as a tool call.
_AGENT = """---
name: freehand
description: Freehand model adapter
excludeDefaultComponents: true
tools: []
subagent: false
---
"""


def schema(tools: list[dict]) -> dict:
    fields = {"content": {"type": "string", "description": "Assistant text, empty if only calling a tool."}}
    for tool in tools:
        fields[tool["name"]] = {**tool["parameters"], "description": tool["description"]}
    return {"type": "object", "properties": fields, "required": ["content"], "additionalProperties": False}


def response(raw: bytes, body: dict) -> dict:
    try:
        last = json.loads(raw.splitlines()[-1])
        result = last["result"]
        if last["event"] != "result" or result["status"] != "SUCCESS":
            raise ValueError
        return assistant(result["structured_output"], body, result.get("usage") or {})
    except (IndexError, KeyError, TypeError, ValueError):
        raise cli_auth.Error("Antigravity did not return a valid reply. Check `agy models` and `agy usage`.") from None


def assistant(reply: dict, body: dict, usage: dict) -> dict:
    try:
        text = reply["content"]
        if not isinstance(text, str) or set(reply) - {"content", "bash"}:
            raise ValueError
        output: dict[str, Any] = {"role": "assistant", "content": text}
        if "bash" in reply:
            args = reply["bash"]
            if (not any(t["name"] == "bash" for t in body["tools"]) or not isinstance(args, dict)
                    or not isinstance(args.get("command"), str) or not args["command"].strip()
                    or set(args) - {"command", "description", "timeout_s"}
                    or type(args.get("timeout_s", 1)) is not int or not isinstance(args.get("description", ""), str)):
                raise ValueError
            output["tool_calls"] = [{"type": "function", "id": uuid.uuid4().hex,
                                     "function": {"name": "bash", "arguments": json.dumps(args)}}]
        elif not text.strip():
            raise ValueError
        return {"output": output, "status": "completed", "model": body["model"], "usage": {
            "input_tokens": int(usage.get("input_tokens", 0)), "output_tokens": int(usage.get("output_tokens", 0)),
            "input_tokens_details": {"cached_tokens": int(usage.get("cache_read_tokens", 0))},
            "output_tokens_details": {"reasoning_tokens": int(usage.get("thinking_tokens", 0))}}}
    except (IndexError, KeyError, AttributeError, TypeError, ValueError):
        # Neither stderr nor error envelopes are safe for a trace: they can echo private inputs.
        raise cli_auth.Error("Antigravity did not return a valid reply. Check `agy models` and `agy usage`.") from None


def prompt(items: list[dict]) -> tuple[str, list[dict]]:
    """Keep the editable chat history intact. Only ACP image blocks carry pixels, never transcript text."""
    lines, images = [], []
    size = 0
    for item in items:
        content = item.get("content")
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    parts.append(part)
                    continue
                if item.get("role") != "user" or not isinstance(part, dict) or part.get("type") != "image_url":
                    raise cli_auth.Error("Antigravity expects text or an attached user image.")
                url = part.get("image_url")
                url = url.get("url") if isinstance(url, dict) else url
                if not isinstance(url, str) or not url.startswith("data:image/"):
                    raise cli_auth.Error("Attach the image to Antigravity directly instead of using a remote URL.")
                header, _, data = url.partition(";base64,")
                try:
                    raw = base64.b64decode(data, validate=True)
                except ValueError:
                    raise cli_auth.Error("Invalid Antigravity image encoding.") from None
                mime = imagefiles.image_mime(raw)
                if not mime or header != "data:" + mime:
                    raise cli_auth.Error("Antigravity requires a PNG, JPEG, GIF or WebP image with a matching type.")
                size += len(raw)
                if len(raw) > 20 * 1024**2 or size > 30 * 1024**2:
                    raise cli_auth.Error("Antigravity accepts up to 20 MiB per image and 30 MiB per prompt.")
                images.append({"type": "image", "mimeType": mime, "data": data})
                parts.append({"type": "image", "attachment": len(images)})
            item = {**item, "content": parts}
        lines.append(json.dumps(item, ensure_ascii=False))
    return "\n".join(lines), images


def exchange(proc: Any, cwd: str, model: str, blocks: list[dict]) -> tuple[str, dict]:
    """One fresh ACP session per replay. Only assistant text belongs in the reply, never thought chunks."""
    chunks = []

    def call(rid: int, method: str, **params: Any) -> dict:
        request = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        proc.stdin.write(json.dumps(request).encode() + b"\n")
        proc.stdin.flush()
        for line in proc.stdout:
            msg = json.loads(line)
            if "method" not in msg:
                if msg.get("id") != rid:
                    raise ValueError
                if (msg.get("error") or {}).get("code") == -32000:
                    remember(False)
                    raise cli_auth.Error(SIGN_IN, 401)
                return msg["result"]
            if "id" in msg:
                # This adapter grants no filesystem, terminal or tool permissions to the ACP server.
                raise cli_auth.Error("Antigravity requested an unavailable client operation.")
            if method != "session/prompt" or msg["method"] != "session/update":
                continue
            if msg["params"]["sessionId"] != params["sessionId"]:
                continue
            update = msg["params"]["update"]
            if update["sessionUpdate"] == "agent_message_chunk" and update["content"]["type"] == "text":
                chunks.append(update["content"]["text"])
            elif update["sessionUpdate"] == "tool_call":
                raise cli_auth.Error("Antigravity tried to use a built-in tool instead of Freehand's tools.")
        raise ValueError

    init = call(1, "initialize", protocolVersion=1, clientCapabilities={})
    if not init["agentCapabilities"].get("promptCapabilities", {}).get("image"):
        raise cli_auth.Error("Update Antigravity CLI to a version with ACP image support.")
    sid = call(2, "session/new", cwd=cwd, mcpServers=[])["sessionId"]
    call(3, "session/set_model", sessionId=sid, modelId=model)
    result = call(4, "session/prompt", sessionId=sid, prompt=blocks)
    if result["stopReason"] != "end_turn":
        raise cli_auth.Error("Antigravity stopped before completing the image request.")
    return "".join(chunks).strip(), result.get("usage") or {}


def image_request(agent: Any, args: list[str], cwd: str, body: dict, blocks: list[dict], key: str,
                  timeout: float) -> dict:
    agent._check_cancel()
    try:
        with osutil.popen([*args, "acp", "--agent", "freehand", "--stdio"], cwd=cwd, env=environment(),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            expired = threading.Event()

            def expire() -> None:
                expired.set()
                osutil.kill_tree(proc)

            timer = threading.Timer(timeout, expire)
            agent._set_abort(lambda: osutil.kill_tree(proc))
            timer.start()
            try:
                text, usage = exchange(proc, cwd, body["model"], blocks)
            finally:
                timer.cancel()
                agent._set_abort(None)
                osutil.kill_tree(proc)
                agent._check_cancel()
                if expired.is_set():
                    raise cli_auth.Error("Antigravity timed out.", 408)
        # A plain response is displayable, but never execute a command outside the request's envelope.
        reply = {"content": text}
        if key in text:
            envelope = json.loads(text.removeprefix("```json").removeprefix("```").removesuffix("```"))
            if not isinstance(envelope, dict) or set(envelope) != {key}:
                raise ValueError
            reply = envelope[key]
        return assistant(reply, body, {"input_tokens": usage.get("inputTokens", 0),
                                       "output_tokens": usage.get("outputTokens", 0),
                                       "cache_read_tokens": usage.get("cachedReadTokens", 0),
                                       "thinking_tokens": usage.get("thoughtTokens", 0)})
    except (OSError, KeyError, AttributeError, ValueError, TypeError):
        raise cli_auth.Error("Antigravity image request failed. Check `agy acp --help` and `agy models`.") from None


def request(agent: Any, body: dict, timeout: float) -> dict:
    history, images = prompt(body["items"])
    with tempfile.TemporaryDirectory() as cwd:
        args = signed_in(cwd)
        path = Path(cwd) / ".agents" / "agents" / "freehand.md"
        path.parent.mkdir(parents=True)
        instructions = _AGENT + body["prompt"]
        if images:
            # ACP has no --json-schema. Bind the response schema to this request so a JSON example
            # in an image or a quoted assistant message isn't mistaken for a command.
            key = "freehand_" + uuid.uuid4().hex[:12]
            envelope = {"type": "object", "properties": {key: schema(body["tools"])}, "required": [key]}
            instructions += "\n\nReturn only JSON matching this response schema:\n" + json.dumps(envelope)
        else:
            # --json-schema is delivered through the CLI's own `finish` tool. Without it the model is asked to call a
            # tool it does not have, and the run ends in SUCCESS with no structured_output.
            instructions = instructions.replace("tools: []", "tools: [finish]", 1)
        path.write_text(instructions, encoding="utf-8")
        if images:
            agent._last_transport = "antigravity-acp"
            blocks = [{"type": "text", "text": history}, *images]
            return image_request(agent, args, cwd, body, blocks, key, timeout)
        data = json.dumps({"event": "user", "message": {"content": history}}).encode() + b"\n"
        args.extend(["--agent", "freehand", "--disable-slash-commands", "--model", body["model"],
                     "--input-format", "stream-json", "--output-format", "stream-json",
                     "--json-schema", json.dumps(schema(body["tools"]))])
        agent._check_cancel()
        try:
            with osutil.popen(args, cwd=cwd, env=environment(), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
                agent._set_abort(lambda: osutil.kill_tree(proc))
                try:
                    raw, _ = proc.communicate(data, timeout=timeout)
                except BaseException:
                    osutil.kill_tree(proc)
                    raise
                finally:
                    agent._set_abort(None)
                agent._check_cancel()
        except subprocess.TimeoutExpired:
            raise cli_auth.Error("Antigravity timed out.", 408) from None
        except OSError:
            agent._check_cancel()
            raise cli_auth.Error("Could not run Antigravity. " + INSTALL) from None
    if proc.returncode:
        raise cli_auth.Error("Antigravity failed. Check `agy login --status`, `agy models` and `agy usage`.")
    return response(raw, body)
