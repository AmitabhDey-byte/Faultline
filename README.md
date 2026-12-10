# Faultline

Faultline is a terminal companion for Linux developers. It explains failed commands in place with a short summary, a probable cause, and a suggested next step. Local rules work offline. An optional remote model can reason over the command and the error text you choose to share.

Faultline keeps diagnosis close to the command. It shows its confidence and leaves decisions and fixes to you.

## Features

- Interactive failure detection for Bash and Zsh.
- Explicit execution with live stdout and stderr, bounded diagnostic capture, and the child’s exit status.
- Manual diagnosis from an argument, a pipe, or interactive input.
- Local rules and optional OpenAI-compatible cloud inference with consent and secret redaction.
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

## Cloud inference

Faultline accepts the full URL of an OpenAI-compatible Chat Completions endpoint. Its request uses system and user messages and expects a JSON object in the first returned message. Configure the URL and model before enabling the provider. The API key setting is the **name** of an environment variable. Leave it empty only if your service accepts unauthenticated requests.

The following example uses Google Gemma 4 26B A4B. Cloudflare lists and hosts this model, and its model page documents Chat Completions compatibility. It is a mixture-of-experts deployment with approximately 4 billion active parameters. Model and endpoint selection are explicit. Provision your own Workers AI account and scoped token to use it. [Cloudflare model documentation](https://developers.cloudflare.com/workers-ai/models/gemma-4-26b-a4b-it/) · [Cloudflare Chat Completions documentation](https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/) · [Google model specifications](https://docs.cloud.google.com/gemini/platform/models/open-models/use-gemma)

~~~bash
# Set CLOUDFLARE_ACCOUNT_ID and export CLOUDFLARE_API_TOKEN in your shell.
faultline config endpoint \
  "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/ai/v1/chat/completions"
faultline config model @cf/google/gemma-4-26b-a4b-it
faultline config api_key_env CLOUDFLARE_API_TOKEN
faultline config provider openai-compatible
faultline diagnose 'PermissionError: permission denied'
~~~

In a terminal, Faultline shows a redacted preview and asks separately for cloud consent. Pass `--cloud` to `diagnose` or `run` to give consent for that invocation, including in scripts. Pass `--local` to force offline diagnosis. `faultline config auto_cloud true` gives standing consent for the configured endpoint and model. Changes to the endpoint, model, provider or key reference made through the CLI reset it. If you edit the TOML directly, review `auto_cloud` before changing where it sends data.

Timeouts, connectivity issues, rate limits, and responses that fail schema validation produce a short warning followed by local diagnosis. The integration is tested with mocked inference, so the account-specific credentials, policies and live availability remain deployment checks.

## Configuration

`faultline config` prints the effective settings and `faultline config KEY VALUE` updates one setting. Faultline creates `$XDG_CONFIG_HOME/faultline/config.toml` on the first change, defaulting to `~/.config/faultline/config.toml` when no absolute XDG path is set.

| Key | Default | Meaning |
| --- | --- | --- |
| `provider` | `"local"` | `local` or `openai-compatible` |
| `endpoint` | `""` | Full Chat Completions URL. Remote endpoints require HTTPS. |
| `model` | `""` | Provider model identifier |
| `api_key_env` | `""` | Environment variable containing a bearer token |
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

Run the suite on Linux with Bash and Zsh on `PATH` to exercise both interactive hooks. Tests use temporary configuration, history, and pseudo-terminals. Inference tests use HTTPX mocks and need no API credentials.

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
