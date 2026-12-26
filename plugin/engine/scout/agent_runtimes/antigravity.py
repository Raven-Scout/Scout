"""The ``antigravity`` adapter: Google's Antigravity CLI (``agy``), Tier L at best (Phase 2).

Spec ``docs/superpowers/specs/2026-11-13-runtime-agnostic-design.md`` §8, with the Phase 0
findings (``2026-11-16-runtime-agnostic-phase0-findings.md`` §1). PR 2A gave it where agy
lives, its version and what it adds to the run sandbox; PR 2B gives it a launch line, its
models, how it fails and how ``live_run`` tells its process, and registers it. Registering it
lets no run choose it yet: ``check`` refuses it (``tier_too_low``) until the free probe (2E)
proves its hooks, and a real run also waits for the owner's OK of the 7.2 isolation design
(plan decision 11).

What a run looks like (findings §1.1, §1.9, §7.1):

- ``agy -p PROMPT --output-format stream-json --model MODEL --print-timeout <N>s --settings JSON``,
  in the vault. Never ``--sandbox`` (it can't nest in Scout's, findings §1.5) and never
  ``--dangerously-skip-permissions``: Scout's hook answers ``auto_approve`` or ``deny`` (2C).
- ``--print-timeout`` takes a Go duration; a bare number is refused (findings §7.1).
- The environment is ``exec.launch_env``'s non-Anthropic allowlist, so no ``GEMINI_*``,
  ``GOOGLE_*`` or ``ANTIGRAVITY_*`` from the runner reaches agy, never a key or endpoint the
  runner happens to hold (plan decision 4). ``HOME`` is the run's own (below).

agy keeps its sessions, transcripts and log in ``$HOME/.gemini/antigravity-cli`` and reads its
hooks from ``$HOME/.gemini/config`` (findings §1.2, §1.6), and no variable moves them (findings
§7.4.3). So a run gets a ``HOME`` of its own (:mod:`scout.agent_runtimes.run_home`): a clone of a
template with no conversation in it, so nothing the run does reaches the owner's conversations.
``~/.gemini`` is protected whole by ``hook_paths.AGENT_DIRS``, so the only thing agy adds to the
sandbox is the run home's data folder as a carve-out. The profile accepts that carve-out only
under a run home, for the ``antigravity`` id (``profile.AGENT_DATA_DIRS``), and denies every hook
and config name under it again (#806); the account's own data folder is read-denied, and the run
has no loopback TCP (findings §7.4.5).

Signing a run home in is still open (findings §7.4.5). :meth:`Antigravity.auth_status` asks ``agy models`` in a
clone of the template and never falls back to the owner's ``~/.gemini``. The doctor and ``agent-runtime install
--check`` record its answer (:mod:`scout.agent_runtimes.auth_cache`), and the runners' check refuses a run the record
says is signed out (``signed_out``). A run that meets a sign-in prompt anyway is ended by its run timeout, which is on
by default for agy.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout.agent_runtimes import oneshot, run_home
from scout.agent_runtimes.base import (
    Capability,
    Failure,
    FailureKind,
    Launch,
    ProcessMarkers,
    RunEvent,
    RunRequest,
    RuntimeAuth,
    SandboxPaths,
)
from scout.errors import ConfigError

# Relative to $HOME. DATA_DIR_REL must stay exactly profile.AGENT_DATA_DIRS["antigravity"]; a test pins it.
DATA_DIR_REL = ".gemini/antigravity-cli"
CONFIG_DIR_REL = ".gemini/config"
# Where agy's installer puts it, and where its self-updater replaces it (findings §0.6).
DEFAULT_BINARY_REL = ".local/bin/agy"
VERSION_TIMEOUT_S = 15.0
AUTH_TIMEOUT_S = 20.0
# `agy models` signed out says so and exits 1 in under a second (2C.4 spike, agy 1.5.25); signed in it lists models.
# Never `agy -p`: signed out, that waits on the OAuth URL until killed.
MODELS_AUTH_TIMEOUT_S = 10.0
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")

# What agy does whatever its hooks do (findings §1.1, §1.9, §0.1). No budget_cap: agy has no spend flag, so its
# runs get the timeout and the daily token ceiling by default (spec §8.6). No post_tool_context: Tier L at best
# (findings §1.3). The hook capabilities are the probe's to prove (2E), never declared.
DECLARED_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.HEADLESS_EVENTS,
        Capability.USAGE_TOKENS,
        Capability.CUSTOM_ENDPOINT,
        Capability.SKILLS,
        Capability.CONTEXT_FILE,
    }
)

# How live_run tells a run's agy process (plan 2B.2): argv[0] is `agy` and each word is a whole token. Claude
# Code has no --print-timeout, and the desktop app's --permission-prompt-tool, --output-format and --settings
# must never make one of the owner's sessions a run (review of #898).
MARKER_PROGRAM = "agy"
MARKER_WORDS: tuple[str, ...] = ("-p", "--print-timeout", "--settings")

# Gemini model ids as agy takes them (`--model`). No catalogue (spec §8.7): the owner's plan decides which exist.
# Another vendor's id (claude-…, gpt-…), which agy also offers (`agy models` on 1.5.17 lists claude-… ids), is
# refused here: provider consent is per provider, and this runtime's provider is google.
_MODEL_RE = re.compile(r"^gemini-[a-z0-9][a-z0-9.\-]{1,60}$")

# The model a run uses when nothing names one. `agy models` on a signed-in agy marks none as the default, so the
# owner picked one from its list: Gemini 4 Neon, at medium effort (`agy models`: gemini-4-neon-{low,medium,high,
# xhigh}). agent_runtimes.antigravity.model, or the slot's model:, overrides it.
DEFAULT_MODEL: str | None = "gemini-4-neon-medium"

# agy exits 3 and prints one `AGY_ERROR: {json}` line on stderr when a turn ends on a model or agent failure, or a
# --print-timeout cut (findings §1.1; the JSON carries a status, an error code, retryability and an error id).
EXIT_AGY_ERROR = 3
_AGY_ERROR_RE = re.compile(r"^.*?AGY_ERROR:\s*(\{.*\})\s*$", re.MULTILINE)

# agy's own wording, from the 1.5.16 binary's strings [bin] and findings §1.7 ("Please sign in", [run]). /usage on a
# signed-in agy 1.5.17 prints one tab-separated line per limit: model family, "Weekly Limit Remaining" or "Five Hour
# Limit Remaining", a percentage and an ISO reset time (tests/fixtures/agy/usage.txt, scrubbed). A real quota hit
# is still [pending] (findings §7.3): when one is recorded it becomes a fixture, and USAGE_LIMIT_PATTERNS follow it.
AUTH_PATTERNS = (
    r"Please sign in|not logged into Antigravity|You are currently not signed in|User is not logged in|"
    r"Sign in again|UNAUTHENTICATED"
)
USAGE_LIMIT_PATTERNS = (
    r"individual quota reached|quota (?:reached|exceeded|exhausted)|RESOURCE_EXHAUSTED|weekly quota|spend.?cap|"
    r"prepaid.?balance"
)
TRANSIENT_PATTERNS = (
    r"UNAVAILABLE|DEADLINE_EXCEEDED|transport error|connection (?:reset|refused)|i/o timeout|no such host|"
    r"503 Service Unavailable|502 Bad Gateway|please try again in a minute"
)
_AUTH_RE = re.compile(AUTH_PATTERNS, re.IGNORECASE)


def asks_for_sign_in(text: str) -> bool:
    """Whether agy's output asks for a sign-in (:data:`AUTH_PATTERNS`)."""
    return _AUTH_RE.search(text) is not None


_USAGE_LIMIT_RE = re.compile(USAGE_LIMIT_PATTERNS, re.IGNORECASE)
_TRANSIENT_RE = re.compile(TRANSIENT_PATTERNS, re.IGNORECASE)
# A /usage answer: a limit or quota with a percentage on one line ("Weekly Limit Remaining<TAB>72%"). Never a bare
# "usage" word: agy's help text ("Usage: agy …") isn't a signed-in agy (review of #898).
_USAGE_TEXT_RE = re.compile(r"^[^\n]*\b(?:limit remaining|quota)\b[^\n]*?\b\d{1,3}%", re.IGNORECASE | re.MULTILINE)

# What auth_status says of a run home (findings §7.4.5). The runners' check refuses a run while the recorded
# answer is signed out (check.py, ``signed_out``).
RUN_HOME_AUTH_MODE = "per-run home"
RUN_HOME_NOT_SIGNED_IN = "not signed in (per-run home)"
RUN_HOME_NO_TEMPLATE = "no run template yet (scoutctl agent-runtime install antigravity)"
# agy updates itself unless this is set (its updater, 2C.4 spike): never in a run, a first start or a sign-in check,
# so a run's agy is the version the owner installed and checked. The owner updates agy, outside any run.
NO_AUTO_UPDATE_ENV: Mapping[str, str] = {"AGY_CLI_DISABLE_AUTO_UPDATE": "1"}
# agy keeps its sign-in in the login Keychain unless this is set. A run home has no default keychain (its HOME isn't
# the account's), so agy waits 5 s on a Keychain dialog no one answers, then writes the file anyway (2C.4 v2 spike,
# agy 1.5.26). Forced, the sign-in is a file in the home (hook_paths.AGENT_TOKEN_FILES), which a clone carries (2C.5).
FILE_TOKEN_ENV: Mapping[str, str] = {"AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1"}
# Every agy Scout starts in a run home or the template: a run, a first start, a sign-in, a sign-in check, a probe.
RUN_HOME_ENV: Mapping[str, str] = {**NO_AUTO_UPDATE_ENV, **FILE_TOKEN_ENV}
# XDG_* would point agy (and git, gh) at the owner's own config folders past the home it is given. git and gh find
# the owner's config through account_config_env instead (2C.4, B2).
HOME_ENV_UNSET: tuple[str, ...] = ("XDG_*",)

_NO_DEFAULT = (
    "the antigravity adapter has no default model (`agy models` marks none, and Scout never guesses one): set "
    "agent_runtimes.antigravity.model in scout-config.yaml to an id `agy models` lists, or the slot's model:"
)


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or os.path.expanduser("~"))


class Antigravity:
    id = "antigravity"
    display_name = "Antigravity CLI"
    provider = "google"
    declared_capabilities = DECLARED_CAPABILITIES
    interactive_host = False  # Scout's skills don't run inside an agy session yet (2I)
    keeps_events = True  # stream-json on stdout: exec keeps it as the run's events file (2F.1)

    # -- where agy keeps things -------------------------------------------------

    def data_dir(self, env: Mapping[str, str]) -> Path:
        """Sessions, transcripts and the log (findings §1.6): the one folder a run lets agy write in ~/.gemini."""
        return _home(env) / DATA_DIR_REL

    def config_dir(self, env: Mapping[str, str]) -> Path:
        """Where agy reads its user hooks (``hooks.json``, findings §1.2). Never writable by a run."""
        return _home(env) / CONFIG_DIR_REL

    def sandbox_paths(self, env: Mapping[str, str]) -> SandboxPaths:
        """agy's data folder as a carve-out. ~/.gemini is already protected whole (``hook_paths.AGENT_DIRS``)."""
        return SandboxPaths(protected=(), writable=(self.data_dir(env),))

    # -- the binary ---------------------------------------------------------------

    def locate(self, hint: Path | None) -> Path | None:
        """``hint``, else ``agy`` on PATH, else ``~/.local/bin/agy``; ``None`` when none is executable."""
        candidates: list[Path] = []
        if hint is not None:
            candidates.append(Path(hint))
        if found := shutil.which("agy"):
            candidates.append(Path(found))
        candidates.append(_home(os.environ) / DEFAULT_BINARY_REL)
        for path in candidates:
            if path.is_file() and os.access(path, os.X_OK):
                return path
        return None

    def version(self, binary: Path) -> str | None:
        """The first ``X.Y.Z`` in ``agy --version``; ``None`` on any failure."""
        try:
            proc = subprocess.run(
                [str(binary), "--version"],
                capture_output=True,
                text=True,
                timeout=VERSION_TIMEOUT_S,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        m = _VERSION_RE.search(proc.stdout)
        return m.group(0) if m else None

    def auth_status(self, binary: Path) -> RuntimeAuth:
        """Whether a run's ``HOME`` is signed in, as a run would find it: :meth:`models_auth` in a throwaway clone
        of the template (:mod:`scout.agent_runtimes.run_home`), removed after. Never the owner's ``~/.gemini``
        login, which a run doesn't use, and never a probe in the template itself (it would leave a log there).
        No template is signed out; one that can't be cloned can't tell. It starts agy, so only the doctor and
        ``install --check`` call it for every answer: health and the runners' check read the recorded one
        (:mod:`scout.agent_runtimes.auth_cache`)."""
        template = run_home.template_dir(self.id)
        if template.is_symlink() or not template.is_dir():
            return RuntimeAuth(signed_in=False, mode=RUN_HOME_AUTH_MODE, detail=RUN_HOME_NO_TEMPLATE)
        try:
            home = run_home.prepare(self.id, owner_pid=os.getpid())
        except (run_home.RunHomeError, OSError):
            return RuntimeAuth(signed_in=None, mode=RUN_HOME_AUTH_MODE, detail="the run template couldn't be cloned")
        try:
            auth = self.models_auth(binary, home)
        finally:
            try:
                run_home.remove(home, self.id)
            except (run_home.RunHomeError, OSError):
                pass  # the next prepare reaps it: its owner pid is this process
        if auth.signed_in is False:
            return RuntimeAuth(signed_in=False, mode=RUN_HOME_AUTH_MODE, detail=RUN_HOME_NOT_SIGNED_IN)
        return RuntimeAuth(signed_in=auth.signed_in, mode=RUN_HOME_AUTH_MODE, detail=auth.detail)

    def models_auth(self, binary: Path, home: Path) -> RuntimeAuth:
        """``agy models`` with ``HOME`` set to ``home``, a run's environment and an empty folder, for at most
        :data:`MODELS_AUTH_TIMEOUT_S`: a sign-in message is signed out, exit 0 is signed in, anything else (a
        timeout too) can't tell. No model turn, and never ``agy -p``, which signed out waits on a sign-in. The
        detail is a fixed phrase, never agy's output. agy runs in a process group of its own, killed when agy
        exits or times out (:func:`oneshot.run_group`): a child it leaves holding its output can't stall the check.
        """
        try:
            res = self.run_oneshot((str(binary), "models"), home, MODELS_AUTH_TIMEOUT_S)
        except OSError:
            return RuntimeAuth(signed_in=None, mode="login", detail="agy models didn't run")
        if res.returncode is None:
            return RuntimeAuth(signed_in=None, mode="login", detail="agy models didn't answer in time")
        if asks_for_sign_in(res.output):
            return RuntimeAuth(signed_in=False, mode="login", detail="agy models asked for a sign-in")
        if res.returncode == 0:
            return RuntimeAuth(signed_in=True, mode="login", detail="Google sign-in (agy models answered)")
        return RuntimeAuth(signed_in=None, mode="login", detail=f"agy models exited {res.returncode}")

    def oneshot_env(self, home: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
        """A one-off agy's environment with ``HOME`` set to ``home`` (a template or a run home): a run's
        (``exec.launch_env``'s allowlist: no key, no endpoint), with the updater off, the file token store forced
        (:data:`RUN_HOME_ENV`) and no ``XDG_*``."""
        from scout.agent_runtimes import exec as rt_exec

        launch = Launch(argv=("agy",), env={"HOME": str(home), **RUN_HOME_ENV}, env_unset=HOME_ENV_UNSET)
        return rt_exec.launch_env(self, launch, os.environ if base is None else base)

    def run_oneshot(
        self, argv: tuple[str, ...], home: Path, timeout_s: float, base: Mapping[str, str] | None = None
    ) -> oneshot.Result:
        """``argv`` in :meth:`oneshot_env`, in an empty folder, its process group killed after
        (:func:`oneshot.run_group`). :class:`OSError` when it can't start."""
        import tempfile

        with tempfile.TemporaryDirectory(prefix="scout-agy-") as cwd:
            return oneshot.run_group(argv, env=self.oneshot_env(home, base), cwd=cwd, timeout_s=timeout_s)

    def usage_auth(self, binary: Path, home: Path) -> RuntimeAuth:
        """``agy -p /usage`` with ``HOME`` set to ``home``: quota and reset times with no model turn (findings
        §1.7). For a template's sign-in check (plan 2C.4), never the owner's own home.

        A sign-in message is signed out; quota or usage text on exit 0 is signed in; anything else can't tell. The
        detail is agy's sign-in wording or a fixed phrase, never its output: /usage may name the account.
        """
        # A run's environment with HOME set to ``home``, in an empty folder: /usage needs no vault and no key
        # (review of #898).
        try:
            res = self.run_oneshot((str(binary), "-p", "/usage"), home, AUTH_TIMEOUT_S)
        except OSError:
            return RuntimeAuth(signed_in=None, mode="login", detail="agy -p /usage didn't run")
        if res.returncode is None:
            return RuntimeAuth(signed_in=None, mode="login", detail="agy -p /usage didn't answer in time")
        if m := _AUTH_RE.search(res.output):
            return RuntimeAuth(signed_in=False, mode="login", detail=f"{m.group(0)} (run agy and sign in)")
        if res.returncode == 0 and _USAGE_TEXT_RE.search(res.output):
            return RuntimeAuth(signed_in=True, mode="login", detail="Google sign-in (agy /usage answered)")
        return RuntimeAuth(signed_in=None, mode="login", detail=f"agy -p /usage exited {res.returncode}")

    def capabilities(self, vault: Path, binary: Path, version: str | None) -> frozenset[Capability]:
        """``DECLARED_CAPABILITIES`` plus proven hook capabilities from a fresh owner-store probe cache (plan 2E).

        Never spawns a subprocess: reads ``~/.local/state/scout/scout-agent-runtime-probes.json`` only,
        verifies the probed binary identity, and intersects cached names against
        ``BASE_PROVEN_CAPABILITIES`` (base entry) and ``FAIL_CLOSED_CAPABILITIES`` (separate
        ``<id>:failure_modes`` entry), never trusting arbitrary capability names.
        """
        del vault
        from scout.agent_runtimes import agy_probe

        p_root = agy_probe.default_plugin_root()
        scoutctl = agy_probe.default_scoutctl()
        cached = agy_probe.read_cache(self.id)
        if cached is None or not agy_probe.is_fresh(
            cached, version=version, binary=binary, plugin_root=p_root, scoutctl=scoutctl
        ):
            return DECLARED_CAPABILITIES
        proven: set[Capability] = set()
        for name in cached.proven:
            try:
                cap = Capability(name)
            except ValueError:
                continue
            if cap in agy_probe.BASE_PROVEN_CAPABILITIES:
                proven.add(cap)
        fm_cached = agy_probe.read_cache(agy_probe.failure_modes_cache_key(self.id))
        if (
            fm_cached is not None
            and fm_cached.failure_modes_ok
            and agy_probe.is_fresh(fm_cached, version=version, binary=binary, plugin_root=p_root, scoutctl=scoutctl)
        ):
            for name in fm_cached.proven:
                try:
                    cap = Capability(name)
                except ValueError:
                    continue
                if cap in agy_probe.FAIL_CLOSED_CAPABILITIES:
                    proven.add(cap)
        return DECLARED_CAPABILITIES | frozenset(proven)

    # -- models -------------------------------------------------------------------

    def validate_model(self, value: object, *, where: str) -> str:
        """A ``gemini-…`` id, lower-cased; anything else is a ConfigError naming *where* and the value."""
        if isinstance(value, str):
            normalised = value.strip().lower()
            if _MODEL_RE.match(normalised):
                return normalised
        raise ConfigError(f"{where}: model {value!r} isn't an Antigravity CLI model (a gemini-… id)")

    def default_model(self) -> str:
        if DEFAULT_MODEL is None:
            raise ConfigError(_NO_DEFAULT)
        return DEFAULT_MODEL

    def known_models(self) -> tuple[str, ...]:
        """None: `agy models` lists what the owner's plan offers, which changes without a new agy (spec §8.7)."""
        return ()

    # -- a run --------------------------------------------------------------------

    def settings_json(self, req: RunRequest, env: Mapping[str, str] | None = None) -> str:
        """The run's ``--settings``: agy's own permission engine denies writes to its gate config and the vault's
        agent and git folders, a second layer under Scout's hook and the sandbox (findings §1.9).

        Compact, keys sorted, so the argv is stable. It never sets ``modelProvider``: a run uses the owner's login,
        and only the probe (2E) points agy at a fake. The rule form, ``write_file(<path>)``, is agy's own
        (``write_file(/)``, ``read_file(%s)`` in the 1.5.16 binary [bin]); 2E's probe proves agy honours it.
        """
        home_env: Mapping[str, str] = os.environ if env is None else env
        if req.home is not None:
            home_env = {"HOME": str(req.home)}
        vault = Path(os.path.normpath(os.path.abspath(req.vault)))
        paths = (self.config_dir(home_env), vault / ".agents", vault / ".gemini", vault / ".git")
        # Each path as spelled and as resolved (/tmp is /private/tmp on macOS): agy may compare either form, so
        # a link on the way must not let one through (review of #898).
        forms: list[str] = []
        for p in paths:
            for form in (os.path.normpath(os.path.abspath(p)), os.path.realpath(p)):
                if form not in forms:
                    forms.append(form)
        deny = [f"write_file({f})" for f in forms]
        return json.dumps({"permissions": {"deny": deny}}, sort_keys=True, separators=(",", ":"))

    def headless_argv(self, req: RunRequest) -> Launch:
        """``agy -p PROMPT --output-format stream-json --model MODEL --print-timeout <N>s --settings JSON``, run
        in the vault with ``HOME`` set to the run's own (``req.home``). ``budget_cap`` is ignored (no spend flag;
        the timeout and the token ceiling stand in).

        ``--print-timeout`` is the run timeout, so agy ends its own turn (exit 3, ``AGY_ERROR``) as the runner's
        timer would; ``0s`` is agy's "wait for the turn" when the run has none. The rest of the environment is
        ``exec.launch_env``'s allowlist. A request with no run home, or one that isn't a run home, is a
        ConfigError: agy never starts with the owner's ``HOME``.
        """
        if req.home is None:
            raise ConfigError(f"an agy run needs its own HOME ({run_home.ENV}; `scoutctl agent-runtime home prepare`)")
        try:
            home = run_home.check(req.home, self.id)
        except run_home.RunHomeError as e:
            raise ConfigError(f"an agy run needs its own HOME: {e}") from e
        # git and gh find the owner's own config through these, never through links in the run home (2C.4, B2).
        env = {"HOME": str(home), **run_home.account_config_env(self.id), **RUN_HOME_ENV}
        return Launch(argv=self.run_argv(req), env=env, cwd=req.vault, env_unset=HOME_ENV_UNSET)

    def run_argv(self, req: RunRequest) -> tuple[str, ...]:
        """The run's argv (see :meth:`headless_argv`) without its ``HOME`` rule. Only for the free gate probe
        (``hook_probe``), which runs agy against a fake model in a throwaway home of its own, sandboxed away from
        the owner's ``~/.gemini``: a run always goes through :meth:`headless_argv`."""
        binary = req.binary or self.locate(None)
        if binary is None:
            raise FileNotFoundError("agy not found (pass --bin, or install Antigravity CLI)")
        if Path(binary).name != MARKER_PROGRAM:
            # live_run tells a run's agy by its program name: under another name the run would look like none.
            raise ConfigError(f"Antigravity CLI must be run as {MARKER_PROGRAM!r}, not {Path(binary).name!r}")
        model = self.validate_model(req.model, where="the run's model")
        timeout = f"{max(0, int(req.timeout_s or 0))}s"
        argv = (
            str(binary),
            "-p",
            req.prompt,
            "--output-format",
            "stream-json",
            "--model",
            model,
            "--print-timeout",
            timeout,
            "--settings",
            self.settings_json(req),
        )
        return argv

    def classify_failure(self, log_tail: str, exit_code: int) -> Failure:
        """The last ``AGY_ERROR`` line first (exit 3), then agy's own text: auth, usage limit, transient, else other.

        Only agy's own lines are read: the stream-json events (lines that start with ``{``) carry the model's text,
        vault content included, which must never pass for a quota or sign-in message. A retryable ``AGY_ERROR`` that
        names neither is transient. A usage limit carries the reset time when the text names one Scout's parser
        reads; agy's quota wording is still [pending] (findings §7.3).

        TODO(2F, where the runner wires this in): feed it whole lines, never a tail cut by bytes. A cut mid-event
        leaves a line that doesn't start with ``{``, and the model's text in it would be read as agy's.
        """
        if exit_code == 0:
            return Failure(FailureKind.OTHER, None, "exit 0")
        retryable = False
        # "\n" only, never splitlines(): Go's JSON escapes U+2028 and U+2029 (and every control
        # character) but leaves U+0085 raw, which splitlines() would split an event on (review of #898).
        own = [line for line in log_tail.split("\n") if not line.lstrip().startswith("{")]
        text = "\n".join(line for line in own if "AGY_ERROR" not in line)
        if errors := _AGY_ERROR_RE.findall("\n".join(own)):
            parsed = _agy_error(errors[-1])
            if parsed is not None:
                retryable, detail = parsed
                text = f"{detail}\n{text}"
        if m := _AUTH_RE.search(text):
            return Failure(FailureKind.AUTH, None, m.group(0))
        limit_lines = [line for line in text.split("\n") if _USAGE_LIMIT_RE.search(line)]
        if limit_lines:
            line = limit_lines[-1].strip()
            return Failure(FailureKind.USAGE_LIMIT, _reset_from(text), line[:200])
        if m := _TRANSIENT_RE.search(text):
            return Failure(FailureKind.TRANSIENT, None, m.group(0))
        if retryable:
            return Failure(FailureKind.TRANSIENT, None, "AGY_ERROR (retryable)")
        return Failure(FailureKind.OTHER, None, f"exit {exit_code}")

    def process_markers(self, req: RunRequest | None = None) -> ProcessMarkers:
        return ProcessMarkers(argv_words=MARKER_WORDS, env={}, program=MARKER_PROGRAM)

    def parse_events(self, lines: Iterable[str]) -> Iterator[RunEvent]:
        """agy's ``--output-format stream-json`` lines as :class:`RunEvent` (plan 2F.1; findings §1.1)."""
        attempt = _Attempt()  # each `init` starts a new one (a retry appends to the same events file)
        for line in lines:
            text = line.strip()
            if not text:
                continue
            try:
                event = json.loads(text)
            except ValueError:
                event = None
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                yield RunEvent("unparsed")
                continue
            if event["type"] == "init":
                attempt = _Attempt()
            yield from _events_of(event, attempt)


# The error a pre-tool hook's deny leaves on a tool step (findings §4: "tool call denied by pre-tool hook: …").
_HOOK_DENIED_RE = re.compile(r"denied by (?:the )?pre-?tool hook", re.IGNORECASE)


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _usage_event(usage: object, *, model: object, final: bool) -> RunEvent | None:
    """agy's ``usage{input_tokens, output_tokens, thinking_tokens, cache_read_tokens, total_tokens}``."""
    if not isinstance(usage, dict):
        return None
    total = _count(usage.get("total_tokens"))
    if total is None:
        parts = [_count(usage.get(k)) for k in ("input_tokens", "output_tokens", "thinking_tokens")]
        total = sum(p for p in parts if p is not None) if any(p is not None for p in parts) else None
    if total is None:
        return None
    return RunEvent(
        "usage",
        tokens=total,
        input_tokens=_count(usage.get("input_tokens")),
        output_tokens=_count(usage.get("output_tokens")),
        cache_read_tokens=_count(usage.get("cache_read_tokens")),
        model=model if isinstance(model, str) and model else None,
        final_usage=final,
    )


@dataclass
class _Attempt:
    """What one attempt's stream has said so far, so a step or a denial is counted once (#909 review S2).

    ``finished``: the ``step_index`` of each finished tool step (agy may emit a step again). ``hook_denied``: the
    tool name of each step the pre-tool hook refused, by ``step_index`` when it had one. ``result.denied_actions``
    may list those same refusals; each one already counted is matched off, by ``step_index`` when the entry has
    one, else by a hook reason and the tool's name. agy's exact shapes still need confirming on a real stream.
    """

    finished: set[int] = field(default_factory=set)
    hook_denied: list[tuple[int | None, str | None]] = field(default_factory=list)

    def new_denials(self, actions: object) -> int:
        """How many of ``result.denied_actions`` weren't already counted from a step's hook error."""
        if not isinstance(actions, list):
            return 0
        unmatched = list(self.hook_denied)
        new = 0
        for action in actions:
            entry = action if isinstance(action, dict) else {}
            index = _count(entry.get("step_index"))
            name = entry.get("tool_name") if isinstance(entry.get("tool_name"), str) else None
            reason = entry.get("reason")
            match = None
            if index is not None:
                match = next((d for d in unmatched if d[0] == index), None)
            elif isinstance(reason, str) and _HOOK_DENIED_RE.search(reason):
                match = next((d for d in unmatched if d[1] == name), None)
            if match is None:
                new += 1
            else:
                unmatched.remove(match)
        return new


def _events_of(event: Mapping[str, Any], attempt: _Attempt) -> Iterator[RunEvent]:
    """One stream-json object's events. A type agy adds later is skipped, not counted as unparsed: it is agy's."""
    from scout.agent_runtimes.antigravity_gate import TOOL_CLASSES

    kind = event["type"]
    if kind == "init":
        yield RunEvent("init")
    elif kind == "step_update":
        info = event.get("tool_info")
        index = _count(event.get("step_index"))
        if index is not None and index in attempt.finished:
            return  # a finished step emitted again: its call, result and usage are already counted
        if event.get("step_type") == "tool" and isinstance(info, dict) and ("output" in info or "error" in info):
            # Only a finished step (it has an output or an error): a step agy updates while it runs is one call.
            if index is not None:
                attempt.finished.add(index)
            name = event.get("tool_name") or info.get("name")
            name = name if isinstance(name, str) else None
            params = info.get("parameters")
            tool_kind = TOOL_CLASSES[name][0] if name is not None and name in TOOL_CLASSES else "unknown"
            yield RunEvent(
                "tool_call", name=name, tool_kind=tool_kind, input=params if isinstance(params, dict) else None
            )
            error = info.get("error")
            refused = isinstance(error, str) and bool(_HOOK_DENIED_RE.search(error))
            if refused:
                attempt.hook_denied.append((index, name))
            yield RunEvent("tool_result", ok=not error, denied=int(refused))
        elif event.get("step_type") == "agent_response":
            yield RunEvent("message")
        if (usage := _usage_event(event.get("usage"), model=event.get("model"), final=False)) is not None:
            yield usage
    elif kind == "result":
        if (usage := _usage_event(event.get("usage"), model=event.get("model"), final=True)) is not None:
            yield usage
        status = event.get("status")
        yield RunEvent(
            "final",
            ok=status == "success",
            reason=status if isinstance(status, str) else None,
            denied=attempt.new_denials(event.get("denied_actions")),
        )


# The AGY_ERROR keys that are agy's own verdict (findings §1.1: a status and an error code), not message text.
_ERROR_CODE_KEYS = ("status", "code", "errorcode")


def _agy_error(raw: str) -> tuple[bool, str] | None:
    """(retryable, the text the patterns read) from one ``AGY_ERROR`` payload, or None when it isn't JSON.

    The status and error code when the payload has one: a message may quote the model or the vault (review of
    #898). Without either, every string value is kept, whatever its key, so a renamed field still reaches the
    patterns."""
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    retryable = any(
        k.lower().replace("_", "") in ("retryable", "isretryable") and v is True for k, v in payload.items()
    )
    codes = [
        f"{v}"
        for k, v in payload.items()
        if k.lower().replace("_", "") in _ERROR_CODE_KEYS and isinstance(v, (str, int)) and not isinstance(v, bool)
    ]
    if codes:
        return retryable, " ".join(codes)[:500]
    strings = [f"{v}" for v in _walk(payload) if isinstance(v, (str, int)) and not isinstance(v, bool)]
    return retryable, " ".join(strings)[:500]


def _walk(value: object) -> list[object]:
    if isinstance(value, dict):
        return [x for v in value.values() for x in _walk(v)]
    if isinstance(value, list):
        return [x for v in value for x in _walk(v)]
    return [value]


def _reset_from(text: str) -> datetime | None:
    """A reset time in a form Scout's Claude parser reads ("… limit … resets 3:15pm"), else None."""
    from scout.scripts.rate_limit_reset import find_reset

    return find_reset(text, now=datetime.now(UTC).astimezone())


__all__ = [
    "AUTH_PATTERNS",
    "CONFIG_DIR_REL",
    "DATA_DIR_REL",
    "DECLARED_CAPABILITIES",
    "DEFAULT_BINARY_REL",
    "DEFAULT_MODEL",
    "EXIT_AGY_ERROR",
    "FILE_TOKEN_ENV",
    "MARKER_PROGRAM",
    "MARKER_WORDS",
    "MODELS_AUTH_TIMEOUT_S",
    "RUN_HOME_ENV",
    "RUN_HOME_NOT_SIGNED_IN",
    "RUN_HOME_NO_TEMPLATE",
    "TRANSIENT_PATTERNS",
    "USAGE_LIMIT_PATTERNS",
    "Antigravity",
]
