# Faultline

Faultline explains failed commands on Windows and Linux. Open its terminal workspace to paste an error, review a probable cause, and decide what to do next. Use offline rules, a local model, Faultline's hosted tier, or your own API key.

Faultline keeps diagnosis close to the command. It shows its confidence and leaves decisions and fixes to you.

![Faultline terminal with a pixel owl, block-letter heading, and traceback editor](docs/faultline-terminal.png)

## Features

- Interactive terminal workspace for diagnosis, API setup, help, and Buy Me a Coffee.
- Automatic failure prompts for Bash and Zsh on Linux and WSL.
- Per-stage exit statuses for Bash and Zsh pipelines, including upstream failures a final exit of zero can hide.
- Explicit execution with live stdout and stderr, bounded diagnostic capture, and the child’s exit status.
- Manual diagnosis from an argument, a pipe, or interactive input.
- Read-only Git context for failed pushes, merges, commits, and branch switches.
- Fix reviews and verification for supported Python dependency failures.
- Local Error Memory that recalls relevant diagnoses and records verified fix outcomes.
- Local models through a loopback Chat Completions server.
- Gemini, OpenAI, Grok, and custom provider support with your own API key.
- Compact Rich panels and local, clearable SQLite history.

## Install

### Windows x64

With Node.js 18 or newer installed, run the following in PowerShell.

~~~powershell
npm.cmd install --global faultline-terminal
faultline
~~~

The npm package bundles the Windows executable. Node.js is required for the npm launcher.

### Debian and Ubuntu x64

Set up the signed Faultline APT repository once.

~~~bash
base=https://amitabhdey-byte.github.io/Faultline/apt
key="$(mktemp)" &&
curl -fsSL "$base/faultline-archive-keyring.asc" -o "$key" &&
sudo install -D -m 0644 "$key" /etc/apt/keyrings/faultline-archive-keyring.asc &&
rm -f "$key" &&
printf '%s\n' 'Types: deb' "URIs: $base/" 'Suites: ./' 'Architectures: amd64' \
  'Signed-By: /etc/apt/keyrings/faultline-archive-keyring.asc' | \
  sudo tee /etc/apt/sources.list.d/faultline.sources >/dev/null &&
sudo apt update &&
sudo apt install faultline
~~~

You can also download `faultline_0.4.2_amd64.deb` and install it from your download directory with `sudo apt install ./faultline_0.4.2_amd64.deb`. [Latest release](https://github.com/AmitabhDey-byte/Faultline/releases/latest)

### Standalone Linux x64 archive

From the directory containing the Linux release archive, extract and install the standalone binary.

~~~bash
unpack="$(mktemp -d)"
tar -xzf faultline-0.4.2-linux-x64.tar.gz -C "$unpack"
sudo install -m 0755 "$unpack/faultline" /usr/local/bin/faultline
faultline
~~~

The Linux binary targets glibc-based distributions. The release build uses Ubuntu 20.04 as its baseline.

### From source

Use Python 3.11 or newer and [pipx](https://pipx.pypa.io/stable/installation/).

~~~bash
pipx install .
faultline version
~~~

You can also install into an active virtual environment with `python -m pip install .`.

## Terminal workspace

Run `faultline` in a terminal. **Diagnose** opens a multiline editor for error text. **Providers** configures Ollama, hosted inference, cloud APIs, custom endpoints, or local rules. **Help** lists common workflows. **Buy Me a Coffee** shows the support link and opens it on request.

Use Tab and Shift+Tab to move focus and Enter to activate buttons. F1 opens Help, F2 opens Diagnose, F3 opens Providers, and F4 opens Support. Ctrl+G focuses the menu so you can move with the arrow keys and select with Enter. Ctrl+Q exits. Run `faultline --help` to see the command-line options.

## Shell setup

On Linux and WSL, run `faultline shell` to open a shell with automatic failure diagnosis and output capture. Run your commands normally inside it. You can choose Bash or Zsh with `faultline shell --shell bash` or `faultline shell --shell zsh`. Type `exit` to return to your original shell.

Run `faultline init --shell bash --capture` to enable output capture in new interactive Bash terminals. Existing terminals can load the updated startup files with `exec bash -l`. Run `faultline init --shell bash --no-capture` to return to status-only startup hooks. To bypass capture for a single Bash session, launch it with `FAULTLINE_NO_CAPTURE=1 bash -l`.

To add the failure prompt to your existing shell startup file, run one of these commands.

~~~bash
faultline init                 # Detect the current or configured shell
faultline init --shell bash    # ~/.bashrc
faultline init --shell zsh     # $ZDOTDIR/.zshrc or ~/.zshrc
faultline init --shell fish    # Fish conf.d startup file
faultline init --shell powershell  # Current user's PowerShell profile
~~~

Open a new interactive shell to activate the hook. Bash login shells need their login startup file to source `.bashrc`. For a custom startup path or a `ZDOTDIR` that your shell does not export, pass `--rc /path/to/.zshrc`. Re-running `init` refreshes the hook and keeps a single startup block.

After a failed command, the hook asks whether to explain it. With an API provider configured, review the context and type `y` to approve the request. Bash uses interactive history to identify the command and preserves existing `PROMPT_COMMAND` entries. Zsh uses its `preexec` and `precmd` hook arrays. The hook collects command text and exit statuses. `faultline shell` keeps a bounded output tail for the current command and a snapshot for the most recent failure in session memory.

Use `fl` or `wtf` to ask about the recent failure. In `faultline shell`, the shortcuts use that failure's captured output even after a later successful command or with automatic prompts disabled. Fish and PowerShell use manual shortcuts. PowerShell installs `Invoke-Faultline` and keeps its built-in `fl` alias for `Format-List`. The PowerShell shortcut uses the previous top-level history entry and the status available at invocation.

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
faultline                          # Open the terminal workspace
faultline run -- python train.py    # Diagnose a failing invocation
faultline run --passthrough -- vim notes.txt
printf '%s\n' 'PermissionError: access denied' | faultline diagnose
faultline diagnose "ModuleNotFoundError: No module named 'torch'"
faultline config
faultline history --limit 5
faultline history --clear
~~~

Put Faultline options before `--` and child arguments after it. For a child expression involving shell builtins, a pipeline, or redirects, explicitly invoke your shell, for example `faultline run -- bash -c 'generate | consume'`. Faultline writes its diagnostic panels to stderr.

On Windows PowerShell, try `faultline run -- cmd.exe /d /c "echo demo failed 1>&2 & exit /b 7"`. Read `$LASTEXITCODE` immediately afterward to see the child's status.

### Diagnose a pipeline

Open `faultline shell --shell bash` or `faultline shell --shell zsh` and try this read-only example.

~~~bash
printf '%s\n' hello | grep --faultline-demo-invalid-option hello | sort
~~~

`grep` reports an invalid option and `sort` can still exit zero. Faultline can show each stage’s status alongside the pipeline exit status and the current `pipefail` setting. Successful pipelines are quiet. A search with no matches or a producer stopped by an early reader stays quiet when the pipeline as a whole succeeds. If the pipeline fails, the diagnosis distinguishes these cases from unexpected nonzero statuses.

Bash reads `PIPESTATUS` and Zsh reads `pipestatus` at the prompt. Faultline never reruns the pipeline or changes `pipefail` or `errexit`. It uses the last observable foreground pipeline. If a chain leaves a later command’s status at the prompt, earlier statuses are unavailable. If a trap replaces the stage statuses, or the command text is missing or ambiguous, Faultline shows the available evidence and leaves the uncertain fields blank. A shell that exits under `set -e` before returning to a prompt has no opportunity to diagnose.

With `faultline shell`, the captured output tail combines stdout and stderr from the terminal. It can show clues such as an empty-input error, and individual output lines have no guaranteed stage attribution. An ordinary shell hook can report statuses without this output tail. To refresh an existing hook after upgrading, run `faultline init --shell bash` or `faultline init --shell zsh` and open a new session.

Per-stage capture is available in the Bash and Zsh hooks on Linux and WSL. In PowerShell and CMD, `faultline run` captures the launched process’s exit code and output. PowerShell’s `$LASTEXITCODE` refers to the last native program or script. Similarly, `faultline run -- bash -c '…'` captures the overall shell process result. Use the interactive Bash or Zsh hook for per-stage information.

### Git-aware diagnosis

Run a Git command through Faultline to include its output and relevant repository state. For example, use `faultline run --local -- git push` when you intend to push. A failed push can be explained using the current branch, detached HEAD state, tracking configuration, and locally recorded ahead/behind counts. Faultline can also identify merge conflicts, changes that block a branch switch, and commit identity problems. Git errors pasted into the terminal workspace or `faultline diagnose` use the current working directory for inspection. Use `faultline shell` on Linux and WSL when you want the automatic prompt to include the failed command’s output.

Git inspection works on Windows, Linux, and WSL when Git is on PATH. It uses read-only commands with optional index writes disabled. It never reruns the failed command, invokes credential helpers, or contacts a Git server. An existing local remote can be checked directly. For network remotes, access status comes from the original error, such as a DNS failure, credential rejection, or access denial. It remains unknown when the error gives no evidence. Ahead/behind counts reflect the locally stored upstream, and worktree checks cover the current repository’s files.

If Git or some repository facts are unavailable, Faultline uses the remaining error evidence. With an API provider selected, the request includes only Git facts relevant to the failure. Faultline masks Git remote URLs in the command and output sent for diagnosis. The preview shows the same Git fields included in the request.

### Review and verify a fix

Use `faultline run --verify -- COMMAND [ARGS...]` in an interactive terminal for a command that can be safely retried without input. For example, try a missing dependency in a disposable virtual environment on Linux or WSL.

~~~bash
demo="$(mktemp -d)"
python3 -m venv "$demo/venv"
faultline run --verify -- "$demo/venv/bin/python" -c "import requests"
~~~

On Windows PowerShell, use the same command with a Windows virtual environment.

~~~powershell
$demo = Join-Path ([IO.Path]::GetTempPath()) ("faultline-fix-" + [guid]::NewGuid())
py -3 -m venv $demo
faultline run --verify -- (Join-Path $demo 'Scripts\python.exe') -c "import requests"
~~~

1. Review the diagnosis, exact fix command, target environment, risks, and whether the fix needs administrator privileges. Type `y` to execute it. Enter or `n` declines and Ctrl+C cancels.
2. Faultline captures the fix command's exit status and redacted output tails. After a successful installation, it asks the original interpreter whether it can locate the missing module.
3. Review the original command and approve the retry separately. Faultline uses the original arguments, executable, working directory, and environment. The retry runs without stdin and can repeat the original command's side effects.
4. Faultline checks the retry exit status and looks for the original error signature. It reports incomplete evidence or a declined retry as inconclusive. A failed retry gets a new local diagnosis. The wrapper returns the original command's exit status.

Executable fixes are limited to built-in mappings for recognized missing Python modules in virtual environments. For example, `requests` maps to the Requests distribution and `yaml` maps to PyYAML. The fix downloads wheels from PyPI, uses isolated pip settings, and can change dependencies inside the virtual environment. `--local` controls inference consent. An approved installer can still use the network. Fixes and retries have time limits. Model suggestions and high-risk actions are presented for manual review. Pasted errors and shell-hook diagnoses lack the original invocation needed for a retry.

### Error Memory

~~~bash
faultline memory
faultline memory search requests
faultline memory clear
~~~

Error Memory keeps a local record of each diagnosis. It normalizes changing details such as stack-trace line numbers, request IDs, and timestamps to match similar error messages. Recall still requires the same project, working directory, and command context. For a direct Python invocation, Faultline checks the resolved interpreter and virtual environment. A prior diagnosis appears beside the new one for review, and any fix still requires approval.

`faultline run --verify` records whether you accepted a fix. Faultline marks the fix **Verified** after the original command succeeds on retry and the captured error disappears. An accepted fix without enough retry evidence is **Inconclusive**. Manual fixes remain **Unrecorded** unless Faultline observed a built-in fix decision.

The memory and summary history share one SQLite database and the `history_limit` retention setting. Memory keeps the executable and flag names, masks argument values, and stores redacted summaries, resolutions, exit-status context, and hashed project and environment identifiers. Raw output and environment variables stay out of the database. Past records stay local, including when you use an API provider for a new diagnosis. Existing summaries remain available in `faultline history`.

`faultline memory clear` asks for confirmation before clearing both memory and history. Use `--yes` for an explicitly confirmed scripted clear. `faultline history --clear` also clears the shared database. If the database is busy or unreadable, new diagnoses can continue. A confirmed clear can reset an unreadable database.

### Review a source patch and restart

~~~bash
faultline watch -- python app.py
faultline undo
~~~

`watch` streams the foreground command's usual output. When the command fails, Faultline tries to locate the project frame in a Python, Node.js, GCC/Clang, Rust, or Go trace. It reads available Python runtime and Python or JavaScript package versions from local metadata without running version commands. The API preview shows up to 15 source lines on each side of the reported line. Faultline masks home directory names, connection strings, and recognized secrets before sending approved context.

A model can propose a small edit in the reported file. Faultline validates the path and line range and shows a colored unified diff. Press **A** to apply and retry, **E** to open the reported line in your configured `EDITOR`, or **S** or Enter to skip. A running dev server is retried only after a patch is applied. In Bash or Zsh hook mode, an approved patch can be applied and you control when to rerun the original shell input.

Faultline preserves existing line endings and checks indentation, limits changes to 25 lines, and protects paths outside the project, symlinks, credentials, environment files, and lockfiles. Before writing, it stores a local snapshot in `.faultline/backups/`. Run `faultline undo` from the same project to restore the latest patch if the file still matches its applied version.

## Choose an inference provider

Faultline's diagnosis includes concrete checks, a targeted repair and a way to verify it. AI providers receive the approved error evidence and available source and dependency context. The built-in rules cover common Python, JavaScript, npm, networking, TLS, disk, file, and Git failures, with commands suited to the detected problem. For an unknown error, Faultline requests the information needed to narrow it down.

On a fresh setup, Faultline selects the keyless hosted endpoint unless it finds a supported API key in your environment. Cloud inference asks for approval by default. When a model is unavailable, rate-limited, or declined, Faultline falls back to built-in rules. Set `faultline config provider local` to use those rules directly.

### Deploy Faultline Hosted

The Worker serves the website and routes `/v1/*` to the API. Use the Cloudflare account that owns the existing `faultline` Worker at `faultline.amitabhdey101.workers.dev`. The Wrangler configuration supplies the `AI` and `CHAT_LIMIT` bindings. Requests use the deploying account's Workers AI quota. [Cloudflare Workers AI bindings](https://developers.cloudflare.com/workers-ai/configuration/bindings/)

Run these commands from the repository root.

~~~bash
npx wrangler@4 login
npx wrangler@4 whoami
npm --prefix website ci
npm --prefix website run build
npx wrangler@4 deploy --dry-run --config worker/wrangler.jsonc
npx wrangler@4 deploy --config worker/wrangler.jsonc
~~~

Check that Cloudflare is running the API and that both bindings are available.

~~~bash
curl -i https://faultline.amitabhdey101.workers.dev/v1/health
~~~

Expect HTTP 200 and `{"service":"faultline-hosted","ok":true,"bindings":{"ai":true,"rate_limit":true}}`. A website response means the active deployment is serving static assets at the API path. HTTP 503 with a false binding means the deployment is missing that binding. This health check makes no inference call.

Then run one real diagnosis and look for **Provider: Faultline Hosted**.

~~~bash
faultline config provider hosted
faultline diagnose --cloud "ModuleNotFoundError: No module named 'requests'"
~~~

If the existing Worker deploys from GitHub, open its **Settings → Build**. Set the root to the repository root, the build command to `npm --prefix website ci && npm --prefix website run build`, and the deploy command to `npx wrangler@4 deploy --config worker/wrangler.jsonc`. Use your production branch for the deployment. [Cloudflare build configuration](https://developers.cloudflare.com/workers/ci-cd/builds/configuration/)

Hosted inference uses Workers AI JSON Mode and returns a complete diagnosis. The CLI uses the configured request timeout, which defaults to 30 seconds. [Cloudflare JSON Mode](https://developers.cloudflare.com/workers-ai/features/json-mode/)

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

On a fresh setup, `--local` can discover an already installed Ollama model on loopback and falls back to local rules when the server is unavailable.

In the terminal workspace, press F3, choose **Ollama**, and select **Detect Ollama model** or enter your model ID. Save the provider, then select **Diagnose** to use the model. If Faultline runs in WSL, Ollama's loopback endpoint must be reachable from WSL.

### Bring your own API key

Open **Providers**, pick a cloud provider and a Chat Completions model available to your account, and paste your API key. Faultline saves the provider and model. On Linux, it stores the key in a `0600` file named `<provider>.key` in the Faultline configuration directory so the shell and CLI can use it. Delete that file to forget the saved key. On Windows, the key entered in the UI lasts for the current session. You can also supply a key through the matching environment variable.

| Provider | Suggested model | Default key variable | API documentation |
| --- | --- | --- | --- |
| `gemini` | `gemini-3.5-flash-lite` | `GEMINI_API_KEY` | [Gemini API](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) |
| `openai` | `gpt-6-luna` | `OPENAI_API_KEY` | [OpenAI API](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| `grok` | `grok-4.3` | `XAI_API_KEY` | [Grok API](https://docs.grok.com/developers/models/grok-4.3) |
| `openrouter` | `openrouter/free` | `OPENROUTER_API_KEY` | [OpenRouter API](https://openrouter.ai/docs/quickstart) |

~~~bash
faultline config model gemini-3.5-flash-lite
faultline config provider gemini
faultline diagnose --cloud 'PermissionError: permission denied'
~~~

Gemini, OpenAI, and Grok stream responses. Faultline shows when answer text starts arriving and displays the diagnosis after validating it. The suggested Grok model disables reasoning and GPT-6 Luna uses low reasoning effort. Your provider handles usage and billing directly.

Existing custom endpoints still work through `openai-compatible`. Set `endpoint` to the full Chat Completions URL, specify `model`, and set `api_key_env` when the endpoint requires authentication.

### Control what goes online

In the terminal workspace, **Diagnose** uses the selected provider and shows a redacted preview before any API request. **Use local rules** runs the built-in diagnosis for that request. At the command line, `--cloud` grants consent for the current invocation and `--local` keeps it offline. For a script or redirected output, Faultline explains when approval is needed. `faultline config auto_cloud true` enables standing consent for command-line diagnosis. Changing the provider, model, custom endpoint, or key reference through the CLI resets that setting.

## Configuration

`faultline config` prints the effective settings and `faultline config KEY VALUE` updates one setting. On Linux, configuration is stored under `$XDG_CONFIG_HOME/faultline/` or `~/.config/faultline/`. On Windows it defaults to `%APPDATA%\Faultline\`.

| Key | Default | Meaning |
| --- | --- | --- |
| `provider` | `"hosted"` on fresh setup | `local`, `offline`, `hosted`, `gemini`, `openai`, `grok`, `openrouter`, or `openai-compatible` |
| `endpoint` | `""` | Full Chat Completions URL for the custom provider |
| `offline_endpoint` | `"http://127.0.0.1:11434/v1/chat/completions"` | Loopback URL for a local model server |
| `model` | `""` | Model identifier for offline, named, and custom LLM providers |
| `api_key_env` | `""` | Bearer token environment variable for the custom provider |
| `auto_detect` | `true` | Prompt after failures detected by the shell hook |
| `auto_cloud` | `false` | Grant standing cloud consent for diagnoses |
| `timeout` | `30.0` | HTTP timeout in seconds per network operation or wait for the next response chunk, greater than zero and up to 120 |
| `history_limit` | `50` | Maximum retained diagnoses, up to 10,000. Set to `0` with `faultline config` to disable and clear memory and history. |

## Privacy and security

Cloud requests are opt-in. Faultline sends the available redacted command text, exit status, bounded output tails, and relevant Git facts for Git failures. It does not send an environment dump, shell history log, or working directory listing. It masks common credential assignments, headers, tokens, keys, and recognizable secret environment values. Redaction is heuristic. Review the preview before approving sensitive requests, or force local diagnosis.

The local database lives in `$XDG_STATE_HOME/faultline/history.sqlite3` or `~/.local/state/faultline/history.sqlite3` on Linux and `%LOCALAPPDATA%\Faultline\history.sqlite3` on Windows. Redacted summaries can still include details derived from error text. Captured streams are buffered in memory.

Faultline executes built-in fixes only after explicit approval in `run --verify`. A model-proposed edit goes through local validation, a diff preview, and separate apply consent. Faultline never elevates permissions or adds telemetry. `init` explicitly installs user-level startup hooks. No background service is required.

## Architecture

| Component | Responsibility |
| --- | --- |
| `faultline/cli.py` | Typer commands, consent, and Rich rendering |
| `faultline/tui.py` | Keyboard and mouse navigation, terminal editor, API setup, and request review |
| `faultline/config.py` | Validated TOML configuration and private file writes |
| `faultline/core.py` | Diagnostic data, redaction, and offline rules |
| `faultline/context/` | Trace parsing, project source windows, version checks, and path redaction |
| `faultline/editor/` | Structured patch contract, diff validation, local snapshots, and undo |
| `faultline/backends/`, `worker/` | Provider discovery and the deployable keyless backend |
| `faultline/runner/` | Foreground restart loop, editor launch, and patch confirmation |
| `faultline/pipeline.py` | Shell stage metadata, command matching, and status classification |
| `faultline/fixes.py` | Built-in fix plans, approval, dependency checks, and retry comparison |
| `faultline/git_context.py` | Read-only Git inspection and failure-specific context |
| `faultline/llm.py` | Provider contract, HTTP client, and response validation |
| `faultline/shell.py`, `shell/` | Shell installation, command execution, and stream capture |
| `faultline/memory.py` | Error signatures, project and command matching, and storage redaction |
| `faultline/storage.py` | SQLite history, Error Memory lookups, fix outcomes, and retention |

## Develop and test

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest -q
python -m build
~~~

Run the suite on Linux with Bash and Zsh on `PATH` to exercise both interactive hooks. The Windows suite checks the launcher and command capture. Tests use temporary configuration, history, and mocked inference.

Build standalone packages on their target operating system with Python 3.11 or newer.

~~~bash
python -m pip install -e '.[standalone]'
python scripts/build_standalone.py
~~~

On Windows, run `npm.cmd pack --pack-destination dist` after the standalone build. On Linux, the build writes the installable release archive to `dist/`. Run `python scripts/build_apt.py --signing-key <fingerprint>` with `dpkg-deb`, `apt-ftparchive`, and GnuPG to produce the signed APT assets in `dist/apt`. Use the existing Faultline archive key to sign updates, and publish the assets to `apt/` on the `apt-repository` branch used by GitHub Pages. Attach the `.deb` to the GitHub release for direct downloads.

The terminal workspace and npm metadata link to the maintainer's Buy Me a Coffee profile.

## Known limitations

- Pipeline statuses come from the last foreground pipeline visible to the hook. Additional commands and traps can replace them. Bash commands omitted from history and interrupted commands can be skipped.
- Capture mode pipes stdout and stderr separately and inherits stdin. Programs may buffer output or change behavior when they see a pipe. For editors, pagers, and interactive programs with terminal-specific output, use `--passthrough`. Output that goes directly to the terminal or is redirected by the child cannot be captured.
- Capture retains up to 8 KiB of each stream and is intended for foreground commands. Use passthrough for commands that leave descendants using inherited output streams.
- The original command output is streamed as-is. Redaction applies to diagnostic output, inference requests, and captured fix and retry output. Local rules recognize a limited set of errors, and cloud responses may be wrong.
- The standalone npm package targets Windows x64. Automatic failure prompts and terminal capture use Bash or Zsh on Linux and WSL. Fish and PowerShell provide manual diagnosis shortcuts.

## Roadmap

- Expand offline patterns using reproducible Linux developer errors.
- Evaluate optional PTY capture for programs that need a terminal on stdout and stderr.

## Contribute

Keep changes focused. For a bug report, include the shell and Faultline versions, a minimal reproducible command, the expected status, and sanitized output. For a patch, add a regression case when behavior changes and run the Linux test suite. Use mock responses for inference changes.

## License

Faultline is released under the [MIT License](LICENSE).
