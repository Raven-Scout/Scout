- **Search by the owner's own agent finds Japanese and Korean words again** (`engine/scout/kb/word_index.py`). A
  Japanese word with a voiced letter (such as ガイド) and most Korean words (such as 회의 in 회의에서) were not found
  when they ran on into other text, and a Japanese or Chinese word was found in at most 50 different phrases. The
  word index rebuilds itself once.
