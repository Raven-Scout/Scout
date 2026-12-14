"""Run the pre-shim vault parser (``tests/fixtures/vault-parser-pre-shim.py.txt``) in the engine's walk order.

The engine walks a KB's notes sorted by path (:mod:`scout.kb.file_walk`); the
pre-shim parser walked them in ``Path.rglob``'s order, which is the disk's.
The parity tests compare ordered output (relationships, query rows,
traversals), so the reference runs with ``rglob`` sorted the same way: the
order compared is the walk's, not the disk's. The parser file itself stays
byte for byte as it was.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

_RGLOB = Path.rglob


def _sorted_rglob(path: Path, pattern: str) -> Iterator[Path]:
    return iter(sorted(_RGLOB(path, pattern), key=lambda p: p.parts))


def sorted_rglob() -> contextlib.AbstractContextManager[object]:
    """In-process: ``Path.rglob`` sorted by path parts while the context is open."""
    return mock.patch.object(Path, "rglob", _sorted_rglob)


# Out of process: ``[sys.executable, "-c", SORTED_RGLOB_RUNNER, <parser file>, *args]`` runs the parser's CLI.
SORTED_RGLOB_RUNNER = (
    "import pathlib, runpy, sys\n"
    "_rglob = pathlib.Path.rglob\n"
    "pathlib.Path.rglob = lambda self, pattern: iter(sorted(_rglob(self, pattern), key=lambda p: p.parts))\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)
