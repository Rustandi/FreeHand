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
- Freehand uses [headless mode](https://antigravity.google/docs/cli/headless/) in a temporary workspace with a
  custom agent that excludes default tools. Freehand executes structured bash requests with your permissions.
  The CLI may retain its own conversation history in addition to Freehand's session files.
- Each call replays the current transcript as role-labeled text, including edits and tool results. This is not native
  chat history. The CLI returns the answer as a whole. Image attachments and `max_output_tokens` are not supported.
