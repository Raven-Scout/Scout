- **A mistake in `schedule.yaml` turns Health red** (`engine/scout/health.py`, `engine/scout/schedule.py`). One bad
  line or one bad slot makes the scheduler refuse the whole file, so no scheduled run starts. Health then dropped
  every schedule check, the stalled scheduler's included, and could stay green. A red `schedule.unreadable` finding
  now says what is wrong, and `scoutctl bootstrap doctor` fails on a slot the scheduler refuses, where it checked
  only that the file was YAML.
- **A schedule time without quotes says so.** YAML reads `fires_at_local: 14:30` as the number 870, and the error
  said "'870' is not HH:MM". It now says the time needs quotes.
