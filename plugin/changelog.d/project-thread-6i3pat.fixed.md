- **Search works in languages other than English** (`engine/scout/kb/word_forms.py`, `engine/scout/kb/backend.py`,
  `engine/scout/kb/agent_query.py`). `kb search --ranked` kept only the letters a to z of a search, so it found nothing
  for a Russian or Japanese word, and for "řešení" it ranked notes that hold "en" first. It now takes words in any
  script. Accents no longer matter, there or in the search other agents use: `reseni` finds "řešení", `mueller` and
  `muller` find "Müller", `елка` finds "ёлка". A Japanese or Chinese question is split into words. English searches
  give the same results as before.
- **Names and links in other languages are found** (`engine/scout/kb/ontology.py`, `engine/scout/kb/name_resolution.py`,
  `engine/scout/kb/read.py`, `engine/scout/kb/wikilinks.py`). "Jiri" and "Lukasz" now match "Jiří" and "Łukasz" exactly,
  after a name written the same. A two-letter Japanese or Korean surname finds the person. A link in another script used
  to be compared by its Latin letters and digits only, so a link to "план 2026" could count as one to "отчёт 2026"; each
  now goes to its own note. The note index rebuilds itself once.
