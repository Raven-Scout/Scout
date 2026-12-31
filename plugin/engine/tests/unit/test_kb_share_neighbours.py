"""Changing one share leaves every other one as it was: the folders beside the target and the stops Agnes
holds on them (``kb share`` and ``kb unshare``)."""

from __future__ import annotations

from pathlib import Path

from .fake_agnes_shares import FakeAgnes
from .test_kb_share import DESIGN, PLAN, PRIYA, SAM, WIDGET, _note, kb, label, overlay
from .test_kb_share_stops import (  # noqa: F401 - fixtures
    GLOB,
    _only_the_fake,
    agnes,
    shared_with,
    vault,
)

GADGET = "knowledge-base/projects/gadget"


def test_unsharing_a_subfolder_never_takes_on_a_neighbours_people(vault: Path, agnes: FakeAgnes) -> None:  # noqa: F811
    """The exclusion is worked out from the folder that holds the target, not from the first entry in the file: an
    entry for another folder would hand that folder's people the notes being unshared."""
    _note(vault, f"{GADGET}/plan.md", "name: Gadget plan")
    assert kb(vault, "share", GADGET, "--with", "sam@example.com", "--yes").exit_code == 0
    assert kb(vault, "share", WIDGET, "--with", "priya@example.com", "--yes").exit_code == 0
    assert overlay(vault)["federation_defaults"][0]["glob"] == f"{GADGET}/**"
    assert kb(vault, "unshare", f"{WIDGET}/design", "--with", "priya@example.com").exit_code == 0
    assert label(vault, DESIGN)["federation_scope"] == "none"
    assert label(vault, PLAN)["federation_scope"] == [PRIYA]
    assert label(vault, f"{GADGET}/plan.md")["federation_scope"] == [SAM]


def test_an_exclusion_with_nothing_to_exclude_is_tidied_away(vault: Path, agnes: FakeAgnes) -> None:  # noqa: F811
    """Once no later entry shares the notes an exclusion covers, it goes with the unshare; an earlier entry doesn't
    keep it."""
    assert kb(vault, "share", WIDGET, "--with", "priya@example.com", "--yes").exit_code == 0
    assert kb(vault, "unshare", f"{WIDGET}/design").exit_code == 0
    assert kb(vault, "unshare", WIDGET).exit_code == 0
    assert overlay(vault)["federation_defaults"] == []


def test_a_stop_on_another_folder_doesnt_stand_in_for_this_one(vault: Path, agnes: FakeAgnes) -> None:  # noqa: F811
    """Taking a stop on a neighbour for this folder's would leave Agnes serving the notes the owner unshared."""
    shared_with(vault, agnes, "priya@example.com")
    agnes.share(f"{GADGET}/**", "priya@example.com")
    agnes.add_stop(f"{GADGET}/**", None)
    res = kb(vault, "unshare", WIDGET)
    assert res.exit_code == 0, res.output
    assert [c["body"]["glob"] for c in agnes.calls("POST", "/shares/stop")] == [GLOB]
