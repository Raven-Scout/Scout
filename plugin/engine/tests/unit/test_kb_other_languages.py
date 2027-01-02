"""Search, names and links in other languages (:mod:`scout.kb.word_forms`): Czech, German, Russian, Japanese and more.

Every note here is made up.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from scout.first_run.write import _slug_map
from scout.kb import agent_query as aq
from scout.kb import read, word_forms
from scout.kb.backend import FilesBackend
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.wikilinks import norm_target
from scout.scripts.session_context_kb import mentioned_people

TOPICS = "knowledge-base/topics/"
NOTES = {
    "czech": "# Návrh řešení\nPříliš žluťoučký kůň zákazníka.\n",
    "german": "# Größe der Räume\nIn der Straße mit Herrn Müller. Übergabe am 5. März 2026.\n",
    "russian": "# Проект Альфа\nСовещание: отчёт готов, ёлка куплена.\n",
    "japanese": "# 顧客会議\n開発ガイドを更新しました。来年は東京都庁の近くへ。2026年3月5日\n",
    "korean": "# 메모\n다음주 회의에서 논의\n",
    "hindi": "# हिन्दी नोट\nबैठक कल है\n",
    "polish": "# Łódź\nBiuro w Krakowie.\n",
    # Words that hold the pieces an accented word used to be cut into ("en", "ne", "gr", "e").
    "english": "# Then the engine\nWhen ten men went green, seven were seen. Never been there.\n",
}
FOUND = [
    ("řešení", "czech"),
    ("reseni", "czech"),
    ("RESENI", "czech"),
    ("kun", "czech"),
    ("zákazníka", "czech"),
    ("größe", "german"),
    ("grosse", "german"),
    ("groesse", "german"),
    ("STRASSE", "german"),
    ("muller", "german"),
    ("mueller", "german"),
    ("Übergabe März", "german"),
    ("проект", "russian"),
    ("ПРОЕКТ", "russian"),
    ("отчет", "russian"),
    ("ёлка", "russian"),
    ("елка", "russian"),
    ("会議", "japanese"),
    ("東京", "japanese"),
    ("ガイド", "japanese"),
    ("ｶﾞｲﾄﾞ", "japanese"),
    ("来年の会議はいつですか", "japanese"),
    ("3月5日", "japanese"),
    ("회의", "korean"),
    ("हिन्दी", "hindi"),
    ("lodz", "polish"),
]


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    root = tmp_path / "vault"
    _write(root, "scout-config.yaml", "user:\n  name: Alex\n")
    for name, text in NOTES.items():
        _write(root, f"{TOPICS}{name}.md", text)
    return root


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _ranked(vault: Path, asked: str) -> list[str]:
    return [Path(r["path"]).stem for r in FilesBackend(vault, "owner").ranked_search(asked)]


def _scan(vault: Path, asked: str) -> aq._Ranked:
    return aq._from_scan(vault, "owner", asked, "all", None, None)


# ----- search ---------------------------------------------------------------------------


@pytest.mark.parametrize(("asked", "note"), FOUND)
def test_ranked_search_finds_the_note_and_no_other(vault: Path, asked: str, note: str) -> None:
    assert _ranked(vault, asked) == [note]


@pytest.mark.parametrize("rg", [True, False])
@pytest.mark.parametrize(("asked", "note"), FOUND)
def test_the_search_for_other_agents_finds_the_same(
    vault: Path, monkeypatch: pytest.MonkeyPatch, asked: str, note: str, rg: bool
) -> None:
    if rg and read.find_rg() is None:
        pytest.skip("rg isn't installed")
    if not rg:
        monkeypatch.setattr(read, "find_rg", lambda: None)
    out = _scan(vault, asked)
    rel = f"{TOPICS}{note}.md"
    assert out.paths == [rel]
    shown = out.show(rel, NOTES[note])
    assert shown is not None and shown["matched_terms"] and shown["snippets"]


@pytest.mark.parametrize("asked", ["řešení", "ガイド", "회의", "größe", "ёлка"])
def test_a_note_typed_with_each_accent_on_its_own_is_found(vault: Path, asked: str) -> None:
    """As some Mac programs save text, and as a search may come in."""
    _write(vault, f"{TOPICS}apart.md", unicodedata.normalize("NFD", f"# Apart\nx {asked} y\n"))
    for way in (asked, unicodedata.normalize("NFD", asked)):
        assert "apart" in _ranked(vault, way)
        assert f"{TOPICS}apart.md" in _scan(vault, way).paths


def test_two_kana_that_differ_in_voicing_are_two_letters(vault: Path) -> None:
    _write(vault, f"{TOPICS}kite.md", "# x\nカイト\n")
    assert _ranked(vault, "カイト") == ["kite"] and _ranked(vault, "ガイド") == ["japanese"]
    assert _scan(vault, "カイト").paths == [f"{TOPICS}kite.md"]


def test_a_word_with_and_without_accents_counts_once(vault: Path) -> None:
    rows = FilesBackend(vault, "owner")
    assert rows.ranked_search("řešení reseni") == rows.ranked_search("reseni")


def test_a_long_line_is_cut_around_the_word_as_it_is_written(vault: Path) -> None:
    line = "a " * 300 + "nové řešení " + "b " * 300
    _write(vault, f"{TOPICS}long.md", f"# Long\n{line}\n")
    shown = _scan(vault, "reseni").show(f"{TOPICS}long.md", f"# Long\n{line}\n")
    assert shown is not None and "řešení" in shown["snippets"][0]["text"]


def test_only_symbols_is_no_search(vault: Path) -> None:
    assert _ranked(vault, "!!! …") == [] and aq._terms("!!! …") == []


# ----- the words of a text ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Widget-roll out_2026", ["widget", "roll", "out", "2026"]),
        ("Nové řešení", ["nové", "řešení"]),
        ("हिन्दी में", ["हिन्दी", "में"]),
        ("iPhone会議", ["iphone", "会議"]),
        ("2026年3月5日", ["2026年", "3月", "5日"]),
        ("来年の顧客会議", ["来年", "の", "顧客", "客会", "会議"]),
    ],
)
def test_words(text: str, words: list[str]) -> None:
    assert word_forms.words(text) == words


def test_particles_are_searched_for_only_when_there_is_nothing_else() -> None:
    assert word_forms.search_words("来年の会議は") == ["来年", "会議"]
    assert word_forms.search_words("ありがとう") == ["ありがとう"]
    assert word_forms.search_words("x") == ["x"]


@pytest.mark.parametrize(
    "word", ["řešení", "Größe", "Łódź", "ёлка", "ガイド", "ﾃﾞｰﾀ", "회의", "हिन्दी", "İstanbul", "ΟΔΟΣ"]
)
def test_a_words_pattern_finds_every_way_it_is_written(word: str) -> None:
    finds = re.compile(word_forms.pattern(word), re.IGNORECASE)
    for form in ("NFC", "NFD"):
        for written in (word, word.lower(), word_forms.fold(word)):
            assert finds.search(unicodedata.normalize(form, f"x {written} y")), (form, written)


def test_a_pattern_takes_symbols_as_they_are() -> None:
    finds = re.compile(word_forms.pattern("proj-1.2"), re.IGNORECASE)
    assert finds.search("PROJ-1.2") and not finds.search("PROJ-1x2")


# ----- names and links ----------------------------------------------------------------------


def _person(vault: Path, slug: str, name: str) -> None:
    _write(vault, f"knowledge-base/people/{slug}.md", f"---\nname: {name}\ntype: person\n---\n# {name}\n")


@pytest.mark.parametrize(
    ("asked", "name"),
    [("Jiri", "Jiří Novák"), ("jiri novak", "Jiří Novák"), ("Lukasz", "Łukasz Zieliński"), ("田中", "田中 太郎")],
)
def test_a_name_is_found_without_its_accents(vault: Path, asked: str, name: str) -> None:
    _person(vault, "p1", "Jiří Novák")
    _person(vault, "p2", "Łukasz Zieliński")
    _person(vault, "p3", "田中 太郎")
    backend = FilesBackend(vault, "owner")
    top = backend.name_lookup(asked)[0]
    assert (top["name"], top["match_strength"]) == (name, "exact")
    assert [r["name"] for r in backend.resolve(asked)][0] == name
    assert backend.resolve_entity(asked).name == name


def test_the_name_written_the_same_comes_first(vault: Path) -> None:
    _person(vault, "a", "René")
    _person(vault, "b", "Rene")
    backend = FilesBackend(vault, "owner")
    assert [r["name"] for r in backend.name_lookup("Rene")] == ["Rene", "René"]
    assert [r["name"] for r in backend.name_lookup("René")] == ["René", "Rene"]
    assert [r["name"] for r in backend.resolve("René")] == ["René"]


def test_a_japanese_name_is_seen_in_a_sentence() -> None:
    people: dict[str, dict[str, Any]] = {"田中太郎": {}, "Priya Example": {}}
    assert mentioned_people("昨日田中太郎さんと話した", people) == ["田中太郎"]
    assert mentioned_people("with Priya Example.", people) == ["Priya Example"]


def test_link_keys_keep_every_script_apart() -> None:
    assert norm_target("Widget & Plan_2") == "widget-plan-2"
    assert norm_target("Příliš žluťoučký") == "prilis-zlutoucky"
    assert norm_target("План 2026") == "план-2026" != norm_target("Отчёт 2026")
    assert norm_target("顧客 会議") == "顧客-会議"


def test_a_link_goes_to_its_own_note_and_not_to_one_with_the_same_number(vault: Path) -> None:
    _write(vault, f"{TOPICS}отчёт 2026.md", "# Отчёт\n")
    _write(vault, f"{TOPICS}план 2026.md", "# План\n")
    _write(vault, f"{TOPICS}from.md", "# From\n[[Отчет 2026]] и [[Смета 2026]]\n")
    backend = FilesBackend(vault, "owner")
    assert [r["source"] for r in backend.backlinks(f"{TOPICS}отчёт 2026.md")] == [f"{TOPICS}from.md"]
    assert backend.backlinks(f"{TOPICS}план 2026.md") == []


@pytest.mark.parametrize(("name", "link"), [("NFD", "NFC"), ("NFC", "NFD")])
def test_an_agent_sees_links_whichever_way_the_accents_are_stored(vault: Path, name: Any, link: Any) -> None:
    rel = f"{TOPICS}{unicodedata.normalize(name, 'řešení')}.md"
    _write(vault, rel, "# Topic\n")
    _write(vault, f"{TOPICS}from.md", f"# From\n[[{unicodedata.normalize(link, 'řešení')}]]\n")
    links = aq.links(vault, "owner", f"{TOPICS}from.md", 10).results
    assert [Path(r["path"]) for r in links["links_to"]] == [Path(rel)] and links["unresolved"] == []
    back = aq.links(vault, "owner", rel, 10).results
    assert [r["path"] for r in back["linked_from"]] == [f"{TOPICS}from.md"]


def test_a_first_look_names_a_page_by_its_letters() -> None:
    assert _slug_map({"Příprava Größe"}) == {"Příprava Größe": "priprava-grosse"}
