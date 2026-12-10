# Faultline

Faultline is a terminal companion for Linux developers. It explains failed commands in place with a short summary, a probable cause, and a suggested next step. Use built-in offline rules, a model running on your machine, your own Gemini, OpenAI, or Grok API key, or prepaid Cloudflare inference.

Faultline keeps diagnosis close to the command. It shows its confidence and leaves decisions and fixes to you.

## Features

- Interactive failure detection for Bash and Zsh.
- Explicit execution with live stdout and stderr, bounded diagnostic capture, and the child’s exit status.
- Manual diagnosis from an argument, a pipe, or interactive input.
- Local models through a loopback Chat Completions server.
- Gemini, OpenAI, Grok, and custom provider support with your own API key.
- Opt-in Cloudflare Workers AI with prepaid credits purchased through hosted UPI checkout.
- Compact Rich panels and local, clearable SQLite history.

## Install

Use Linux and Python 3.11 or newer. From this checkout, install the CLI with [pipx](https://pipx.pypa.io/stable/installation/).

~~~bash
pipx install .
faultline version
~~~

You can also install into an active virtual environment with `python -m pip install .`. Keep its `bin` directory on `PATH` in shells that should use the hook.

## Bash and Zsh setup

~~~bash
faultline init                 # Detect the current or configured shell
faultline init --shell bash    # ~/.bashrc
faultline init --shell zsh     # $ZDOTDIR/.zshrc or ~/.zshrc
~~~

Open a new interactive shell to activate the hook. Bash login shells need their login startup file to source `.bashrc`. For a custom startup path or a `ZDOTDIR` that your shell does not export, pass `--rc /path/to/.zshrc`. Re-running `init` refreshes the hook and keeps a single startup block.

After a failed command, the hook asks whether to explain it. Press Enter or type `y` to accept. Bash uses interactive history to identify the command and preserves existing `PROMPT_COMMAND` entries. Zsh uses its `preexec` and `precmd` hook arrays. Shell hooks collect the command text and exit status only. Use `faultline run` or `faultline diagnose` for an explanation based on error output.

Set `faultline config auto_detect false` to disable automatic prompts. The change takes effect on the next detected failure. To remove the integration, delete the block between the Faultline comments in your startup file and restart the shell.

## Use it

~~~console
$ faultline run -- python -c "raise ModuleNotFoundError(\"No module named 'torch'\")"
Traceback (most recent call last):
  File "<string>", line 1, in <module>
ModuleNotFoundError: No module named 'torch'
╭─ Faultline · Analysis ───────────────────────────────────────────────────────╮
│ Error type                                                                   │
│ Python import error                                                          │
│                                                                              │
│ Summary                                                                      │
│ Python could not import torch.                                               │
│                                                                              │
│ Root cause                                                                   │
│ The module is unavailable on the active interpreter’s import path.           │
│                                                                              │
│ Suggested solution                                                           │
│ python -m pip install torch                                                  │
│                                                                              │
│ Why it should work                                                           │
│ Installing the dependency in that interpreter’s environment makes it         │
│ available to your script.                                                     │
│                                                                              │
│ Confidence: High  ·  Provider: Local rules                                    │
╰──────────────────────────────────────────────────────────────────────────────╯
$ echo $?
1
~~~

This example deliberately raises the exception, so it works independently of the installed packages.

~~~bash
faultline                          # Show commands and help
faultline run -- python train.py    # Diagnose a failing invocation
faultline run --passthrough -- vim notes.txt
printf '%s\n' 'PermissionError: access denied' | faultline diagnose
faultline diagnose "ModuleNotFoundError: No module named 'torch'"
faultline config
faultline history --limit 5
faultline history --clear
~~~

Put Faultline options before `--` and child arguments after it. For a child expression involving shell builtins, a pipeline, or redirects, explicitly invoke your shell, for example `faultline run -- bash -c 'generate | consume'`. Faultline writes its diagnostic panels to stderr.

## Choose an inference provider

`local` uses built-in offline rules and is the default. When a configured model fails or you decline cloud consent, Faultline falls back to those rules.

### Run a model offline

Run a local Chat Completions server such as [Ollama](https://docs.ollama.com/api/openai-compatibility). With Ollama, start the service with `OLLAMA_NO_CLOUD=1` and pull or import the model while online. A previously installed local model works without an internet connection. [Ollama configuration](https://docs.ollama.com/faq) · [Qwen Coder model sizes](https://ollama.com/library/qwen2.5-coder)

~~~bash
# In the terminal that runs Ollama, or set this variable on its service.
OLLAMA_NO_CLOUD=1 ollama serve

# In another terminal, download once and configure Faultline.
ollama pull qwen2.5-coder:3b
faultline config model qwen2.5-coder:3b
faultline config provider offline
faultline diagnose 'PermissionError: permission denied'
~~~

Faultline defaults to `http://127.0.0.1:11434/v1/chat/completions`. Set `offline_endpoint` to another compatible loopback service if needed. Faultline uses loopback addresses exclusively in offline mode. Use a local-only runner so it processes requests on your machine.

### Bring your own API key

Export the key in your shell, choose a Chat Completions model available to your account, then select the provider.

| Provider | Default key variable | API documentation |
| --- | --- | --- |
| `gemini` | `GEMINI_API_KEY` | [Gemini API](https://ai.google.dev/gemini-api/docs/openai) |
| `openai` | `OPENAI_API_KEY` | [OpenAI API](https://platform.openai.com/docs/api-reference/chat/create) |
| `grok` | `XAI_API_KEY` | [Grok API](https://grok.com/product/api/chat) |

~~~bash
faultline config model MODEL_ID
faultline config provider gemini
faultline diagnose --cloud 'PermissionError: permission denied'
~~~

The named providers use their official endpoints and the key variables in the table. Your key stays in the environment. Your provider handles usage and billing directly.

Existing custom endpoints still work through `openai-compatible`. Set `endpoint` to the full Chat Completions URL, specify `model`, and set `api_key_env` when the endpoint requires authentication.

### Buy paid Cloudflare inference

Set `cloud_url` to a deployed Faultline cloud service. The service provides its own price and grant of credits. Purchases are one-time and use Hyperswitch hosted UPI checkout. [Deploy the cloud service](server/README.md)

~~~bash
faultline config cloud_url https://faultline.example.com
faultline config provider cloudflare
faultline cloud buy
# Open the checkout link on a UPI-capable device and complete payment.
faultline cloud status
faultline diagnose --cloud 'PermissionError: permission denied'
~~~

Each successful paid diagnosis uses one credit. `cloud buy` resumes an existing pending purchase for this installation. `cloud status` verifies the payment on the server and shows available credits. The local access token lives in `$XDG_STATE_HOME/faultline/cloud/` or `~/.local/state/faultline/cloud/` under the service origin. Keep this directory private and back it up if you need the same credits on a new installation.

### Control what goes online

In a terminal, Faultline shows a redacted preview and asks for consent before cloud diagnosis. Pass `--cloud` to consent for an invocation, including in scripts. Pass `--local` to keep the invocation offline. `faultline config auto_cloud true` gives standing consent and can spend prepaid credits when `cloudflare` is selected. Changing the provider, cloud service, model, custom endpoint, or key reference through the CLI resets standing consent. Review `auto_cloud` when editing the TOML manually.

## Configuration

`faultline config` prints the effective settings and `faultline config KEY VALUE` updates one setting. Faultline creates `$XDG_CONFIG_HOME/faultline/config.toml` on the first change, defaulting to `~/.config/faultline/config.toml` when no absolute XDG path is set.

| Key | Default | Meaning |
| --- | --- | --- |
| `provider` | `"local"` | `local`, `offline`, `gemini`, `openai`, `grok`, `cloudflare`, or `openai-compatible` |
| `endpoint` | `""` | Full Chat Completions URL for the custom provider |
| `offline_endpoint` | `"http://127.0.0.1:11434/v1/chat/completions"` | Loopback URL for a local model server |
| `cloud_url` | `""` | Origin of the paid Faultline service |
| `model` | `""` | Model identifier for offline, named, and custom LLM providers |
| `api_key_env` | `""` | Bearer token environment variable for the custom provider |
| `auto_detect` | `true` | Prompt after failures detected by the shell hook |
| `auto_cloud` | `false` | Grant standing cloud consent for diagnoses |
| `timeout` | `12.0` | HTTP timeout in seconds per network operation, greater than zero and up to 120 |
| `history_limit` | `50` | Maximum retained diagnoses, up to 10,000. Set to `0` to disable and clear history. |

## Privacy and security

Cloud requests are opt-in. Faultline sends the available redacted command text, exit status and bounded output tails. It does not send an environment dump, shell history log, or working directory listing. It masks common credential assignments, headers, tokens, keys, and recognizable secret environment values. Redaction is heuristic. Review the preview before approving sensitive requests, or force local diagnosis.

History stores timestamps, exit statuses, providers, confidence and redacted summaries. Summaries can still contain details derived from your error text. The database lives in `$XDG_STATE_HOME/faultline/history.sqlite3` or `~/.local/state/faultline/history.sqlite3`. `faultline history --clear` deletes all saved diagnoses. Captured streams are buffered in memory and are never saved to the database.

Faultline never runs suggested fixes, elevates permissions, or adds telemetry. `init` explicitly installs user-level startup hooks. No background service is required.

## Architecture

| Component | Responsibility |
| --- | --- |
| `faultline/cli.py` | Typer commands, consent, and Rich rendering |
| `faultline/config.py` | Validated TOML configuration and private file writes |
| `faultline/core.py` | Diagnostic data, redaction, and offline rules |
| `faultline/llm.py` | Provider contract, HTTP client, and response validation |
| `faultline/cloud.py`, `server/` | Prepaid checkout and Cloudflare inference service |
| `faultline/shell.py`, `shell/` | Shell installation, command execution, and stream capture |
| `faultline/storage.py` | SQLite history and retention |

## Develop and test

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest -q
python -m build
~~~

Run the suite on Linux with Bash and Zsh on `PATH` to exercise both interactive hooks. Tests use temporary configuration, history, and pseudo-terminals. Inference tests use HTTPX mocks and need no API credentials. Run `node --test server/worker.test.mjs` with Node.js 22+ to exercise checkout and credit accounting with SQLite and mocked external services.

## Known limitations

- The hooks evaluate the status of the whole command line. An earlier command or pipeline segment can fail while the overall status is zero. Bash commands omitted from history and interrupted commands can be skipped.
- Capture mode pipes stdout and stderr separately and inherits stdin. Programs may buffer output or change behavior when they see a pipe. For editors, pagers, and interactive programs with terminal-specific output, use `--passthrough`. Output that goes directly to the terminal or is redirected by the child cannot be captured.
- Capture retains up to 8 KiB of each stream and is intended for foreground commands. Use passthrough for commands that leave descendants using inherited output streams.
- The original command output is streamed as-is. Redaction applies to diagnosis and transmission. Local rules recognize a limited set of errors, and cloud responses may be wrong. Suggested fixes are unverified.
- Faultline is supported on Linux. Live cloud behavior depends on your configured model, endpoint, and account.

## Roadmap

- Expand offline patterns using reproducible Linux developer errors.
- Evaluate optional PTY capture for programs that need a terminal on stdout and stderr.
- Add package distribution after installation and shell compatibility are exercised across more Linux distributions.

## Contribute

Keep changes focused. For a bug report, include the shell and Faultline versions, a minimal reproducible command, the expected status, and sanitized output. For a patch, add a regression case when behavior changes and run the Linux test suite. Use mock responses for inference changes.

## License

Faultline is released under the [MIT License](LICENSE).
