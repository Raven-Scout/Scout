"""``docs/reference/cli/`` matches the scoutctl command tree (#1133)."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
import typer.main

from scout.scripts import cli_reference as ref


def _pages() -> dict[str, str]:
    app = typer.Typer()
    group = typer.Typer(help="Work with things.")
    app.add_typer(group, name="thing")

    @app.command()
    def alone() -> None:
        """Runs on its own."""

    @group.command("show")
    def show(
        name: str = typer.Argument(..., help="Its name | or id."),
        since: str = typer.Option("7d", "--since", help="How far back."),
        secret: bool = typer.Option(False, "--secret", hidden=True, help="Not shown."),
    ) -> None:
        """Show <name>, or `<id>`."""

    @group.command("internal", hidden=True)
    def internal() -> None:
        """Not shown."""

    return ref.render(typer.main.get_command(app))


def test_the_reference_pages_are_up_to_date() -> None:
    stale = ref.out_of_date(ref.PAGES, ref.render())
    assert not stale, (
        f"docs/reference/cli/ is out of date ({', '.join(stale)}): run `python -m scout.scripts.cli_reference` "
        "from plugin/engine and commit the result"
    )


def test_each_group_gets_a_page_and_the_index_links_them() -> None:
    pages = _pages()
    assert set(pages) == {"README.md", "top-level.md", "thing.md"}
    assert "| [Top-level commands](top-level.md) | `alone` |" in pages["README.md"]
    assert "| [`scoutctl thing`](thing.md) | Work with things. |" in pages["README.md"]


def test_a_command_lists_its_arguments_and_options() -> None:
    pages = _pages()
    assert "\n## `scoutctl alone`\n\nRuns on its own." in pages["top-level.md"]
    page = pages["thing.md"]
    assert page.startswith("# scoutctl thing\n")
    assert "\nWork with things.\n\n## `scoutctl thing show`" in page
    assert "scoutctl thing show [OPTIONS] NAME\n" in page
    assert "| `--since` | " in page and "| `7d` | How far back. |" in page


def test_lazily_added_groups_get_a_page() -> None:
    pages = ref.render()
    assert "lab.md" in pages
    assert "replay.md" in pages


def test_a_custom_metavar_is_written_as_it_is() -> None:
    app = typer.Typer()

    @app.command()
    def via(flags: str = typer.Argument("", metavar="[--and X]...", help="Filters.")) -> None:
        """Walk."""

    @app.command()
    def other() -> None:
        """Other."""

    page = ref.render(typer.main.get_command(app))["top-level.md"]
    assert "scoutctl via [--and X]...\n" in page
    assert "| `[--and X]...` |" in page


def test_an_indented_block_keeps_its_layout() -> None:
    assert ref._text("Walk.\n\n\b\n    a <x>\n    b\n\nDone.") == "Walk.\n\n```\n    a <x>\n    b\n```\n\nDone."


def test_hidden_commands_and_options_are_left_out() -> None:
    page = "".join(_pages().values())
    assert "internal" not in page
    assert "--secret" not in page


def test_help_text_survives_markdown() -> None:
    page = _pages()["thing.md"]
    assert "Show &lt;name>, or `<id>`." in page
    assert "Its name \\| or id." in page


def test_check_fails_on_a_stale_page(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pages = tmp_path / "cli"
    args = ["--dir", str(pages)]
    assert ref.main(["--check", *args]) == 1
    assert "python -m scout.scripts.cli_reference" in capsys.readouterr().err
    assert ref.main(args) == 0
    assert ref.main(["--check", *args]) == 0


def test_a_removed_groups_page_is_stale_and_gets_deleted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["--dir", str(tmp_path)]
    assert ref.main(args) == 0
    (tmp_path / "gone.md").write_text("old", encoding="utf-8")
    assert ref.main(["--check", *args]) == 1
    assert "gone.md" in capsys.readouterr().err
    assert ref.main(args) == 0
    assert not (tmp_path / "gone.md").exists()
