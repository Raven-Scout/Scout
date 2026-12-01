"""Retention for the run broker's engine clones (scout.sandbox.engine_prune): only clones the broker's own log
records, still the folder it made and over a day old, go, once their branch was promoted or discarded or after the
owner's days with nothing staged. Health counts them from the log.

A local bare repository stands in for GitHub, as in ``test_engine_clone``; nothing here touches the network.
"""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli, health
from scout.sandbox import broker, engine_clone, engine_prune, engine_push
from tests.unit.test_engine_clone import NAME, World, _git, owner_config, world  # noqa: F401 - the fixture

RUN = "scout-broker.abc123"


def _now(**later: float) -> dt.datetime:
    return dt.datetime.now(dt.UTC) + dt.timedelta(**later)


def _broker_clone(world: World, name: str = NAME) -> Path:
    b = broker.Broker.for_vault(world.vault, world.env(), run_id=RUN)
    reply = b.handle({"v": broker.PROTOCOL, "verb": "engine_clone", "name": name})
    assert reply.exit == 0, reply.stderr
    return world.home / ".scout-worktrees" / name


def _stage(world: World, clone: Path, name: str = NAME) -> engine_push.PushResult:
    _git(clone, "switch", "-q", "-c", f"scout/{name}")
    (clone / "plugin" / "engine" / "scout" / "wrap.py").write_text("def wrap() -> str:\n    return 'x'\n")
    _git(clone, "commit", "-qam", "engine: tidy the wrap")
    result = engine_push.push(name, vault=world.vault, env=world.env())
    engine_push.record(world.vault, result, run=RUN, source="broker", env=world.env())
    assert result.status == "staged", result.line()
    return result


def _log(world: World) -> list[dict]:
    path = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    return [json.loads(line) for line in path.read_text().splitlines()]


def _prune(world: World, **kw: object) -> engine_prune.PruneResult:
    kw.setdefault("apply", True)
    kw.setdefault("source", "test")
    return engine_prune.prune(world.env(), **kw)  # type: ignore[arg-type]


# -- the log -------------------------------------------------------------------------------------------------------


def test_the_broker_logs_a_clones_size_and_identity_never_in_the_vault(world: World) -> None:
    clone = _broker_clone(world)
    row = _log(world)[-1]["payload"]
    st = os.lstat(clone / ".git")
    assert (row["ino"], row["dev"]) == (st.st_ino, st.st_dev)
    assert row["bytes"] > 0
    assert len(row["clone_id"]) == 32
    assert (clone / ".git" / engine_clone.CLONE_ID_NAME).read_text() == row["clone_id"] + "\n"
    vault_rows = [
        json.loads(line)
        for f in (world.vault / ".scout-logs").glob("schedule-events-*.jsonl")
        for line in f.read_text().splitlines()
    ]
    assert all(not {"ino", "bytes", "clone_id"} & r["payload"].keys() for r in vault_rows)
    assert engine_prune.clones(world.env())[0].name == NAME


def test_only_clones_the_broker_made_are_counted(world: World) -> None:
    owner_made = engine_clone.clone("owner-made", env=world.env())  # the owner's own session: source cli
    engine_clone.record(world.vault, owner_made, run=None, source="cli:engine_clone", env=world.env())
    assert engine_prune.clones(world.env()) == []
    _broker_clone(world)
    assert [c.name for c in engine_prune.clones(world.env())] == [NAME]
    # Junk and rows of other shapes are skipped.
    with (engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME).open("a") as f:
        f.write("not json\n[1]\n")
        f.write(json.dumps({"ts": "never", "kind": engine_clone.EVENT, "payload": {}}) + "\n")
        f.write(json.dumps({"ts": "2026-01-01T00:00:00", "kind": engine_prune.PRUNED, "payload": {"name": "../x"}}))
        f.write("\n")
    assert [c.name for c in engine_prune.clones(world.env())] == [NAME]


# -- the rules -----------------------------------------------------------------------------------------------------


def test_a_fresh_clone_is_never_pruned(world: World) -> None:
    _broker_clone(world)
    assert engine_prune.reasons(engine_prune.clones(world.env()), world.env(), now=_now(hours=23), stale_days=0) == []


def test_a_clone_with_nothing_staged_goes_after_the_owners_days(world: World) -> None:
    clone = _broker_clone(world)
    (world.home / ".scout-worktrees" / "release-v1").mkdir()  # the owner's own: never touched
    assert _prune(world, now=_now(days=6)).removed == 0
    result = _prune(world, now=_now(days=8))
    assert (result.exit, result.removed) == (0, 1), result.lines
    assert not clone.exists() and (world.home / ".scout-worktrees" / "release-v1").is_dir()
    assert result.lines[-1].startswith("engine prune: removed 1 clone, freed")
    assert _log(world)[-1]["payload"] == {
        "name": NAME,
        "reason": engine_prune.STALE,
        "outcome": "removed",
        "bytes": result.freed,
    }
    assert engine_prune.clones(world.env()) == []
    assert [p.name for p in (world.home / ".scout-worktrees").iterdir()] == ["release-v1"]


def test_the_owners_days_come_from_the_config(world: World) -> None:
    owner_config(world.home, remote_urls=[str(world.upstream)], prune_after_days=2)
    _broker_clone(world)
    assert _prune(world, now=_now(days=3)).removed == 1


def test_a_promoted_branchs_clone_goes_after_a_day(world: World) -> None:
    clone = _broker_clone(world)
    _stage(world, clone)
    record = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR / f"{NAME}.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "status": "promoted"}))
    result = _prune(world, now=_now(days=2))
    assert result.removed == 1 and f"({engine_prune.PROMOTED}," in result.lines[0]


def test_a_discarded_branchs_clone_goes_after_a_day(world: World) -> None:
    clone = _broker_clone(world)
    _stage(world, clone)
    assert engine_push.discard(NAME, env=world.env()).exit == 0
    result = _prune(world, now=_now(days=2))
    assert result.removed == 1 and f"({engine_prune.DISCARDED}," in result.lines[0]


def test_a_promotion_staged_in_the_clones_own_second_counts(world: World) -> None:
    clone = _broker_clone(world)
    _stage(world, clone)
    made = engine_prune.clones(world.env())[0].at
    record = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR / f"{NAME}.json"
    same_second = made.replace(microsecond=0).isoformat(timespec="seconds")  # how stage() writes "at"
    record.write_text(json.dumps({**json.loads(record.read_text()), "status": "promoted", "at": same_second}))
    assert _prune(world, now=_now(days=2)).removed == 1


@pytest.mark.parametrize("status", ["pending", "promoting", "discarding"])
def test_a_branch_waiting_for_the_owner_keeps_its_clone(world: World, status: str) -> None:
    clone = _broker_clone(world)
    _stage(world, clone)
    record = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR / f"{NAME}.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "status": status}))
    assert _prune(world, now=_now(days=60)).removed == 0
    assert clone.is_dir()


def test_a_promotion_of_an_earlier_clone_of_the_name_is_no_reason(world: World) -> None:
    clone = _broker_clone(world)
    record = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR / f"{NAME}.json"
    record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    record.write_text(json.dumps({"name": NAME, "status": "promoted", "at": "2026-01-01T00:00:00+00:00"}))
    assert _prune(world, now=_now(days=2)).removed == 0  # this clone's own work was never staged
    size = engine_prune._mb(engine_prune.clones(world.env())[0].bytes)
    assert _prune(world, now=_now(days=8)).lines[0].endswith(f"({engine_prune.STALE}, {size})")
    assert not clone.exists()


# -- the folder ----------------------------------------------------------------------------------------------------


def test_a_folder_made_again_under_the_name_is_kept_and_no_longer_counted(world: World) -> None:
    clone = _broker_clone(world)
    shutil.rmtree(clone)
    clone.mkdir()
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    result = _prune(world, now=_now(days=8))
    assert result.removed == 0 and "isn't the clone the broker made" in result.lines[0]
    assert (clone / ".git").is_dir()
    assert engine_prune.clones(world.env()) == []


@pytest.mark.parametrize("kind", ["file", "link", "no-git"])
def test_anything_else_under_the_name_is_kept(world: World, tmp_path: Path, kind: str) -> None:
    clone = _broker_clone(world)
    shutil.rmtree(clone)
    if kind == "file":
        clone.write_text("x")
    elif kind == "link":
        (tmp_path / "elsewhere").mkdir()
        clone.symlink_to(tmp_path / "elsewhere")
    else:
        clone.mkdir()
    assert _prune(world, now=_now(days=8)).removed == 0
    assert os.path.lexists(clone)
    assert kind != "link" or (tmp_path / "elsewhere").is_dir()


def test_a_clone_already_gone_is_no_longer_counted(world: World) -> None:
    shutil.rmtree(_broker_clone(world))
    result = _prune(world, now=_now(days=8))
    assert "already gone" in result.lines[0] and engine_prune.clones(world.env()) == []
    assert _log(world)[-1]["payload"]["outcome"] == "gone"


def test_a_clone_logged_without_its_identity_is_kept(world: World) -> None:
    clone = _broker_clone(world)
    path = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    rows = _log(world)
    for key in ("ino", "dev"):
        rows[-1]["payload"].pop(key)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    result = _prune(world, now=_now(days=8))
    assert "no identity" in result.lines[0] and clone.is_dir()


def test_what_an_interrupted_prune_left_is_removed(world: World) -> None:
    _broker_clone(world)
    worktrees = world.home / ".scout-worktrees"
    (worktrees / f"{engine_prune.TRASH_PREFIX}{NAME}.dead").mkdir()
    (worktrees / f"{engine_prune.TRASH_PREFIX}file").write_text("x")
    _prune(world, now=_now(days=8))
    assert sorted(p.name for p in worktrees.iterdir()) == [f"{engine_prune.TRASH_PREFIX}file"]


def test_a_symlinked_clones_folder_is_never_pruned(world: World, tmp_path: Path) -> None:
    clone = _broker_clone(world)
    real = tmp_path / "real-worktrees"
    (world.home / ".scout-worktrees").rename(real)
    (world.home / ".scout-worktrees").symlink_to(real)
    result = _prune(world, now=_now(days=8))
    assert result.exit == engine_push.EXIT_FAILED and "isn't a real folder" in result.lines[0]
    assert (real / clone.name).is_dir()
    assert _prune(world, now=_now(hours=1)).lines == ["engine prune: nothing to remove"]


def test_without_apply_it_only_lists(world: World) -> None:
    clone = _broker_clone(world)
    shown = _prune(world, apply=False, now=_now(days=8))
    assert shown.exit == engine_push.EXIT_ASK and shown.lines[0].startswith(f"would remove ~/.scout-worktrees/{NAME}")
    assert clone.is_dir()
    assert _prune(world, apply=False, now=_now(hours=1)).lines == ["engine prune: nothing to remove"]


def test_one_prune_at_a_time(world: World) -> None:
    _broker_clone(world)
    with broker._locked(engine_push.push_dir(world.env()) / engine_prune.LOCK_NAME):
        assert _prune(world, now=_now(days=8)).lines == ["engine prune: another prune is running"]


def test_a_brokers_folder_that_isnt_the_owners_prunes_nothing(world: World, tmp_path: Path) -> None:
    clone = _broker_clone(world)
    folder = engine_push.push_dir(world.env())
    folder.rename(tmp_path / "moved")
    folder.symlink_to(tmp_path / "moved")
    assert _prune(world, now=_now(days=8)).exit == engine_push.EXIT_NOT_RUN
    assert clone.is_dir()


# -- the broker, the CLI and health --------------------------------------------------------------------------------


def test_the_broker_prunes_in_the_background_as_it_starts(world: World) -> None:
    clone = _broker_clone(world)
    owner_config(world.home, remote_urls=[str(world.upstream)], prune_after_days=1)
    _age(world, days=2)
    broker._prune_in_background(world.env()).join(30)
    assert not clone.exists()


def test_a_background_prune_that_fails_never_stops_the_broker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(engine_prune, "prune", boom)
    broker._prune_in_background({"HOME": os.environ["HOME"]}).join(30)
    assert "engine prune failed (RuntimeError)" in capsys.readouterr().out


def _owner(world: World) -> dict[str, str]:
    env = world.env(SCOUT_DATA_DIR=str(world.vault))
    for key in ("SCOUT_MODE", "SCOUT_READER", broker.ENV_SOCKET):
        env.pop(key, None)
    return env


def test_the_cli_lists_then_removes(world: World) -> None:
    clone = _broker_clone(world)
    runner = CliRunner()
    shown = runner.invoke(cli.app, ["engine", "prune", "--days", "1"], env=_owner(world))
    assert shown.exit_code == 0 and shown.output.strip() == "engine prune: nothing to remove"  # under a day old
    _age(world, days=3)
    shown = runner.invoke(cli.app, ["engine", "prune", "--days", "1"], env=_owner(world))
    assert shown.exit_code == engine_push.EXIT_ASK and "would remove" in shown.output and clone.is_dir()
    done = runner.invoke(cli.app, ["engine", "prune", "--days", "1", "--yes"], env=_owner(world))
    assert done.exit_code == 0 and "removed 1 clone" in done.output and not clone.exists()


def _age(world: World, **ago: float) -> None:
    """Move every row of the broker's clone log into the past."""
    path = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    rows = _log(world)
    for r in rows:
        r["ts"] = (dt.datetime.fromisoformat(r["ts"].replace("Z", "+00:00")) - dt.timedelta(**ago)).isoformat()
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_a_scheduled_caller_can_never_prune(world: World) -> None:
    _broker_clone(world)
    _age(world, days=30)
    out = CliRunner().invoke(cli.app, ["engine", "prune", "--yes"], env={**_owner(world), "SCOUT_MODE": "dreaming"})
    assert out.exit_code == 4 and (world.home / ".scout-worktrees" / NAME).is_dir()


def test_an_owner_session_that_cant_write_the_brokers_folder_prunes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_env: object) -> None:
        raise engine_push.Refusal(engine_push.CHECK_OWNER, "no", exit_code=engine_push.EXIT_NOT_RUN)

    monkeypatch.setattr(engine_push, "owner_probe", refuse)
    out = CliRunner().invoke(cli.app, ["engine", "prune", "--yes"], env=_owner(world))
    assert out.exit_code == engine_push.EXIT_NOT_RUN and "engine prune not run: no" in out.output


def test_health_counts_clones_from_the_log(world: World) -> None:
    assert health.engine_clone_findings(home=world.home, now=_now()) == []
    _broker_clone(world)
    _broker_clone(world, "other-change")
    (found,) = health.engine_clone_findings(home=world.home, now=_now())
    assert (found.id, found.severity) == ("engine.clones", "note")
    assert found.summary.startswith("Runs' engine clones in ~/.scout-worktrees: 2 clones, about ")
    assert "due to be pruned" not in found.summary
    (later,) = health.engine_clone_findings(home=world.home, now=_now(days=8))
    assert "2 are due to be pruned" in later.summary
    # It reads the log only: a clone removed by hand is still counted until a prune notices.
    shutil.rmtree(world.home / ".scout-worktrees" / NAME)
    assert "2 clones" in health.engine_clone_findings(home=world.home, now=_now())[0].summary


# -- the broker's staging folder -----------------------------------------------------------------------------------


def test_a_stage_folder_a_stopped_broker_left_is_removed(world: World) -> None:
    base = broker.owner_dir(world.env()) / "engine-clone"
    base.mkdir(parents=True, mode=0o700)
    old, new = base / "stage.old", base / "stage.new"
    old.mkdir()
    new.mkdir()
    past = time.time() - engine_clone.STAGE_KEEP_S - 60
    os.utime(old, (past, past))
    assert world.make().exit == 0
    assert sorted(p.name for p in base.iterdir()) == ["stage.new"]


# -- review of #862: N1–N4 and birth time ---------------------------------------------------------------------------


def _deep(top: Path, depth: int) -> None:
    """A chain of ``depth`` folders under ``top``, made by descriptor (its path is longer than PATH_MAX)."""
    fd = os.open(top, os.O_RDONLY)
    for _ in range(depth):
        os.mkdir("d", dir_fd=fd)
        sub = os.open("d", os.O_RDONLY, dir_fd=fd)
        os.close(fd)
        fd = sub
    os.close(fd)


def test_a_tree_thousands_of_folders_deep_is_removed(world: World) -> None:
    clone = _broker_clone(world)
    _deep(clone, 1300)  # what a run can make in its clone's work tree; shutil.rmtree stops at the recursion limit
    worktrees = world.home / ".scout-worktrees"
    leftover = worktrees / f"{engine_prune.TRASH_PREFIX}{NAME}.old"
    leftover.mkdir()
    _deep(leftover, 1300)
    result = _prune(world, now=_now(days=8))
    assert (result.exit, result.removed) == (0, 1), result.lines
    assert list(worktrees.iterdir()) == []


def test_links_a_run_planted_in_its_clone_are_never_followed(world: World, tmp_path: Path) -> None:
    clone = _broker_clone(world)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.md").write_text("keep\n")
    (clone / "to-folder").symlink_to(outside)
    (clone / "to-file").symlink_to(outside / "keep.md")
    os.link(outside / "keep.md", clone / "hard.md")
    assert _prune(world, now=_now(days=8)).removed == 1
    assert (outside / "keep.md").read_text() == "keep\n" and not clone.exists()


def test_a_taken_trash_name_is_retried(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    clone = _broker_clone(world)
    names = iter(["taken", "taken", "free"])
    monkeypatch.setattr(engine_prune.secrets, "token_hex", lambda _n: next(names))
    (world.home / ".scout-worktrees" / f"{engine_prune.TRASH_PREFIX}{NAME}.taken").write_text("x")  # not a folder
    assert _prune(world, now=_now(days=8)).removed == 1
    assert not clone.exists()


def test_a_clone_that_cant_be_moved_aside_is_kept_and_the_others_go(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _broker_clone(world)
    second = _broker_clone(world, "other-change")
    taken = world.home / ".scout-worktrees" / f"{engine_prune.TRASH_PREFIX}{NAME}.same"
    taken.write_text("x")
    monkeypatch.setattr(engine_prune.secrets, "token_hex", lambda _n: "same")
    result = _prune(world, now=_now(days=8))
    assert result.exit == engine_push.EXIT_FAILED and result.removed == 1
    assert any(line.startswith(f"kept ~/.scout-worktrees/{NAME}: it couldn't be pruned") for line in result.lines)
    assert first.is_dir() and not second.exists()
    assert [c.name for c in engine_prune.clones(world.env())] == [NAME]  # still counted: the next prune retries


def test_a_clone_moved_aside_but_not_removed_is_retried(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    clone = _broker_clone(world)
    monkeypatch.setattr(engine_prune, "_remove_tree", lambda _root, _name: False)
    result = _prune(world, now=_now(days=8))
    assert result.exit == engine_push.EXIT_FAILED and "moved ~/.scout-worktrees/" in result.lines[0]
    assert not clone.exists() and engine_prune.clones(world.env())  # aside, still counted
    monkeypatch.undo()
    again = _prune(world, now=_now(days=8))
    assert again.exit == 0 and "already gone" in again.lines[0], again.lines
    assert list((world.home / ".scout-worktrees").iterdir()) == [] and engine_prune.clones(world.env()) == []


def test_a_sweep_that_fails_never_stops_the_prune(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    clone = _broker_clone(world)

    def boom(_fd: int, _root: Path) -> int:
        raise RecursionError

    monkeypatch.setattr(engine_prune, "_sweep", boom)
    result = _prune(world, now=_now(days=8))
    assert result.exit == engine_push.EXIT_FAILED and result.removed == 1 and not clone.exists()
    assert "sweep of earlier leftovers failed (RecursionError)" in result.lines[0]


def test_listing_and_health_check_the_folder_too(world: World) -> None:
    clone = _broker_clone(world)
    shutil.rmtree(clone)
    subprocess.run(["git", "init", "-q", str(clone)], check=True)  # the owner's own folder under the same name
    shown = _prune(world, apply=False, now=_now(days=8))
    assert shown.exit == 0 and shown.lines == [
        f"would keep ~/.scout-worktrees/{NAME}: it isn't the clone the broker made",
        "engine prune: nothing to remove",
    ]
    (found,) = health.engine_clone_findings(home=world.home, now=_now(days=8))
    assert "due to be pruned" not in found.summary
    shutil.rmtree(clone)
    gone = _prune(world, apply=False, now=_now(days=8))
    assert gone.lines[0] == f"~/.scout-worktrees/{NAME} is already gone; a prune stops counting it"


def test_a_listed_clone_without_an_identity_is_said(world: World) -> None:
    _broker_clone(world)
    path = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    rows = _log(world)
    rows[-1]["payload"].pop("ino")
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert _prune(world, apply=False, now=_now(days=8)).lines[0].endswith("the log has no identity for it")


def test_a_clone_whose_run_is_still_open_is_kept(world: World) -> None:
    clone = _broker_clone(world)
    broker.register_run(world.env(), RUN, pid=os.getpid())  # a run that slept past a day: still open, still alive
    assert _prune(world, now=_now(days=8)).removed == 0 and clone.is_dir()
    dead = subprocess.Popen(["/usr/bin/true"])
    dead.wait()
    broker.register_run(world.env(), RUN, pid=dead.pid)  # its broker is gone
    assert _prune(world, now=_now(days=8)).removed == 1


def test_a_closed_run_never_keeps_its_clone(world: World) -> None:
    clone = _broker_clone(world)
    broker.register_run(world.env(), RUN)
    broker.close_run(world.env(), RUN, [])
    assert _prune(world, now=_now(days=8)).removed == 1 and not clone.exists()


@pytest.mark.skipif(not hasattr(os.stat_result, "st_birthtime"), reason="no birth time on this filesystem")
def test_a_git_folder_born_at_another_time_is_not_the_brokers(world: World) -> None:
    clone = _broker_clone(world)
    path = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    rows = _log(world)
    assert rows[-1]["payload"]["born"] == os.lstat(clone / ".git").st_birthtime
    rows[-1]["payload"]["born"] += 1.0
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    result = _prune(world, now=_now(days=8))
    assert result.removed == 0 and "isn't the clone the broker made" in result.lines[0] and clone.is_dir()


def test_a_log_without_a_birth_time_still_matches_by_inode(world: World) -> None:
    clone = _broker_clone(world)
    path = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    rows = _log(world)
    rows[-1]["payload"].pop("born", None)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert _prune(world, now=_now(days=8)).removed == 1 and not clone.exists()


def _rewrite(world: World, **payload: object) -> None:
    """Set (or, with None, drop) fields of the broker log's last row."""
    path = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    rows = _log(world)
    for key, value in payload.items():
        if value is None:
            rows[-1]["payload"].pop(key, None)
        else:
            rows[-1]["payload"][key] = value
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_a_folder_made_again_with_the_removed_ones_inode_is_kept(world: World) -> None:
    # Linux filesystems hand a removed folder's inode straight back: the log's inode, device and birth time are made
    # the re-made .git's own here, on every platform, so only the broker's token can tell the two apart.
    clone = _broker_clone(world)
    shutil.rmtree(clone)
    clone.mkdir()
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    st = os.lstat(clone / ".git")
    born = getattr(st, "st_birthtime", None)
    _rewrite(world, ino=st.st_ino, dev=st.st_dev, born=None if born is None else float(born))
    listed = _prune(world, apply=False, now=_now(days=8))
    assert "isn't the clone the broker made" in listed.lines[0]
    assert "due to be pruned" not in health.engine_clone_findings(home=world.home, now=_now(days=8))[0].summary
    result = _prune(world, now=_now(days=8))
    assert result.removed == 0 and "isn't the clone the broker made" in result.lines[0]
    assert (clone / ".git").is_dir() and engine_prune.clones(world.env()) == []


@pytest.mark.parametrize("kind", ["other", "missing", "link", "folder"])
def test_a_clone_whose_token_isnt_the_logged_one_is_kept(world: World, tmp_path: Path, kind: str) -> None:
    clone = _broker_clone(world)
    mark = clone / ".git" / engine_clone.CLONE_ID_NAME
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(_log(world)[-1]["payload"]["clone_id"] + "\n")
    mark.unlink()
    if kind == "other":
        mark.write_text("0" * 32 + "\n")
    elif kind == "link":
        mark.symlink_to(elsewhere)  # holds the right token, but a link is never read
    elif kind == "folder":
        mark.mkdir()
    result = _prune(world, now=_now(days=8))
    assert result.removed == 0 and "isn't the clone the broker made" in result.lines[0] and clone.is_dir()


def test_a_clone_logged_without_its_token_is_kept(world: World) -> None:
    clone = _broker_clone(world)
    _rewrite(world, clone_id=None)
    result = _prune(world, now=_now(days=8))
    assert "no identity" in result.lines[0] and clone.is_dir()


def test_a_run_cant_write_the_clones_token(world: World) -> None:
    from scout.sandbox import profile

    name = engine_clone.CLONE_ID_NAME
    assert name not in profile.ENGINE_GIT_CARVE_FILES and name not in profile.ENGINE_GIT_CARVE_DIRS
    assert not any(re.fullmatch(rx, name) for rx in profile.ENGINE_GIT_CARVE_REGEXES)
    # Engine push never copies it: a pushed branch is the clone's objects and refs alone.
    assert name not in engine_push._COPY_FILES and name not in engine_push._COPY_TREES
