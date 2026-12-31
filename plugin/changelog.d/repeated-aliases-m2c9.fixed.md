- **A note whose header repeats YAML aliases many times over no longer stalls Scout** (`engine/scout/kb/{read,note_index}.py`).
  Forty short lines could stand for a trillion values, and writing them to the notes index used up time and memory
  until the command died. Such a header is now read each time instead of being stored.
