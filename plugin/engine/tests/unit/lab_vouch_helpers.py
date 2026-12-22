"""Test helper: vouch for a fixture thread's owner comments, as `scoutctl lab comment` would have when the owner
posted them (scout.lab.vouch). Without it the fixture's comments read as unverified: hand-written lines."""

from __future__ import annotations

from pathlib import Path

from scout.lab import vouch
from scout.lab.parser import load_thread


def vouch_owner_comments(vault: Path, slug: str) -> None:
    """Record every top-level comment by an author other than ``scout`` on ``slug``'s front page."""
    thread = load_thread(vault, slug)
    for target, comments in thread.comment_holders():
        for c in comments:
            if not c.is_scout:
                vouch.record(vault, slug, target, c.author, c.stamp or "", c.text)
