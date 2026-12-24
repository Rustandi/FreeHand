# Google AI through Antigravity

Install [Antigravity CLI](https://antigravity.google/docs/install?tab=cli) 1.6.1 or newer on the computer running
Freehand. No Python SDK or API key is required.

```sh
agy login                         # skip if already signed in
freehand login google             # verify without changing your default
freehand models --provider antigravity
freehand --provider antigravity --model gemini-4-neon-high
```

Use `freehand login google --default` to select it for new sessions. `freehand login antigravity` is an alias.
In the terminal, use `/login` → **Use Google AI (Antigravity)**. In the browser or desktop app, choose
**Settings → Models → Add connection → Google AI (Antigravity) → Verify sign-in**, then pick a model.
Available models depend on your account. Choose the exact ID from `agy models`, including its reasoning level;
`--effort` does not override it.

Freehand checks `agy login --status` and lists models. It saves only an empty `antigravity-verified` marker for
account status. `freehand status` rechecks the sign-in. Sign out with `agy logout`. This connection is separate
from `freehand login gemini` (API key) and `freehand login vertex` (Google Cloud).

## Experimental limitations

- Requests count toward Antigravity usage. `freehand check --provider antigravity` sends a real task and runs a
  shell command in a temporary directory. Verification and model listing do not send a prompt.
- Text-only requests use [headless mode](https://antigravity.google/docs/cli/headless/). When the transcript
  includes images, Freehand uses [Antigravity ACP](https://antigravity.google/docs/acp/) to send the images
  directly to the selected model. Attach PNG, JPEG, GIF or WebP files rather than remote URLs. ACP limits
  attachments to 20 MiB each and 30 MiB total across the replayed conversation.
- Both paths use a custom agent in a temporary workspace with default tools excluded and your Antigravity MCP
  servers not inherited. The CLI still offers the model a few functions of its own (`manage_task`,
  `list_resources`, `read_resource`); Freehand tells the model to ignore them. Freehand executes structured bash
  requests with your permissions, and a question for you (`request_user_input`) reaches the browser or desktop
  app the same way.
- Each call replays the current transcript as role-labeled text, including edits and tool results. This is not native
  chat history. Freehand returns the answer as a whole. `max_output_tokens` is not supported.
- The CLI cuts a single message at 192,000 bytes and keeps its oldest part. A transcript above 180,000 bytes is
  therefore written into the temporary agent's instructions, which are not cut, and the message only points to it.
  When the transcript no longer fits the model's context window the request fails with a context-window error
  instead of being shortened: compact or trim `transcript.json`, or start a new session.
- The context figure in the status line counts cached tokens and, when the CLI took several steps, only the last
  one. Totals include every step.
- The CLI saves each call as a conversation of its own. After the call Freehand deletes that one conversation with
  `agy conversations clean`. The CLI keeps a short log of it under `~/.gemini/antigravity-cli/brain/`.
