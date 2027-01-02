- **Search by the owner's own agent finds a word however its accents are typed** (`engine/scout/kb/word_index.py`).
  `strasse` finds "Straße", `mueller` finds "Müller" and `елка` finds "ёлка", as in `kb search --ranked`. The word index
  rebuilds itself once.
