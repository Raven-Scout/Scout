"""The optional weekly usage count: off until the owner turns it on (``scoutctl telemetry on``).

Once it is on, this computer sends one small message a week, so the project can tell how many installs are in use
and which versions they run. :func:`message` builds the whole of it, and ``scoutctl telemetry status`` prints it:

* a random ID made here when the count is turned on. It comes from ``uuid4``, never from the machine, the vault or
  the account, and turning the count off deletes it;
* the version of Scout.

Nothing else is added, and PRIVACY.md ("The optional usage count") and docs/privacy.html describe exactly this.
Keep the three in step: ``tests/unit/test_telemetry.py`` fails when a field is added here.

**Who can turn it on.** The choice is an owner store, ``~/.local/state/scout/scout-telemetry.json``
(``kb.hook_paths.TELEMETRY_NAME``), outside the vault: a scheduled run can't write it, and a vault that is shared or
synced to another computer carries neither the choice nor the ID. The owner is asked once: by ``scoutctl setup`` at a
terminal, or by the Mac app (its setup's last step, else the Today page), and the default is no. Any answer is stored,
so neither asks again (:func:`answered`). ``--yes``, an upgrade and a missing or damaged file all mean off.

**When it sends.** The schedule tick asks :func:`due` when it has no slot to fire, and starts :func:`send` in a process
of its own. A send that fails is tried again a day later, without a word: counting never holds up or fails a run.
``DO_NOT_TRACK=1`` stops it whatever the file says. The tick runs under launchd or cron, which never see what the
owner's shell profile exports, so :func:`send` asks the owner's shell too (:func:`shell_opts_out`).

The receiver is the PostHog project the website already uses (docs/analytics.js), with the same public key.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import pwd
import signal
import subprocess
import tempfile
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import __version__, safe_write
from scout.kb import hook_paths
from scout.kb.hook_paths import TELEMETRY_NAME

SCHEMA = 1
REPORT_SCHEMA = 1  # `scoutctl telemetry status --json`, which the Mac app reads
URL = "https://us.i.posthog.com/i/v0/e/"
# PostHog's public project key: it can only add events, and the website publishes the same one.
KEY = "phc_w32gYfKcEpFCFsKvtYG48CQA7kauyZUaSafK38rbGHKj"
EVENT = "scout_active_week"
EVERY = _dt.timedelta(days=7)
RETRY = _dt.timedelta(days=1)
TIMEOUT_S = 5
SHELL_TIMEOUT_S = 15
NO_ID = "00000000-0000-0000-0000-000000000000"  # shown while the count is off
_SHELL_MARK = "scout-usage-count-env"

QUESTION = "Share a small weekly count, so the project knows Scout is being used?"
EXPLAIN = (
    "It sends a random ID made for this and Scout's version, once a week, and nothing else. "
    "See it any time with scoutctl telemetry status; turn it off with scoutctl telemetry off."
)


@dataclass(frozen=True)
class State:
    """The owner's choice. ``install_id`` is set only while the count is on."""

    enabled: bool = False
    install_id: str = ""
    last_sent: _dt.datetime | None = None
    last_try: _dt.datetime | None = None


OFF = State()


def store_path() -> Path:
    """The owner store, under the account's home (never ``$HOME``, which a run sets its own of)."""
    return hook_paths.account_home() / ".local" / "state" / "scout" / TELEMETRY_NAME


def _time(value: object) -> _dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=_dt.UTC)


def load(path: Path | None = None) -> State:
    """The stored choice. A missing or unreadable file, a wrong shape or a bad ID is off."""
    try:
        data = json.loads((path or store_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return OFF
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("enabled") is not True:
        return OFF
    try:
        install_id = str(uuid.UUID(str(data.get("install_id"))))
    except ValueError:
        return OFF
    return State(True, install_id, _time(data.get("last_sent")), _time(data.get("last_try")))


def answered(path: Path | None = None) -> bool:
    """Whether the owner has said yes or no. A missing or unreadable file is no answer, so they may be asked."""
    try:
        data = json.loads((path or store_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("schema") == SCHEMA and isinstance(data.get("enabled"), bool)


def _save(state: State, path: Path) -> None:
    data: dict[str, Any] = {"schema": SCHEMA, "enabled": state.enabled}
    if state.enabled:
        data["install_id"] = state.install_id
        for name, at in (("last_sent", state.last_sent), ("last_try", state.last_try)):
            if at is not None:
                data[name] = at.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(path, json.dumps(data, indent=2) + "\n", mode=0o600)


def turn_on(path: Path | None = None) -> State:
    """Turn the count on with a new random ID; already on, keep the one there is."""
    where = path or store_path()
    state = load(where)
    if not state.enabled:
        state = State(True, str(uuid.uuid4()))
        _save(state, where)
    return state


def turn_off(path: Path | None = None) -> bool:
    """Turn the count off and delete the ID. True when it was on."""
    where = path or store_path()
    was = load(where).enabled
    _save(OFF, where)
    return was


def blocked(env: Mapping[str, str] | None = None) -> bool:
    """Whether ``DO_NOT_TRACK`` is set: any value but empty, ``0``, ``false`` and ``no`` stops the count."""
    env = os.environ if env is None else env
    return env.get("DO_NOT_TRACK", "").strip().lower() not in ("", "0", "false", "no")


def _owner_shell() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_shell
    except KeyError:
        return ""


def shell_opts_out(shell: str | None = None, *, timeout: float = SHELL_TIMEOUT_S) -> bool:
    """Whether the owner's login shell exports ``DO_NOT_TRACK``, or can't be asked: no answer means don't send.

    launchd and cron start the tick with an environment of their own, so a ``DO_NOT_TRACK=1`` in ``~/.zshrc`` never
    reaches it. The shell runs as a login and interactive one, which reads every startup file, and in a session of its
    own that is killed afterwards. Only a send that is due and the app's question (:func:`report`) get here, so nobody
    who said no starts one.
    """
    shell = _owner_shell() if shell is None else shell
    if not shell:
        return True
    with tempfile.TemporaryFile() as out:  # not a pipe: a job a startup file leaves behind would hold it open
        try:
            proc = subprocess.Popen(
                [shell, "-l", "-i", "-c", f"echo {_SHELL_MARK}; env"],
                cwd=str(hook_paths.account_home()),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            return True
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return True
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
        out.seek(0)
        text = out.read().decode("utf-8", "replace")
    _, mark, listing = text.rpartition(_SHELL_MARK + "\n")
    if code != 0 or not mark:
        return True
    return blocked(dict(line.split("=", 1) for line in listing.splitlines() if "=" in line))


def message(install_id: str) -> dict[str, Any]:
    """The whole message. The two ``$`` settings carry nothing: they tell PostHog to keep no profile for the ID and
    not to look up a place from the address the request came from."""
    return {
        "api_key": KEY,
        "event": EVENT,
        "distinct_id": install_id,
        "properties": {
            "version": __version__,
            "$process_person_profile": False,
            "$geoip_disable": True,
        },
    }


def report(
    *,
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
    opts_out: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """``scoutctl telemetry status --json``: what the Mac app's switch and its one question show. Sends nothing.

    ``may_ask`` is true only while the owner has given no answer and hasn't set ``DO_NOT_TRACK``. The app never sees
    what their shell exports, so their shell is asked, but only when nothing else already says not to ask.
    """
    state = load(path)
    has_answer = answered(path)
    return {
        "schema_version": REPORT_SCHEMA,
        "enabled": state.enabled,
        "may_ask": not has_answer and not blocked(env) and not (opts_out or shell_opts_out)(),
        "last_sent": state.last_sent.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if state.last_sent else None,
        "message": json.dumps(message(state.install_id or NO_ID), indent=2),
        "url": URL,
    }


def due(now: _dt.datetime, *, path: Path | None = None, env: Mapping[str, str] | None = None) -> bool:
    """Whether a message is due: on, not blocked, none sent for a week, and none tried for a day.

    A time in the future (the clock was set back) counts as never, so a wrong clock can't stop the count for good.
    """
    if blocked(env):
        return False
    state = load(path)
    if not state.enabled:
        return False

    def past(at: _dt.datetime | None, gap: _dt.timedelta) -> bool:
        return at is None or at > now or now - at >= gap

    return past(state.last_sent, EVERY) and past(state.last_try, RETRY)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The message goes to :data:`URL` or nowhere."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _post(body: bytes) -> None:
    req = urllib.request.Request(
        URL, data=body, method="POST", headers={"Content-Type": "application/json", "User-Agent": "scoutctl"}
    )
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT_S) as resp:
        resp.read(1024)


def send(
    now: _dt.datetime,
    *,
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
    post: Callable[[bytes], None] = _post,
) -> bool:
    """Send the week's message if it is :func:`due`; True when it went. A network failure is not an error.

    The try is stored before the request, so a send that dies half way is not repeated every tick. The file is read
    again before the send is recorded: a ``telemetry off`` meanwhile stays off.
    """
    where = path or store_path()
    if not due(now, path=where, env=env):
        return False
    state = load(where)
    tried = State(True, state.install_id, state.last_sent, now)
    _save(tried, where)
    if shell_opts_out():
        return False
    if load(where).install_id != state.install_id:  # turned off while the shell was asked
        return False
    try:
        post(json.dumps(message(state.install_id)).encode("utf-8"))
    except OSError:  # urllib's URLError and HTTPError, and a timeout, are all OSErrors
        return False
    if load(where).install_id == state.install_id:
        _save(State(True, state.install_id, now, now), where)
    return True
