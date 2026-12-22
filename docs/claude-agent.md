# Claude Agent

This experimental provider uses the installed `claude` binary through the Claude Agent SDK. It is not the
`anthropic` Messages API provider. Results are not directly comparable with Freehand’s API benchmarks.

Install Claude Code 2.1.248 or newer. Freehand requires a version that treats replayed text literally instead of
expanding file mentions or running slash commands. Sign in through Claude Code, not through Freehand.
The SDK is installed with Freehand by default. From this checkout:

```sh
uv tool install .
claude auth login                 # skip if already signed in with a subscription
freehand login claude --default
freehand status
freehand models --provider claude-agent
freehand check --provider claude-agent --model opus
freehand --provider claude-agent --model opus
```

`freehand login claude` (alias `freehand login claude-agent`) verifies the existing subscription without changing
providers unless you pass `--default`. The terminal `/login` menu can also verify and select Claude Code.
Freehand records the last successful check with an empty `claude-agent-verified` file, not a token. `freehand status`
rechecks the sign-in. `freehand login anthropic` remains separate and uses API billing.

In the browser or desktop app, go to **Settings → Models → Add connection → Claude Code → Verify subscription**.
Choose a model from the connection's list. To check again after switching accounts, use **Verify subscription**.
Desktop builds include the SDK but still require the installed `claude` command. For a development checkout use
`uv sync --extra dev` and `uv run --no-sync freehand web`.

Before distributing an integration, review Anthropic's
[Agent SDK authentication requirements](https://code.claude.com/docs/en/agent-sdk/overview), including its
prior approval requirement for third-party products offering subscription login or rate limits.

`check` sends a short task and executes a shell tool in a temporary directory. It consumes subscription usage.
`/model` lists the models Claude Code reports. You can also specify an exact model ID. The available models and
reasoning levels depend on Claude Code and your plan. Log out with `claude auth logout`.

Freehand runs the SDK in a separate Python process. The adapter checks Claude Code's account metadata before
sending a prompt. It does not read or store a Claude credential. The adapter strips Anthropic API environment
variables and rejects custom endpoints, API keys, gateways, and `request_extra`. `max_output_tokens` is forwarded as
`CLAUDE_CODE_MAX_OUTPUT_TOKENS`, including during compaction. Claude Code controls the effective limit.

Claude Code runs in a temporary directory with built-in tools, project settings and session persistence disabled.
Freehand's tool is registered with the SDK as an in-process MCP tool. Its callback waits for the result from
Freehand; it does not run a shell. **Freehand still runs commands with your permissions**, as with other providers.

A tool result and accompanying status notes can continue the pending SDK query when the transcript prefix, tools,
model, prompt and effort still match. Follow-up messages also reuse the SDK client while it is warm.
A transcript edit, model change or expired worker requires replay. Claude Code
accepts a user prompt rather than a Messages array, so previous text messages are serialized with role labels on
replay. This is not equivalent to native message history. Inline PNG, JPEG, WebP and GIF images are sent as
SDK image blocks. Remote image URLs are rejected. Freehand still saves its own
session history and traces. The SDK may add its own instructions or manage context separately.
