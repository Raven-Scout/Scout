- **`scoutctl github-counts` counts which kinds of GitHub request scheduled runs make** (`engine/scout/github_counts.py`).
  It prints a total for each kind (one pull request, releases, checks and so on) over the last 14 days, or up to 30
  with `--days`. It never prints a repository, a number or a search. The counts come from the runs' own transcripts each
  time you ask, so nothing is stored. The totals are a minimum: a request made inside a script isn't counted.
