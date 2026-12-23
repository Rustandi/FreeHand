"""Google AI through the signed-in Antigravity CLI. No OAuth material passes through Freehand."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any
import uuid

try:
    from . import cli_auth, osutil
except ImportError:
    import cli_auth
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


# The CLI accepts a single text message, not native tool history. Ask it for one structured assistant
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
        reply = result["structured_output"]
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
        usage = result.get("usage") or {}
        return {"output": output, "status": "completed", "model": body["model"], "usage": {
            "input_tokens": int(usage.get("input_tokens", 0)), "output_tokens": int(usage.get("output_tokens", 0)),
            "input_tokens_details": {"cached_tokens": int(usage.get("cache_read_tokens", 0))},
            "output_tokens_details": {"reasoning_tokens": int(usage.get("thinking_tokens", 0))}}}
    except (IndexError, KeyError, AttributeError, TypeError, ValueError):
        # Neither stderr nor error envelopes are safe for a trace: they can echo private inputs.
        raise cli_auth.Error("Antigravity did not return a valid reply. Check `agy models` and `agy usage`.") from None


def request(agent: Any, body: dict, timeout: float) -> dict:
    if any(isinstance(item.get("content"), list) for item in body["items"]):
        raise cli_auth.Error("Antigravity CLI accepts text only. Remove images or switch providers.")
    history = "\n".join(json.dumps(item, ensure_ascii=False) for item in body["items"])
    data = json.dumps({"event": "user", "message": {"content": history}}).encode() + b"\n"
    with tempfile.TemporaryDirectory() as cwd:
        args = signed_in(cwd)
        path = Path(cwd) / ".agents" / "agents" / "freehand.md"
        path.parent.mkdir(parents=True)
        path.write_text(_AGENT + body["prompt"], encoding="utf-8")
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
