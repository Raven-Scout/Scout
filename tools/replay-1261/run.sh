# run.sh WORK VAULT TRANSCRIPTS PY  (WORK holds main/ and pr/ checkouts)
set -u; W="$1"; V="$2"; T="$3"; PY="$4"; R="$W/replay"; mkdir -p "$R"; chmod 700 "$R"
unset SCOUT_DATA_DIR SCOUT_MODE SCOUT_READER PYTHONPATH; export PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
guard() { if [ "$(uname -s)" != Darwin ]; then "$@"; return; fi
  sandbox-exec -D OK="$R" -p '(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath (param "OK")) (subpath "/dev"))' "$@"; }
if [ "$(uname -s)" = Darwin ]; then rm -f "$W/guard-test"; guard /usr/bin/touch "$W/guard-test" 2>/dev/null; [ ! -e "$W/guard-test" ] || { echo "STOP: guard does not work"; exit 1; }; fi
r() { t="$1"; shift; guard env PYTHONPATH="$W/$t/plugin/engine" "$PY" "$W/replay1261.py" "$@"; }
r main collect --transcripts "$T" --vault "$V" --limit 50 --out "$R/calls.jsonl" || exit 1
r main judge --calls "$R/calls.jsonl" --vault "$V" --tree "$W/main" --out "$R/main.jsonl" & a=$!
r pr judge --calls "$R/calls.jsonl" --vault "$V" --tree "$W/pr" --out "$R/pr.jsonl" & b=$!
wait $a && wait $b || { echo "STOP: a judge failed"; exit 1; }
r pr compare --calls "$R/calls.jsonl" --before "$R/main.jsonl" --after "$R/pr.jsonl" --vault "$V"
r pr kb --calls "$R/calls.jsonl" --vault "$V" --tree "$W/pr"
