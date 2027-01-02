"""Every environment variable Scout's engine, hooks, run scripts and run prompts read (#943).

This module is data: nothing reads it at run time, and no variable's behaviour depends on it. It is the list
behind ``docs/reference/environment.md`` (rendered by ``python -m scout.scripts.env_reference``), and
``tests/unit/test_env_registry.py`` checks it against the code both ways: a variable the code reads that isn't
listed here fails, and so does an entry here that nothing reads. ``scout/scripts/env_reference.py`` says what
the scan counts as a read.

To add a variable: add an entry to ``REGISTRY`` (or ``EXTERNAL`` for a standard or another program's
variable), then from ``plugin/engine`` run ``python -m scout.scripts.env_reference`` and commit the page.
"""

from __future__ import annotations

from dataclasses import dataclass

SETTERS: dict[str, str] = {
    "user": "an override you may set by hand (in your shell, or the scheduler's LaunchAgent).",
    "launchd": "the LaunchAgent Scout installs sets it for scheduled runs.",
    "runner": "the run script (`run-*.sh` and the helper scripts it starts) sets it for the run.",
    "engine": "`scoutctl` sets it for a program it starts.",
    "deploy": "the remote MCP server's deployment (`engine/deploy/mcp`) or its operator sets it.",
    "app": "the Scout desktop app sets it for a program it starts.",
    "test": "only tests and the eval harness set it.",
}


@dataclass(frozen=True)
class EnvVar:
    name: str
    description: str
    default: str
    """What happens when it is unset; "—" when its setter always sets it."""
    set_by: tuple[str, ...]
    """Keys of ``SETTERS``."""
    where: tuple[str, ...]
    """The files whose reading of it the description describes: relative to ``plugin/``, or to the repo root for
    the desktop app's (``apps/macos/...``)."""
    guard: str = ""
    """Why a scheduled run can't change what it does by setting it; empty when nothing stops a run."""


def _v(
    name: str,
    description: str,
    *,
    default: str,
    set_by: tuple[str, ...],
    where: tuple[str, ...],
    guard: str = "",
) -> EnvVar:
    return EnvVar(name, description, default, set_by, where, guard)


REGISTRY: tuple[EnvVar, ...] = (
    _v(
        "SCOUTCTL_BIN",
        (
            "Path to the scoutctl CLI that helper scripts call (budget check, privacy labels); heartbeat.sh and the "
            "run scripts export it."
        ),
        default="`scoutctl` found on PATH",
        set_by=("runner", "user"),
        where=("engine/scout/scripts/heartbeat.py", "templates/scripts/vault-freshness.py"),
    ),
    _v(
        "SCOUT_AGENT",
        (
            "The calling agent's id (claude-code, codex, gemini, or a delegate id) for agent KB queries; used when "
            "`--as` is not given."
        ),
        default="unset (the query is refused unless `--as` is given)",
        set_by=("user",),
        where=("engine/scout/kb/agent_query.py",),
    ),
    _v(
        "SCOUT_AGENT_BIN",
        (
            "The agent CLI the run starts. The run scripts pass it to the retry wrapper, which uses it only in its "
            "messages and then unsets it."
        ),
        default="the wrapper's `<claude-bin>` argument",
        set_by=("runner",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_AGENT_HOME",
        (
            "The run's own HOME, an APFS clone from `scoutctl agent-runtime home prepare`, for runtimes that keep "
            "sessions under $HOME. Removed when the run exits."
        ),
        default="unset (no per-run home; a runtime that needs one refuses to start)",
        set_by=("runner",),
        where=("engine/scout/agent_runtimes/run_home.py",),
    ),
    _v(
        "SCOUT_AGENT_RUNTIME",
        (
            "Which agent CLI a scheduled run uses, over the slot's `agent_runtime:` and `agent_runtimes.default`. "
            "The run script exports the resolved id for hooks, cost and ledger rows."
        ),
        default="the slot's `agent_runtime:`, else `agent_runtimes.default`, else `claude-code`",
        set_by=("runner", "user"),
        where=("engine/scout/agent_runtimes/registry.py", "templates/run-scout.sh.tmpl"),
    ),
    _v(
        "SCOUT_AGENT_RUNTIME_FALLBACK",
        (
            "`resolve_failed` when the run script could not resolve a runtime and fell back to claude-code; "
            "run-outcome records it in the ledger row."
        ),
        default="empty (no fallback happened)",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_APPCAST_URL",
        (
            "Where the desktop app looks for updates, to test a release candidate against a pre-release feed "
            "(`open -a Scout --env SCOUT_APPCAST_URL=...`). Only a well-formed `https` URL counts."
        ),
        default="the feed built into the app (`SUFeedURL`)",
        set_by=("user",),
        where=("apps/macos/Scout/Services/Updates/UpdateFeed.swift",),
    ),
    _v(
        "SCOUT_AUTH_ALERT_INTERVAL_S",
        "Minimum seconds between desktop alerts that the Claude login expired, sent by the retry wrapper.",
        default="`86400`",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_BASE_DIR",
        (
            "A vault folder whose scout-config.yaml the time-zone helper reads, after SCOUT_CONFIG and before "
            "SCOUT_DATA_DIR."
        ),
        default="unset (SCOUT_DATA_DIR, then `~/Scout`)",
        set_by=("user",),
        where=("templates/scripts/scout-tz.sh.tmpl",),
    ),
    _v(
        "SCOUT_BRAIN_BYTES",
        (
            "The size in bytes of the brain file the run's session was given, stamped just before it started (#930; "
            "`scoutctl run-start prepare`); recorded in the ledger row as `brain_bytes`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_BRAIN_SHA256",
        (
            "The SHA-256 of that brain file (#930; `scoutctl run-start prepare`); recorded in the ledger row as "
            "`brain_sha256`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_BROKER_DRAIN_WATCHDOG_S",
        "Seconds the retry wrapper waits for the commit broker to finish draining before it gives up.",
        default="`480`",
        set_by=("test",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_BUDGET_SLOT",
        (
            "The run's slot for `scoutctl budget check`, so back-offs count only that slot's runtime's usage limits "
            "and failures. Run scripts set it to the run mode."
        ),
        default="unset (back-offs count every runtime's rows)",
        set_by=("runner",),
        where=("engine/scout/cli.py",),
    ),
    _v(
        "SCOUT_CLAUDE_BIN",
        (
            "The claude binary the run script starts. The sandbox profile protects its install folder even when it "
            "is not on PATH."
        ),
        default="`claude` found on PATH",
        set_by=("runner",),
        where=("engine/scout/kb/hook_paths.py",),
    ),
    _v(
        "SCOUT_CONFIG",
        "Path of the scout-config.yaml the time-zone helper reads, ahead of SCOUT_BASE_DIR and SCOUT_DATA_DIR.",
        default="the `scout-config.yaml` in SCOUT_BASE_DIR, SCOUT_DATA_DIR or `~/Scout`",
        set_by=("user",),
        where=("templates/scripts/scout-tz.sh.tmpl",),
    ),
    _v(
        "SCOUT_DATA_DIR",
        "The vault that engine commands, hooks and helper scripts work on. Run scripts export it as the vault path.",
        default="the vault containing the working directory, else `~/Scout`",
        set_by=("runner", "engine", "user"),
        where=("engine/scout/paths.py",),
    ),
    _v(
        "SCOUT_DELEGATE_SCAN_WORKERS",
        (
            "Number of processes that scan text files when building a delegate mirror, clamped to 1-8; 0 or 1 scans "
            "in one process."
        ),
        default="one per CPU core, at most 8",
        set_by=("user",),
        where=("engine/scout/delegate_mirror.py",),
    ),
    _v(
        "SCOUT_ENGINE_ALERT_INTERVAL_S",
        "Minimum seconds between desktop alerts from run-outcome that the Scout engine could not be reached.",
        default="`86400`",
        set_by=("user", "test"),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_EVAL_PYTHON",
        "Python interpreter that scripts/eval.sh uses to run the eval harness.",
        default="the plugin's or engine's `.venv/bin/python`",
        set_by=("user",),
        where=("scripts/eval.sh",),
    ),
    _v(
        "SCOUT_EVAL_TODAY",
        (
            "Pins Scout's \"today\" to a YYYY-MM-DD date so eval runs name the scenario's daily files. Eval-only: "
            "never set it on a real vault."
        ),
        default="unset (the clock decides)",
        set_by=("test",),
        where=("engine/scout/config.py",),
    ),
    _v(
        "SCOUT_FINISHED_AT",
        (
            "Epoch seconds a ledger row ends at instead of now: the run queue sets it for a queued run that expired, "
            "which ended at its expiry. run-outcome keeps it only between the run's start and now."
        ),
        default="unset (the row ends now)",
        set_by=("engine",),
        where=("engine/scout/run_queue.py", "templates/scripts/run-outcome.sh.tmpl"),
    ),
    _v(
        "SCOUT_FORCE_MODE",
        (
            "The run's mode or slot key, set by the schedule tick or a trigger's run_skill action. run-outcome "
            "records it as the slot and as a `schedule` start."
        ),
        default="`manual` (`dreaming-manual` / `research-manual` for those run scripts)",
        set_by=("engine",),
        where=("templates/run-scout.sh.tmpl", "templates/scripts/run-outcome.sh.tmpl"),
    ),
    _v(
        "SCOUT_GIT_CONFIG_PIN",
        (
            "Whether the run script pinned GIT_CONFIG_GLOBAL to the account's ~/.gitconfig (`pinned`) or why not "
            "(preset, xdg, include, home, unknown); recorded in the ledger row."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_HOOK_TIMEOUTS",
        (
            "The pre-session hooks the run stopped at their time budget, comma-separated (#922; "
            "`scoutctl run-start prepare` and `materialize`); recorded in the ledger row as `hook_timeouts`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_INBOX_ALLOW_LOCAL",
        (
            "`1` allows a delegate inbox to be a local path instead of a remote repository. For tests and "
            "development only."
        ),
        default="unset (local-path inboxes are refused)",
        set_by=("test",),
        where=("engine/scout/delegate_inbox.py",),
    ),
    _v(
        "SCOUT_INBOX_DIR",
        (
            "A delegate agent's clone of its inbox repository, where `scoutctl inbox propose` writes. `scoutctl "
            "delegate init` writes it to the clone's env file."
        ),
        default="unset (`--inbox` is required)",
        set_by=("engine", "user"),
        where=("engine/scout/delegate_inbox.py", "engine/scout/delegate_agent.py"),
    ),
    _v(
        "SCOUT_INSTALL_NO_UV",
        "When non-empty, install-venv.sh skips uv and builds the engine venv with python3 and pip.",
        default="unset (uses uv when available)",
        set_by=("user",),
        where=("scripts/install-venv.sh",),
    ),
    _v(
        "SCOUT_INTEGRITY",
        (
            "Result of the post-run `scoutctl sandbox verify` check (clean, restored, unrestored, error, unchecked);"
            " run-outcome writes it to the ledger row."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_KB_BACKEND",
        "Which KB backend to use (`files` or `relate`), over the `kb.backend` setting in scout-config.yaml.",
        default="the vault's `kb.backend` value, else `files`",
        set_by=("user", "test"),
        where=("engine/scout/kb/backend.py",),
    ),
    _v(
        "SCOUT_KB_BROKER_RUN",
        (
            "The run a `scoutctl kb` call is made for when the run's broker runs it outside the sandbox (`broker` when "
            "the broker has no run id): the kb audit line (`.scout-logs/kb-reads.jsonl`) records it as `run`, and "
            "`--repo`, `--kb-root` and `--schema` are refused."
        ),
        default="unset (a call the run made itself, or not a run's)",
        set_by=("engine",),
        where=("engine/scout/kb/read_log.py",),
    ),
    _v(
        "SCOUT_KB_GRAPH_CONTEXT",
        "Switches precomputing `graph_context` in session-context.json on or off, over `kb.precompute_graph_context`.",
        default="the vault's `kb.precompute_graph_context` value (off)",
        set_by=("user", "test"),
        where=("engine/scout/scripts/session_context_kb.py",),
    ),
    _v(
        "SCOUT_LAB_EXPERIMENT_DIR",
        "Resolved path of the lab experiment's folder, passed to the sandboxed experiment script.",
        default="—",
        set_by=("engine",),
        where=("engine/scout/lab/runner.py",),
    ),
    _v(
        "SCOUT_LAB_METER",
        (
            "Socket path of the lab meter, which `scoutctl lab experiment call` uses to make metered model calls "
            "from inside an experiment."
        ),
        default="unset (model calls are refused outside an experiment)",
        set_by=("engine",),
        where=("engine/scout/lab/meter.py",),
    ),
    _v(
        "SCOUT_LAB_SOURCE_DIR",
        "Folder with the experiment's committed scripts and files, which the experiment script reads from.",
        default="unset when the runner has no committed source",
        set_by=("engine",),
        where=("engine/scout/lab/runner.py",),
    ),
    _v(
        "SCOUT_LAB_WEIGHTS_DIR",
        (
            "Read-only folder of the model weights the experiment requested with `--model`, passed to the experiment"
            " script."
        ),
        default="unset when no weights are fetched",
        set_by=("engine",),
        where=("engine/scout/lab/runner.py",),
    ),
    _v(
        "SCOUT_LEASE_POLL_SECS",
        "Seconds between checks while a run waits for the repository lease or the keepalive watches the run script.",
        default="`5`",
        set_by=("user",),
        where=("engine/scout/repo_lease.py",),
    ),
    _v(
        "SCOUT_LEASE_RENEW_SECS",
        "How often, in seconds, the keepalive renews a scheduled run's repository lease.",
        default="`300`",
        set_by=("user",),
        where=("engine/scout/repo_lease.py",),
    ),
    _v(
        "SCOUT_LEASE_SYNC_WAIT_SECS",
        "Maximum seconds a scheduled run waits for the repository lease while a sync holds it.",
        default="`120`",
        set_by=("user",),
        where=("engine/scout/repo_lease.py",),
    ),
    _v(
        "SCOUT_LINEAR_API_URL",
        (
            "Linear GraphQL endpoint for the Linear activity scan; a `file://` URL reads a recorded response (the "
            "eval harness uses that)."
        ),
        default="Linear's public API URL",
        set_by=("user", "test"),
        where=("engine/scout/linear_activity.py",),
    ),
    _v(
        "SCOUT_LINEAR_WORKSPACE",
        "Linear workspace slug used to build issue deep links in rendered action items.",
        default="`your-workspace`",
        set_by=("user",),
        where=("engine/scout/action_items/render.py",),
    ),
    _v(
        "SCOUT_LINT_OVERRIDE",
        (
            "A one-line reason that lets a commit through blocking kb-lint findings (not privacy findings), and is "
            "logged. git-safe-commit's --lint-override sets it; the commit broker forwards it."
        ),
        default="unset (blocking findings refuse the commit)",
        set_by=("user", "runner", "engine"),
        where=("engine/scout/kb/lint.py", "engine/scout/sandbox/broker.py"),
    ),
    _v(
        "SCOUT_LOCALTIME",
        (
            "Path of the symlink read to find the host's IANA time zone, used instead of /etc/localtime (tests, "
            "unusual hosts)."
        ),
        default="`/etc/localtime`",
        set_by=("test", "user"),
        where=("engine/scout/config.py", "templates/scripts/scout-tz.sh.tmpl"),
    ),
    _v(
        "SCOUT_LOCK_MAX_AGE_SECS",
        (
            "Seconds of awake time a live session-lock holder may make no progress before it counts as wedged and is"
            " reaped; health uses the same ceiling."
        ),
        default="`7200`",
        set_by=("user",),
        where=("templates/scripts/scout-lock.sh.tmpl", "engine/scout/run_progress.py"),
    ),
    _v(
        "SCOUT_LOCK_POLL_SECS",
        "How often, in seconds, a run waiting for a busy session lock tries again.",
        default="`30`",
        set_by=("user",),
        where=("templates/scripts/scout-lock.sh.tmpl",),
    ),
    _v(
        "SCOUT_LOCK_PROGRESS_CPU_SECS",
        (
            "CPU seconds the lock holder's session must burn within the sliding window to count as progress, for the"
            " reaper and the progress watcher."
        ),
        default="`10`",
        set_by=("user",),
        where=("templates/scripts/scout-lock.sh.tmpl", "engine/scout/run_progress.py"),
    ),
    _v(
        "SCOUT_LOCK_WAIT_SECS",
        (
            "How long, in seconds, a run waits for a busy session lock; the scheduler also uses it to judge how long"
            " a spawned runner may still be starting."
        ),
        default="`1800`",
        set_by=("user",),
        where=("templates/scripts/scout-lock.sh.tmpl", "engine/scout/run_state.py"),
    ),
    _v(
        "SCOUT_LOGIN_REFRESH",
        (
            "What the runner's sign-in check got from the pre-run login refresh (ok, rejected, failed, timed_out; "
            "#922), so the retry wrapper uses it for the first attempt instead of refreshing again."
        ),
        default="unset (the wrapper refreshes the login itself)",
        set_by=("runner",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_MCP_INBOX",
        (
            "owner/name of the agent's inbox repository; the Mac MCP setup script clones it so the agent can propose"
            " changes for review."
        ),
        default="unset (no inbox)",
        set_by=("deploy",),
        where=("engine/deploy/mcp/mac-setup.sh",),
    ),
    _v(
        "SCOUT_MCP_ACCOUNTS",
        (
            "Path of the accounts file `scoutctl mcp serve` serves one vault per account from (each token reads only "
            "its account's vault), used when no `--accounts` is given; re-read whenever it changes."
        ),
        default="unset (one vault: `--tokens` and `--repo`)",
        set_by=("deploy",),
        where=("engine/scout/mcp_accounts.py",),
    ),
    _v(
        "SCOUT_MCP_INBOXES",
        (
            "Comma-separated `<agent>=<clone>` pairs naming each agent's inbox clone for `scoutctl mcp serve`, used "
            "when no `--inbox` is given."
        ),
        default="unset (no inbox clones)",
        set_by=("deploy",),
        where=("engine/scout/mcp_server.py",),
    ),
    _v(
        "SCOUT_MCP_PORT",
        "Local port the Mac MCP setup script has the launchd-run `scoutctl mcp serve` listen on.",
        default="`8765`",
        set_by=("deploy",),
        where=("engine/deploy/mcp/mac-setup.sh",),
    ),
    _v(
        "SCOUT_MCP_TOKENS",
        (
            "The `<agent> <sha256>` token-hash lines the MCP server accepts, used when no `--tokens` file is given; "
            "required by the container entrypoint."
        ),
        default="unset (the server needs `--tokens`)",
        set_by=("deploy",),
        where=("engine/scout/mcp_server.py", "engine/deploy/mcp/entrypoint.sh"),
    ),
    _v(
        "SCOUT_MCP_VAULT",
        "Vault the Mac MCP setup script passes as `--repo` to the server it installs.",
        default="the vault `scoutctl kb vault` finds",
        set_by=("deploy",),
        where=("engine/deploy/mcp/mac-setup.sh",),
    ),
    _v(
        "SCOUT_MIRROR_REFRESH",
        "Seconds between pulls of the private vault mirror in the hosted MCP server container.",
        default="`600`",
        set_by=("deploy",),
        where=("engine/deploy/mcp/entrypoint.sh",),
    ),
    _v(
        "SCOUT_MIRROR_REPO",
        "owner/name of the private vault mirror the hosted MCP server container clones and serves; required.",
        default="—",
        set_by=("deploy",),
        where=("engine/deploy/mcp/entrypoint.sh",),
    ),
    _v(
        "SCOUT_MIRROR_TOKEN",
        (
            "GitHub token, read-only for the mirror repository, that the MCP server container uses to clone and pull"
            " it; required."
        ),
        default="—",
        set_by=("deploy",),
        where=("engine/deploy/mcp/entrypoint.sh",),
    ),
    _v(
        "SCOUT_MODE",
        (
            "The scheduled run's mode/slot key, exported by the runner; when set, hooks, privacy, commit and change "
            "guards treat the session as a scheduled run."
        ),
        default="unset (interactive session)",
        set_by=("runner", "engine"),
        where=("engine/scout/kb/reader.py", "engine/scout/hooks/run_context.py"),
        guard=(
            "The run gate refuses a run's command that sets, exports or unsets it, and the commit checks judge a "
            "run by its processes, not by this variable alone."
        ),
    ),
    _v(
        "SCOUT_MODEL",
        (
            "Claude model for a run: a manual override, else the runner exports the resolved slot/config model; cost"
            " and run-outcome records read it."
        ),
        default="the slot's `model:`, else `models.default` in `scout-config.yaml`, else `opus`",
        set_by=("user", "runner"),
        where=("engine/scout/models.py", "templates/run-scout.sh.tmpl"),
    ),
    _v(
        "SCOUT_NOTIFY_BODY",
        "Body of a health push, passed to the user's `notify.command`.",
        default="—",
        set_by=("engine",),
        where=("engine/scout/health_notify.py",),
    ),
    _v(
        "SCOUT_NOTIFY_FINDING",
        "Health finding id of a push, passed to the user's `notify.command`.",
        default="—",
        set_by=("engine",),
        where=("engine/scout/health_notify.py",),
    ),
    _v(
        "SCOUT_NOTIFY_SEVERITY",
        "Severity of a health push, passed to the user's `notify.command`.",
        default="—",
        set_by=("engine",),
        where=("engine/scout/health_notify.py",),
    ),
    _v(
        "SCOUT_NOTIFY_TITLE",
        "Title of a health push, passed to the user's `notify.command`.",
        default="—",
        set_by=("engine",),
        where=("engine/scout/health_notify.py",),
    ),
    _v(
        "SCOUT_NO_CAFFEINATE",
        (
            "`1` stops the retry wrapper holding an idle-sleep assertion (caffeinate / systemd-inhibit) during "
            "attempts and backoffs."
        ),
        default="unset (assertion held)",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_PLUGIN_VERSION",
        (
            "The plugin version the run ran on (#930; `scoutctl run-start prepare`); recorded in the ledger row as "
            "`plugin_version`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_PRERUN_REFRESH",
        (
            "`0` turns off the Claude login refresh the retry wrapper does before a login-based claude-code run, and "
            "the one that keeps the login fresh while the run is going."
        ),
        default="`1` (refresh on)",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl", "engine/scout/run_login_refresh.py"),
    ),
    _v(
        "SCOUT_PRERUN_REFRESH_TIMEOUT_S",
        "Seconds the pre-run login refresh's single Claude call may take.",
        default="`60`",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_PRERUN_REFRESH_WATCHDOG_S",
        "Seconds after which the retry wrapper's watchdog stops the pre-run login refresh process.",
        default="the refresh timeout plus 15",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_PRE_SESSION_HOOKS",
        (
            "`ran`; `skipped_sign_in` when Claude rejected the login, so no pre-session hook but today's "
            "action-items file was started; or `failed` when `scoutctl run-start` failed and the hooks ran "
            "untimed (#922). The last two are recorded in the ledger row as `pre_session_hooks`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_PROGRESS_SAMPLE_SECS",
        "How often, in seconds, the run-progress watcher samples the lock holder's session (capped at 200).",
        default="`60`",
        set_by=("user",),
        where=("engine/scout/run_progress.py",),
    ),
    _v(
        "SCOUT_PYTHON_VERSION",
        "Python version the venv installer asks uv for when building the engine venv (uv path only).",
        default="`3.12`",
        set_by=("user",),
        where=("scripts/install-venv.sh",),
    ),
    _v(
        "SCOUT_QUEUED_SINCE",
        (
            "Epoch seconds a queued run first asked for the session lock; the run queue sets it on the run it starts "
            "again. The lock wait counts from it, and the run's ledger row records it as `queued_since`."
        ),
        default="unset (the run was not queued)",
        set_by=("engine",),
        where=(
            "engine/scout/run_queue.py",
            "templates/scripts/scout-lock.sh.tmpl",
            "templates/scripts/run-outcome.sh.tmpl",
        ),
    ),
    _v(
        "SCOUT_READER",
        (
            "Whose eyes a command's output is for (owner, autonomous, delegate:<id>, agent:...); runs export "
            "`autonomous`, malformed values fail closed."
        ),
        default="`autonomous` if SCOUT_MODE is set, else `owner`",
        set_by=("runner", "engine"),
        where=("engine/scout/kb/reader.py",),
        guard="The run gate refuses a run's command that sets, exports or unsets it.",
    ),
    _v(
        "SCOUT_REDUNDANT_WAIT",
        (
            "Redundant-run policy: `off` never checks, `warn` only logs, `enforce` skips a run that waited while a "
            "same-kind run finished ok."
        ),
        default="`enforce` for dreaming and research, `warn` otherwise",
        set_by=("user",),
        where=("templates/scripts/scout-lock.sh.tmpl", "engine/scout/run_queue.py"),
    ),
    _v(
        "SCOUT_REDUNDANT_WINDOW_MIN",
        "Minutes back a finished ok run of the same kind counts as a witness for the redundant-run check.",
        default="`60`",
        set_by=("user",),
        where=("templates/scripts/scout-lock.sh.tmpl",),
    ),
    _v(
        "SCOUT_REF",
        "Engine branch or tag the Mac MCP setup script installs into its own venv.",
        default="`stable`",
        set_by=("deploy",),
        where=("engine/deploy/mcp/mac-setup.sh",),
    ),
    _v(
        "SCOUT_REPO_SYNC_TEST_VAULT",
        (
            "Resolved path of a test vault that may skip repo sync's privacy widening-guard gate; never applies to "
            "the live vault."
        ),
        default="unset",
        set_by=("test",),
        where=("engine/scout/repo_sync.py",),
    ),
    _v(
        "SCOUT_RESUME_COMMITS",
        (
            "How many commits the run had when the retry wrapper resumed it, by the wrapper's own record."
            " run-outcome.sh passes it to its ledger writer as `resumed` and `resume_commits`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_RETRY_BACKOFF_S",
        "Base backoff in seconds between Claude attempts in the retry wrapper; scales linearly per attempt.",
        default="`60`",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_RETRY_DISABLE",
        "`1` makes the retry wrapper run a single attempt with no retries.",
        default="`0`",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_RETRY_MAX",
        "Total Claude attempts the retry wrapper makes per run.",
        default="`2`",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_RESUME_RUN",
        (
            "The id of a run that died partway, which this run continues from its commits (#1181; "
            "scout/lost_runs.py). The schedule tick sets it; the retry wrapper reads it, and drops it before any "
            "session."
        ),
        default="unset (the run starts from the top)",
        set_by=("engine",),
        where=(
            "engine/scout/lost_runs.py",
            "engine/scout/run_queue.py",
            "templates/scripts/claude-with-retry.sh.tmpl",
        ),
    ),
    _v(
        "SCOUT_RETRY_RESUME",
        (
            "`0` stops the retry wrapper resuming a run that failed after its first commit (#937; scout/run_resume.py):"
            " the verdict of `scoutctl run-failure judge` then decides alone."
        ),
        default="`1`",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_RUNNER_KIND",
        (
            "The runner's kind (scout, respond, dreaming, research), exported by the run script and recorded as "
            "`runner` in the run-outcome ledger."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_RUNTIME_REFUSAL",
        (
            "The code of the last `[scout:agent-runtime]` refusal in the run log. run-outcome.sh passes it to its"
            " ledger writer as `runtime_refusal` (`skipped_runtime` rows only)."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_RUN_AWAKE_S",
        (
            "The session's length in awake seconds, computed by the run script and recorded as `awake_s` in the "
            "run-outcome row."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_RUN_AWAKE_STARTED",
        (
            "Awake-clock reading at session start, exported by the run script; agent-runtime exec measures the run "
            "timeout in awake time from it across retries."
        ),
        default="—",
        set_by=("runner",),
        where=("engine/scout/agent_runtimes/exec.py",),
    ),
    _v(
        "SCOUT_RUN_BROKER",
        (
            "Path of the run's send-only broker socket. When set, `scoutctl notify telegram` and git-safe-commit.sh "
            "hand Telegram sends and commits to the broker instead of doing them."
        ),
        default="unset (no broker: the run commits and reads the Telegram secrets itself)",
        set_by=("runner",),
        where=("engine/scout/sandbox/__init__.py", "templates/scripts/git-safe-commit.sh.tmpl"),
    ),
    _v(
        "SCOUT_RUN_EVENTS",
        (
            "JSON from `scoutctl agent-runtime events` (a non-Claude runtime's event file), passed by run-outcome.sh"
            " to its ledger writer so the row gets `denied_actions`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_RUN_FAILURE_TIMEOUT_S",
        "Seconds the engine may take to say why a run failed (`scoutctl run-failure`) before the scripts stop it.",
        default="`60`",
        set_by=("user",),
        where=("templates/scripts/claude-with-retry.sh.tmpl", "templates/scripts/run-outcome.sh.tmpl"),
    ),
    _v(
        "SCOUT_RUN_ID",
        (
            "The run's id, written on its run-ledger, run-events, connector-call, session-token and error-log rows. "
            "The engine mints it for the runs it starts, and scout-lock.sh keeps or mints it and exports it."
        ),
        default="a fresh id minted by scout-lock.sh",
        set_by=("engine", "runner"),
        where=("engine/scout/run_id.py", "templates/scripts/scout-lock.sh.tmpl"),
    ),
    _v(
        "SCOUT_RUN_ID_FRESH",
        (
            "`1` tells scout-lock.sh that the SCOUT_RUN_ID beside it was minted for this runner and should be kept. "
            "Otherwise the runner mints its own. Cleared once read."
        ),
        default="unset (the runner mints a new id)",
        set_by=("engine",),
        where=("templates/scripts/scout-lock.sh.tmpl", "engine/scout/run_id.py"),
    ),
    _v(
        "SCOUT_RUN_LOG",
        (
            "The run's log file name. The session-tool-log Stop hook uses it to store the claude.ai connectors the "
            "run was offered, and run-outcome.sh copies that count into the ledger."
        ),
        default="unset (not recorded per run)",
        set_by=("runner",),
        where=("engine/scout/hooks/session_tool_log.py", "engine/scout/claude_ai_offer.py"),
    ),
    _v(
        "SCOUT_RUN_NAME",
        (
            "The run's session name, which the runner passes to run-outcome.sh. For a non-Claude runtime, it looks "
            "up that run's event file to count denied calls. rate-limit-detect.sh gets it too, to tell the session's "
            "last message from Claude Code's own errors."
        ),
        default="unset (no denied-call count)",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl", "templates/scripts/rate-limit-detect.sh.tmpl"),
    ),
    _v(
        "SCOUT_RUN_SANDBOX",
        (
            "`0`/`off`/`false`/`no` turns off the macOS write sandbox for runs started from this environment, and "
            "`1`/`on`/`true`/`yes` forces it on. This beats the owner's `scoutctl sandbox` switch file."
        ),
        default="unset (the owner's switch file decides; on by default)",
        set_by=("test",),
        where=(
            "engine/scout/sandbox/launch.py",
            "templates/run-dreaming.sh.tmpl",
            "templates/run-research.sh.tmpl",
            "templates/run-respond.sh.tmpl",
            "templates/run-scout.sh.tmpl",
        ),
        guard=(
            "Read when a run starts, before its sandbox is in place: a run that sets it changes nothing for itself, "
            "and a later run starts from the scheduler's environment, not this one's."
        ),
    ),
    _v(
        "SCOUT_RUN_STARTED",
        (
            "The run's start time (epoch seconds), set by the runner. claude-with-retry.sh records each attempt's "
            "cost and budgets retries from it. `agent-runtime exec` falls back to it to measure the time used. "
            "rate-limit-detect.sh finds the run's transcript by it."
        ),
        default="the wrapper's own start time",
        set_by=("runner",),
        where=(
            "templates/scripts/claude-with-retry.sh.tmpl",
            "templates/scripts/rate-limit-detect.sh.tmpl",
            "engine/scout/agent_runtimes/exec.py",
        ),
    ),
    _v(
        "SCOUT_RUN_TYPE",
        (
            "The run's mode (for example briefing, respond), set by the runner. It chooses the run's limits, budget "
            "kind and connector check in `agent-runtime exec`/`check`, and the mode recorded for each failed "
            "attempt."
        ),
        default="unset (the request's mode; `unknown` in the wrapper)",
        set_by=("runner",),
        where=("engine/scout/cli.py", "engine/scout/agent_runtimes/check.py"),
    ),
    _v(
        "SCOUT_SANDBOX_PROFILE",
        (
            "The sandbox-exec profile text (on Linux, with `scoutctl sandbox linux-view on`, the view plan) that the "
            "runner passes to claude-with-retry.sh. Every attempt runs inside it. It is removed from the environment "
            "before the agent starts."
        ),
        default="empty (no sandbox)",
        set_by=("runner",),
        where=("templates/scripts/claude-with-retry.sh.tmpl",),
    ),
    _v(
        "SCOUT_SANDBOX_SOURCE",
        (
            "Who turned the write sandbox off: `env` (SCOUT_RUN_SANDBOX) or `switch` (`scoutctl sandbox off`). "
            "run-outcome.sh records it as `sandbox_source`."
        ),
        default="empty (sandbox not off)",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_SANDBOX_STATUS",
        (
            "The run's write-sandbox status: enforced, unavailable, off, conflict or failed. The wrapper, the "
            "integrity check, commit tracking, the doctor and non-Anthropic runtime exec trust or refuse based on "
            "`enforced`."
        ),
        default="unset (treated as not enforced)",
        set_by=("runner",),
        where=("templates/scripts/claude-with-retry.sh.tmpl", "engine/scout/sandbox/integrity.py"),
    ),
    _v(
        "SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE",
        (
            "`1` skips the schedule tick's TCP probe of the Anthropic API and assumes the network is up; for the "
            "bats parity test."
        ),
        default="unset (probe runs)",
        set_by=("test",),
        where=("engine/scout/scripts/schedule_tick.py",),
    ),
    _v(
        "SCOUT_SCOUTCTL",
        (
            "Path to the scoutctl that /scout-plan uses, for testing a plugin checkout started with `claude "
            "--plugin-dir`."
        ),
        default="unset (the plugin's .venv scoutctl, else `scoutctl` on PATH)",
        set_by=("user",),
        where=("commands/scout-plan.md",),
    ),
    _v(
        "SCOUT_SECRETS_DIR",
        (
            "Moves the folder Linear activity and Telegram notifications read their keys from; Slack and the "
            "knowledge-repo sync still use `~/.scout-secrets`. The hooks protect it like `~/.scout-secrets`."
        ),
        default="`~/.scout-secrets`",
        set_by=("user", "test"),
        where=(
            "engine/scout/kb/hook_paths.py",
            "engine/scout/linear_activity.py",
            "engine/scout/scripts/notify_telegram.py",
        ),
    ),
    _v(
        "SCOUT_SESSION_START_ACTION",
        (
            "`stop` lets `agent-runtime exec` stop an attempt that starts no session within the wait (exit 75, then "
            "retried). Otherwise exec only logs that it would have stopped it."
        ),
        default="unset (record only)",
        set_by=("user",),
        where=("engine/scout/agent_runtimes/exec.py",),
    ),
    _v(
        "SCOUT_SESSION_START_LATE",
        (
            "`1` when the run log shows the session-start watch would have stopped an attempt. run-outcome.sh passes"
            " it to its ledger writer as `session_start_late`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_SESSION_START_S",
        (
            "Awake seconds until the last attempt's first transcript, parsed from the run log. run-outcome.sh passes"
            " it to its ledger writer as `session_start_s`."
        ),
        default="—",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_SESSION_START_TIMEOUT_S",
        (
            "Awake seconds that `agent-runtime exec` watches each attempt for a session to start. `0`/`off` turns "
            "the watch off."
        ),
        default="`300` (or the config's longer `session_start_seconds`)",
        set_by=("user",),
        where=("engine/scout/agent_runtimes/exec.py",),
    ),
    _v(
        "SCOUT_KNOWN_MARKETPLACES",
        "The `known_marketplaces.json` file `install.sh` checks for a marketplace pointing at another repo.",
        default="`known_marketplaces.json` under `$CLAUDE_CONFIG_DIR/plugins` (`~/.claude/plugins`)",
        set_by=("test",),
        where=("install.sh",),
    ),
    _v(
        "SCOUT_NO_RELEASE_CHECK",
        "Any non-empty value skips the installer's check of the latest release (`DO_NOT_TRACK=1` does too).",
        default="unset (the installer checks)",
        set_by=("user",),
        where=("install.sh",),
    ),
    _v(
        "SCOUT_RELEASE_MANIFEST_URL",
        "The URL `install.sh` downloads `scout-release.json` from, so a test never reaches GitHub.",
        default="the latest GitHub release's `scout-release.json`",
        set_by=("test",),
        where=("install.sh",),
    ),
    _v(
        "SCOUT_SKIP_TRY",
        (
            "Any non-empty value stops `install.sh` running `scoutctl try` before `scoutctl setup`. Read by the "
            "installer, not by the engine."
        ),
        default="unset (the installer runs `try` on a first interactive install)",
        set_by=("user",),
        where=("install.sh",),
    ),
    _v(
        "SCOUT_TTY_DEVICE",
        (
            "The terminal device `install.sh` tries to open before it runs `scoutctl try`, and then gives it as "
            "stdin to ask on; a test points it at a pseudo-terminal, or at a missing path to see the skip."
        ),
        default="`/dev/tty`",
        set_by=("test",),
        where=("install.sh",),
    ),
    _v(
        "SCOUT_SKIP_REASON",
        (
            "Why the budget check skipped the run (usage_limit, rate_limit, recent_failure, cost_cap, token_cap, "
            "paused). run-outcome.sh records it in the skip's ledger row."
        ),
        default="unset (not recorded)",
        set_by=("runner",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_START_TIMEOUT_RETRIED",
        "`1` tells `agent-runtime exec` that the retry wrapper retries exit 75, so a session-start stop is allowed.",
        default="unset (exec never stops an attempt)",
        set_by=("runner",),
        where=("engine/scout/agent_runtimes/exec.py", "templates/scripts/claude-with-retry.sh.tmpl"),
    ),
    _v(
        "SCOUT_STATE_DIR",
        (
            "An absolute folder where kb-read-gate kept its gate-scripts record and the runners cache their gate "
            "probe, so a test, eval or replay stays out of the owner's real state store."
        ),
        default="`~/.local/state/scout/`",
        set_by=("test",),
        where=("engine/scout/kb/hook_paths.py",),
    ),
    _v(
        "SCOUT_TEST_ACCOUNT_HOME",
        (
            "The test suite's stand-in for the account's home directory. It is honoured only in processes proven to "
            "be the owner's, so tests never touch the real owner stores."
        ),
        default="unset (the home from the account database)",
        set_by=("test",),
        where=("engine/scout/kb/hook_paths.py",),
    ),
    _v(
        "SCOUT_TRIGGER",
        (
            "What started the run (`heartbeat`, `manual` for Run now, `schedule`, `event`). run-outcome.sh records "
            "it as the ledger row's `trigger`."
        ),
        default="unset (inferred: event, schedule, else manual)",
        set_by=("engine",),
        where=("templates/scripts/run-outcome.sh.tmpl",),
    ),
    _v(
        "SCOUT_TRIGGER_EVENT_PATH",
        (
            "Path of the JSON event payload for a connector-event trigger, so the started skill (for example "
            "respond) can read the message ids that fired it."
        ),
        default="unset (run started by hand)",
        set_by=("engine",),
        where=("engine/scout/triggers/actions/run_skill.py", "phases/respond/respond.md"),
    ),
    _v(
        "SCOUT_TRIGGER_ID",
        (
            "The id of the connector-event trigger that started the run. run-outcome.sh records such a run's trigger"
            " as `event`."
        ),
        default="unset",
        set_by=("engine",),
        where=("templates/scripts/run-outcome.sh.tmpl", "engine/scout/triggers/actions/run_skill.py"),
    ),
    _v(
        "SCOUT_USER_EMAIL",
        "Overrides `user.email` from scout-config.yaml when the engine loads its config.",
        default="the vault's `scout-config.yaml` value",
        set_by=("user",),
        where=("engine/scout/config.py",),
    ),
    _v(
        "SCOUT_USER_TIMEZONE",
        (
            "Timezone used for dates, ahead of the config and the host zone. The runners resolve it once and export "
            "it, so every process in a run uses the same zone."
        ),
        default="scout-config.yaml timezone, else the host's zone",
        set_by=("runner", "user"),
        where=("engine/scout/config.py", "templates/scripts/scout-tz.sh.tmpl"),
    ),
    _v(
        "SCOUT_UV",
        "Path to the uv binary that install-venv.sh uses to build the engine venv.",
        default="`uv` on PATH, else `~/.local/bin/uv`",
        set_by=("user",),
        where=("scripts/install-venv.sh",),
    ),
    _v(
        "SCOUT_VENV_BOOTSTRAPPED",
        (
            "Re-exec guard that recurring-task-status.py sets when it re-runs itself under the engine's Python (for "
            "PyYAML), so it never hops a second time."
        ),
        default="unset (first hop allowed)",
        set_by=("runner",),
        where=("templates/scripts/recurring-task-status.py",),
    ),
    _v(
        "SCOUT_VENV_DIR",
        (
            "Where install-venv.sh builds the engine venv. The desktop app passes a versioned folder outside the "
            "plugin cache; the headless self-update clears it to build the default."
        ),
        default="`<plugin-root>/.venv`",
        set_by=("user", "app"),
        where=("scripts/install-venv.sh",),
    ),
    _v(
        "SCOUT_VENV_EXTRAS",
        (
            "Comma-separated optional dependency extras that install-venv.sh installs into the engine venv (for "
            "example `full`, `dev`)."
        ),
        default="none (runtime dependencies only)",
        set_by=("user", "app"),
        where=("scripts/install-venv.sh",),
    ),
    _v(
        "SESSION_TOKENS_TRACKER",
        "Overrides the path of session-tokens.jsonl, where the session-tokens hook writes; for tests and parity bats.",
        default="`<vault>/.scout-logs/session-tokens.jsonl`",
        set_by=("test",),
        where=("engine/scout/hooks/session_tokens.py",),
    ),
)


EXTERNAL: dict[str, str] = {
    "ANTHROPIC_API_KEY": "Passed through to the `claude` call that meters a lab experiment (`lab/meter.py`).",
    "ANTHROPIC_AUTH_TOKEN": (
        "A Claude Code bearer token. A `claude-code-local` session must not carry it: the local runtime removes it "
        "and refuses to start one that has it (`agent_runtimes/local_endpoint.py`)."
    ),
    "ANTHROPIC_BASE_URL": (
        "Where Claude Code sends its model requests. The `claude-code-local` runtime sets it to the vault's "
        "loopback model server and refuses any other address (`agent_runtimes/local_endpoint.py`)."
    ),
    "AWS_CONFIG_FILE": "The AWS CLI's config file: the run gates protect the file it names.",
    "AWS_SHARED_CREDENTIALS_FILE": "The AWS CLI's credentials file: the run gates protect the file it names.",
    "CLAUDE_CODE_OAUTH_TOKEN": (
        "Claude Code's sign-in token. `scoutctl auth` notes when it is set in the shell, since a runner that "
        "inherits it uses it instead of the stored login; the lab meter passes it through."
    ),
    "CLAUDE_CODE_PLUGIN_CACHE_DIR": "Where Claude Code keeps its plugins (else `~/.claude/plugins`): protected.",
    "CLAUDE_CODE_PLUGIN_DIRS": "Folders Claude Code loads plugins from: a run can't write to them.",
    "CLAUDE_CODE_PLUGIN_SEED_DIR": "Folders Claude Code takes ready-made plugins from: a run can't write to them.",
    "CLAUDE_CONFIG_DIR": "Where Claude Code keeps its config, transcripts and shell snapshots; else `~/.claude`.",
    "CLAUDE_PLUGIN_ROOT": (
        "The plugin folder Claude Code runs Scout's hooks from: the run gates protect it as engine code, and a "
        "script in it counts as the plugin's own."
    ),
    "CLOUDSDK_CONFIG": "The Google Cloud CLI's config folder: the run gates protect it.",
    "DBUS_SESSION_BUS_ADDRESS": (
        "The desktop session's message bus. Linux desktop notifications set it for `notify-send` when it is "
        "missing (a cron job has none)."
    ),
    "DOCKER_CONFIG": "Docker's config folder: the run gates protect its `config.json`.",
    "DO_NOT_TRACK": (
        "Set to `1`, it stops the optional usage count (`scoutctl telemetry`) and the installer's release check. "
        "Scout also sets it (if unset) before the KB's graph backend loads, so that sends no telemetry."
    ),
    "GH_CONFIG_DIR": "Where the GitHub CLI keeps its config and logins: the run gates protect it.",
    "GIT_CONFIG_COUNT": (
        "How many `GIT_CONFIG_KEY_<n>`/`GIT_CONFIG_VALUE_<n>` pairs git reads as config. The research pull reads the "
        "count a host's git environment already sets, so it can add the fetch's stall limit after them."
    ),
    "GIT_CONFIG_GLOBAL": (
        "git's global config file: the run gates protect the file it names, and refuse a run's command that sets it."
    ),
    "GIT_CONFIG_SYSTEM": (
        "git's system config file: the run gates protect the file it names, and refuse a run's command that sets it."
    ),
    "GIT_DIR": "A repository named to git. With it set, as in a git hook, `kb lint` runs where it is.",
    "GIT_INDEX_FILE": "The index of a commit in progress. With it set, as in a git hook, `kb lint` runs where it is.",
    "GNUPGHOME": "GnuPG's folder of keys: the run gates protect it.",
    "HF_HOME": "Hugging Face's folder: the lab reads the owner's login token from it, and the run gates protect it.",
    "HF_TOKEN_PATH": "Hugging Face's token file: the run gates protect the file it names.",
    "HOME": (
        "Passed to the git calls the KB, the lab and the sandbox broker make; the run gates expand `~` with it, and "
        "refuse a run's command that sets it."
    ),
    "KUBECONFIG": "kubectl's config files (a list): the run gates protect each one.",
    "LANG": "Passed through to the git and `claude` calls the lab and the sandbox broker make.",
    "LOGNAME": "Read by the run gate when a command names it.",
    "NO_COLOR": "The no-color convention: `scoutctl replay` plays without colors when it is set.",
    "PATH": "Where hooks look for programs; passed through to the calls the lab and the sandbox broker make.",
    "PYTHONPATH": "The lab supervisor puts the engine's folder in front of it for the process it starts.",
    "RELATE_TELEMETRY": "Set to `0` (if unset) before the KB's graph backend loads, so it sends no telemetry.",
    "RSYNC_PARTIAL_DIR": (
        "rsync's folder for partial transfers: the run gate reads it from a command's environment, since rsync "
        "writes there."
    ),
    "SHELL": "Read by the run gate when a command names it.",
    "TMPDIR": "Read by the run gate when a command names it.",
    "TZ": "The schedule tick's fallback time zone when the vault names none.",
    "USER": "Read by the run gate when a command names it.",
    "XDG_CACHE_HOME": (
        "Hugging Face keeps its login in `$XDG_CACHE_HOME/huggingface` when set: the run gates protect it."
    ),
    "XDG_CONFIG_HOME": (
        "Where git and gh keep their global config: the run gates protect it, and refuse a run's command that sets it."
    ),
    "XDG_DATA_HOME": "gh keeps its extensions in `$XDG_DATA_HOME/gh` when set: the run gates protect it.",
}
"""Standard variables, or another program's, that Scout reads: name -> what Scout does with it."""


@dataclass(frozen=True)
class DynamicRead:
    names: tuple[str, ...]
    """Every variable the read can be."""
    why: str


DYNAMIC_READS: dict[tuple[str, str], DynamicRead] = {
    ("engine/scout/kb/live_run.py", "name"): DynamicRead(
        ("USER", "LOGNAME", "TMPDIR", "SHELL"),
        "The run gate fills in a variable a command names from its own environment, only for the standard "
        "names in `_ENVIRONMENT_NAMES`.",
    ),
}
"""Python environ reads whose variable name the scan can't work out: (file, expression) -> what it can be."""

DYNAMIC_PREFIXES: dict[tuple[str, str], str] = {}
"""``SCOUT_*`` names built at run time from a prefix: (file, prefix) -> which names, and why."""

NOT_ENV: dict[str, str] = {
    "SCOUT_DIR": (
        "The vault path rendered into each run script: a shell variable the scripts it sources read too, never "
        "exported (the run's environment carries `SCOUT_DATA_DIR`)."
    ),
    "SCOUT_LEASE_SKIP": (
        "A shell variable `scout_lease_acquire` (in the sourced `scout-lock.sh`) sets for the run script that "
        "sourced it; never exported."
    ),
    "SCOUT_RUN_OUTCOME": (
        "A shell variable the sourced `scout-lock.sh` sets for the run script: the outcome of a run it skipped, "
        "for the run's ledger row; empty at the start and never exported."
    ),
}
"""``SCOUT_*`` names in the code that are not environment variables: name -> what they are."""
