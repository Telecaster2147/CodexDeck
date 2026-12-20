# Getting Started

[Home](../README.en.md) · [Docs Portal](README.md) · [简体中文](getting-started.md) / **English**

## Requirements

Install CodexDeck on the same Linux host and under the same Linux user that runs Codex. On WSL, run it inside the same distribution; over SSH, install it on the remote host.

| Edition | OS & Python | External tools | Included |
| --- | --- | --- | --- |
| Monitor (`monitor`) | Linux, Python 3.10+ | `ps` required; `ss` recommended for socket visibility | `codexdeck` (F1 read-only monitoring, `doctor`, `export`) |
| Full (`full`) | Linux, Python 3.11+ | `ps` and official `codex` CLI required; `ss` recommended | All Monitor features plus F2–F4, `codexdeck auto`, `codexdeck sessions`, `codexdeck clean`, and the standalone commands |

You also need read access to `/proc` and the relevant Codex directories for the current user. Missing `ss` limits network socket details without stopping session monitoring.

## 3-Minute Quickstart

If you already have the official `codex` CLI installed and signed in on your primary Home (`~/.codex`), four steps get you from install to automatic quota rotation:

1. **Install Full edition**: Run the installer with the `full` profile (enable the optional `codex` shell wrapper if you want `codex` itself to auto-rotate, or keep `--wrap-codex no` and invoke `codexdeck auto` explicitly).
2. **Launch the dashboard**: Open a new terminal and run `codexdeck` to view live workspace sessions and command output on `F1`.
3. **Create and activate a group.** Press `n` in F2 to add a Home such as `work`. Run `codexdeck auto --auto-home work login` in another terminal. Back in F2, press `g`, create a group with both Homes and save it. Select its tab and choose **Activate**. Check that the default Home belongs to it. Press `t` only if rotation is off.
4. **Launch a work session.** In your project directory, run `codexdeck auto` to start or `codexdeck auto resume` to resume. When the active Home hits its 5-hour quota limit, Auto hands off the conversation to the next ready Home in your group.

```bash
curl -fsSL https://raw.githubusercontent.com/Telecaster2147/CodexDeck/main/install.sh -o install.sh
sh install.sh --yes --profile full --wrap-codex no
codexdeck
codexdeck auto --auto-home work login
codexdeck auto
```

## Release Installer (Recommended)

`install.sh` provisions an isolated, user-owned virtual environment, verifies SHA-256 checksums for every wheel, and creates command symlinks in `~/.local/bin`. It never modifies system Python or replaces the native `codex` binary.

### Interactive install

```bash
curl -fsSL https://raw.githubusercontent.com/Telecaster2147/CodexDeck/main/install.sh -o install.sh
sh install.sh
```

The wizard supports English and Simplified Chinese. Select with the arrow keys or a number, press Enter to confirm, Esc to go back, or Q to cancel. Narrow terminals use a single-line numbered menu. Set `NO_COLOR`, set `TERM=dumb`, or pass `--no-color` for plain output.

1. Choose a language and review the environment check.
2. Compare Monitor and Full. On a first interactive install with Python 3.11+ available, the wizard preselects Full. Interactive Bash wrapping is a separate choice and defaults to keeping the native command.
3. Review the planned changes and explicitly choose to proceed. Pressing Enter on the final confirmation page cancels.
4. The wizard displays the current step and elapsed time. The completion page shows the commands you can run next and offers to open the dashboard.

### Non-interactive, pinned, or local wheel install

Pass `--yes` to skip the wizard and confirmation. Providing only `--profile` or `--wrap-codex` skips the corresponding choice. Interactive runs still ask for final confirmation. The scripts also run non-interactively in CI or when either input or output is redirected. A fresh non-interactive install defaults to `monitor`. Upgrades preserve the previous edition and wrapper selection unless you override them with `--profile` and `--wrap-codex`.

```bash
sh install.sh --yes --profile full --wrap-codex no
```

To install from downloaded local wheels or offline archives:

```bash
sh install.sh --yes --profile full --wrap-codex no \
  --wheel dist/codexdeck-1.3.0rc1-py3-none-any.whl \
  --management-wheel dist/codexdeck_management-1.3.0rc1-py3-none-any.whl
```

Common flags and environment overrides

| Flag / Env var | Purpose |
| --- | --- |
| `--version VERSION` / `CODEXDECK_VERSION` | Pin a specific GitHub Release tag/version (defaults to `latest`) |
| `--checksum` / `--management-checksum` | Specify `.sha256` files explicitly (defaults to adjacent `.whl.sha256`) |
| `--no-index --wheelhouse PATH` | Resolve all dependencies offline from a local wheelhouse directory |
| `--install-root PATH` / `CODEXDECK_INSTALL_ROOT` | Custom isolated runtime root (default `~/.local/share/codexdeck`) |
| `--bin-dir PATH` / `CODEXDECK_BIN_DIR` | Custom directory for command links (default `~/.local/bin`) |
| `--lang en` / `--lang zh` | Set the wizard language and skip the language menu |
| `--yes` | Run without prompts, including in a terminal |
| `--no-color` | Disable colored output |
| `--verbose` | Also show pip output in the terminal |

The installer saves detailed pip output to a private `install-*.log` file in the install root and prints the log path on completion or failure.

## Source Install (`uv`)

From a source checkout containing both the base package and `management/`, you can install into a virtual environment with [uv](https://docs.astral.sh/uv/) (omit `-e ./management` for monitoring only):

```bash
uv venv --python 3.11 .venv-deck
uv pip install --python .venv-deck/bin/python -e . -e ./management
source .venv-deck/bin/activate
codexdeck --version
codexdeck
```

Activate the same virtual environment in any other terminal where you run these commands, or invoke the binaries by full path. A virtual environment isolates Python packages only; the running dashboard and CLI still access the current user's real Homes, XDG directories, and session files.

## Optional Bash Wrapper (`--wrap-codex`)

Selecting `--wrap-codex yes` with the Full edition adds a managed `codex` function inside `# >>> CodexDeck managed wrapper >>>` markers in `~/.bashrc`:

- **Interactive Bash only**: non-interactive scripts, subshells without interactive Bash, and `codex-r` always invoke the native `codex` binary directly.
- **Never overwrites existing user setup**: if `~/.bashrc` or the environment already defines a `codex` alias or function, the installer aborts and asks you to review it manually.
- **Delegates to `codex-auto`**: forwards `codex` to `codex-auto`, maps `codex resume --shared` to `codex-auto resume --all`, and enables automatic rotation handoff when rotation is turned on.

If you choose `--wrap-codex no`, F1–F4 and all CLI tools remain available; run `codex-auto` explicitly whenever you want managed launch/rotation. Open a new interactive Bash session for wrapper changes to take effect.

## Upgrading

1. **Finish active work first.** Upgrades retain old runtime directories when the installer detects processes using them. Restart the dashboard and work sessions to use the new version. Offline Full installations need dependency wheels for the target Python, including `tomlkit`.
2. **Keep package versions matched**: the Full edition requires `codexdeck` and `codexdeck-management` to have the exact same version in the same Python environment.
3. **Run the installer**: if you installed via `install.sh` into `~/.local/share/codexdeck`, running the updated `install.sh` builds and verifies the new environment before atomically switching the `current` symlink. For source installs, create a fresh virtual environment.
4. **Layout and keybinding conventions**:
   - Display preferences are stored in `~/.config/codexdeck/preferences.json`, and management data uses XDG config/state/cache directories while keeping `CODEX_AUTO_DIR` and existing `~/bin/.codex-auto` layouts compatible (see [CLI Reference](cli-reference.en.md)).
   - In the 4-page Full dashboard, jumping to the next pending issue uses `!` (`]` remains accepted in standalone monitor mode, while `[` and `]` switch pages in the Full dashboard).

## Uninstalling and Downgrading

Run the matching `uninstall.sh` with the same `--install-root` and `--bin-dir` (or environment variables) used during installation. In a terminal, the uninstall wizard lists the planned changes and asks for confirmation. It defaults to full removal. Use the flags below to select an action and pass `--yes` to run without prompts. A downgrade to Monitor saves pip output to a private `uninstall-*.log` file in the install root. Pass `--verbose` to show that output in the terminal as well.

```bash
sh uninstall.sh --disable-wrapper
sh uninstall.sh --remove-management
sh uninstall.sh
```

| Command | Effect | What is kept |
| --- | --- | --- |
| `sh uninstall.sh --disable-wrapper` | Removes the managed `codex` function from `~/.bashrc` and disables the wrapper flag | Keeps Full dashboard pages and all CLI commands |
| `sh uninstall.sh --remove-management` | Downgrades to the Monitor profile using the cached monitor wheel and removes management links/wrapper | Keeps `codexdeck`, native `codex`, Homes, settings, and sessions |
| `sh uninstall.sh` | Removes the isolated runtime, managed symlinks, and Bash wrapper | Keeps native `codex`, `~/.codex`, `~/.multicodex`, credentials, and session history |
| `sh uninstall.sh --purge-config` | Full uninstall plus removing `~/.config/codexdeck/preferences.json` | Keeps Auto settings, rotation groups, quota cache, and shared Home manifests |

For a `uv` source virtual environment, run `deactivate` and delete `.venv-deck`.

## Post-Install Verification

Open a new terminal and verify command resolution and data-source visibility:

```bash
type -a codexdeck
type -a codex codex-auto codex-s
codexdeck --version
codexdeck doctor
```

- If you installed the Full edition but only F1 appears, inspect the first entry printed by `type -a codexdeck` to verify you are not shadowing it with an older virtual environment or `~/bin` wrapper, and confirm both packages match in version.
- Next, see the [User Guide](guide.en.md) for daily F1 monitoring, or [Homes & Rotation](homes-and-rotation.en.md) to set up multiple Homes.
