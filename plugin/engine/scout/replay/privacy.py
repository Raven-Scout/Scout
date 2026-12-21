"""What a replay may show. A replay is made to be shared, so it is held to the rules of a shared surface.

Everything a replay prints from the vault passes one :class:`Gate`:

- **A file** is shown only if the owner's policy lets it leave the vault (``visible_to(…, "elsewhere")``) both as
  the run committed it and as it is now. A file that is gone, was moved, is reached through a link or changed its
  name's case since counts as private: nobody can say any more that it may be shown.
- **A line** is shown only if every note it links to may be shown, it names no private note (the engine's own
  outbound check), and it holds nothing that looks like a credential. Home folders are masked.

It fails closed: a policy or a record of shared notes that can't be read stops the replay. It can't see a
paraphrase, so the command still asks the owner to read a replay before sharing it. It never writes to the vault.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import unquote

from scout import paths
from scout.custom_connectors import CREDENTIAL_RE
from scout.kb import outbound, privacy
from scout.kb.read import all_labels
from scout.kb.reader import ELSEWHERE_READER
from scout.kb.shared_reads import SharedReadsUnreadable
from scout.redact import redact_secrets
from scout.replay import vault_diff

_POLICY_UNREADABLE = frozenset({"privacy-overlay-unreadable", "privacy-overlay-invalid"})
_URL = re.compile(r"https?://\S+")
_WIKILINK = re.compile(r"\[\[([^\[\]\n]*)\]\]")
_MD_PATH = re.compile(r"[^\s()\[\]<>|\"'`]+\.md\b", re.IGNORECASE)
_VAULT_PATH = re.compile(r"\b(?:knowledge[-_]base|action-items)/[^\s()\[\]<>|\"'`]+", re.IGNORECASE)
_PERSONAL = re.compile(r"(?<![\w-])personal/", re.IGNORECASE)
_HOME = re.compile(r"(?:/Users|/home|[A-Za-z]:\\Users)[/\\][^/\\\s]+")
_CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|\bAIza[A-Za-z0-9_-]{30,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{16,}"
    r"|\bglpat-[A-Za-z0-9_-]{16,}"
    r"|\b[rs]k_(?:live|test)_[A-Za-z0-9]{12,}"
    r"|\bxapp-[A-Za-z0-9-]{10,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|://[^/\s:@]+:[^/\s@]+@"
    r"|(?i:\b(?:pass(?:word|wd|code|phrase)|secret|api[ _-]?key|(?:access|auth|bearer|refresh|api)[ _-]?token|token"
    r"|client[ _-]?secret|private[ _-]?key|pin)\b[\"'`*]*\s*(?:[:=]|\bis\b)\s*[\"'`*]*\S)"
)
# A long run of letters and digits mixed: a key in a format not listed above. (A git SHA is one too; a line that
# quotes a whole one is dropped with it.)
_OPAQUE = re.compile(r"(?<![\w-])(?=[A-Za-z_-]*\d)(?=[\d_-]*[A-Za-z])[A-Za-z0-9_-]{32,}(?![\w-])")


class ReplayRefused(LookupError):
    """The replay can't tell what may be shown, so it shows nothing."""


def _norm(name: str) -> str:
    return unicodedata.normalize("NFC", name).strip().strip("/").casefold()


def _stem(rel: str) -> str:
    return rel[:-3] if rel.lower().endswith(".md") else rel


def has_credential(text: str) -> bool:
    return bool(
        redact_secrets(text) != text
        or CREDENTIAL_RE.search(text)
        or _CREDENTIAL.search(text)
        or _OPAQUE.search(_URL.sub(" ", text))
    )


def mask_home(text: str) -> str:
    """``/Users/<name>/x`` → ``~/x``: a home folder names its owner."""
    return _HOME.sub("~", text)


class Gate:
    """Built once per replay with :meth:`open`; answers per file and per line."""

    def __init__(
        self, vault: Path, policy: privacy.Policy, terms: outbound.PrivateTerms, names: dict[str, list[str]]
    ) -> None:
        self.left_out = False  # scout.replay.vault_diff sets it when it leaves out something the run did
        self._vault = vault
        self._policy = policy
        self._terms = terms
        self._names = names  # every way a link may spell a file, normalised → the files it could mean
        self._now: dict[str, bool] = {}
        self._then: dict[tuple[str, str], bool] = {}

    @classmethod
    def open(cls, vault: Path, revs: Iterable[str] = ()) -> Gate:
        """The gate for ``vault``. ``revs`` are the commits being replayed: private notes that were in them and
        are gone since still name something private."""
        root = vault.resolve()
        revs = list(revs)
        config = paths.config_path(root)
        if config.is_symlink() and not config.exists():
            raise ReplayRefused("scout-config.yaml is a link that leads nowhere, so nobody can tell what may be shown")
        policy = privacy.load_policy(root)
        if _POLICY_UNREADABLE & set(policy.warnings):
            raise ReplayRefused(
                "the privacy settings in scout-config.yaml can't be read, so nothing can be replayed; "
                "`scoutctl kb classify` shows what is wrong"
            )
        labels = all_labels(root, policy, persist=False)
        hidden: list[outbound.PrivateNote] = []
        for rel, label in labels.items():
            if label.visibility == "private" or (rel.endswith(".md") and not cls._shown(label)):
                hidden.append(outbound.note_from_text(rel, privacy.read_head(root / rel)[0]))
        for rel, head in _gone(root, revs, set(labels)):
            if not cls._shown_as(root, rel, head, policy):
                hidden.append(outbound.note_from_text(rel, head))
        try:
            terms = outbound.with_shared(outbound.terms_of(hidden), root)
        except SharedReadsUnreadable as exc:
            raise ReplayRefused(str(exc)) from exc
        names: dict[str, list[str]] = {}
        for rel in labels:
            parts = _stem(rel).split("/")
            for i in range(len(parts)):
                names.setdefault(_norm("/".join(parts[i:])), []).append(rel)
        return cls(root, policy, terms, names)

    @staticmethod
    def _shown(label: privacy.Label) -> bool:
        return privacy.visible_to(label, ELSEWHERE_READER)

    @classmethod
    def _shown_as(cls, vault: Path, rel: str, head: str | None, policy: privacy.Policy) -> bool:
        """May a committed file with this text be shown, both under the name it was committed with and as the disk
        spells that name now? Folder rules match by case, and a folder's case may have changed."""
        real = _on_disk(vault, rel)
        return real is not None and all(cls._shown(privacy.classify(name, head, policy)) for name in {rel, real})

    def _shown_now(self, rel: str) -> bool:
        if rel not in self._now:
            self._now[rel] = (
                (self._vault / rel).is_file()
                and _on_disk(self._vault, rel) == rel
                and self._shown(privacy.label_file(self._vault, rel, self._policy))
            )
        return self._now[rel]

    def file_ok(self, rel: str, rev: str) -> bool:
        """May the file be shown, as it was at ``rev`` and as it is now?"""
        key = (rel, rev)
        if key not in self._then:
            head = _head_at(self._vault, rev, rel)
            self._then[key] = head is not None and self._shown_as(
                self._vault, rel, head if rel.lower().endswith(".md") else None, self._policy
            )
        return self._then[key] and self._shown_now(rel)

    def _link_ok(self, target: str) -> bool:
        name = _norm(_stem(target.split("|", 1)[0].rstrip("\\").split("#", 1)[0].strip()))
        while name.startswith(("./", "../")):
            name = name.split("/", 1)[1]
        if not name:
            return True  # a heading in the same note
        found = self._names.get(name.replace("knowledge_base/", "knowledge-base/", 1), [])
        return bool(found) and all(self._shown_now(rel) for rel in found)

    def text_ok(self, text: str) -> bool:
        """May this line be shown? Give it as written: markup and links are what most of the check reads."""
        for form in {text, unquote(text)}:
            if has_credential(form):
                return False
            if not all(self._link_ok(t) for t in _WIKILINK.findall(form)):
                return False
            plain = _WIKILINK.sub(" ", _URL.sub(" ", form))
            if _PERSONAL.search(plain):
                return False
            named = _MD_PATH.findall(plain) + [p.rstrip(".,;:") for p in _VAULT_PATH.findall(plain)]
            if not all(self._link_ok(p) for p in named):
                return False
        return not outbound.find_mentions(text, self._terms, allow_markers=False)


def _on_disk(vault: Path, rel: str) -> str | None:
    """The file's own path in the vault, links followed and spelled as on disk; None when it leads out of the vault."""
    try:
        return privacy.normalize_rel(vault, rel)
    except (ValueError, OSError, RuntimeError):  # RuntimeError: a link that loops
        return None


def _head_at(vault: Path, rev: str, rel: str) -> str | None:
    """The file's leading text at ``rev`` (the classifier's view of it), or None when it wasn't there."""
    text = vault_diff.texts_at(vault, rev, [rel]).get(rel)
    return None if text is None else privacy.decode_head(text.encode("utf-8", "replace"))


def _gone(vault: Path, revs: Iterable[str], present: set[str]) -> list[tuple[str, str | None]]:
    """(file, its text then) for each note a replayed commit held that the vault no longer has."""
    out: dict[str, str | None] = {}
    for rev in revs:
        held = vault_diff.files_at(vault, rev, "knowledge-base")
        gone = [rel for rel in held if rel.lower().endswith(".md") and rel not in present and rel not in out]
        texts = vault_diff.texts_at(vault, rev, gone)
        out |= {rel: privacy.decode_head(texts[rel].encode("utf-8", "replace")) for rel in gone}
    return list(out.items())
