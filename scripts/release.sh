#!/usr/bin/env bash
# Release Scout: one version, one tag, one GitHub release.
# Spec: docs/superpowers/specs/2026-10-05-unified-release-design.md
#
#   scripts/release.sh prepare [patch|minor|major|X.Y.Z]  # bump everything on release/vX.Y.Z, open the release PR;
#                                                        # the changelog.d/ fragments become the [X.Y.Z] sections
#   scripts/release.sh finalize vX.Y.Z                    # after the PR merges: build, sign, notarize, publish
#   scripts/release.sh rc vX.Y.Z-rc.N                     # release candidate from HEAD: a pre-release, never Latest
#
# finalize and rc first require CI to have passed on the exact commit they publish (#920): every workflow in
# REQUIRED_CI must have passed on it, judged by its jobs: the aggregate job named like the workflow (the check
# the merge ruleset requires) and every other job but the advisory ones release_ci.py's ADVISORY_JOBS names,
# such as app-ci's Xcode 27 leg. They wait while one of those is still queued or running (up to
# SCOUT_RELEASE_CI_TIMEOUT), and refuse when one failed, never ran to the end, or GitHub can't be asked. For
# tests that ran and failed in a way known to be flaky, add --allow-failed-ci "<reason>": the reason is
# printed and goes into the release notes. It never covers a run still in progress, cancelled or never
# started, or a lookup that failed.
#
# LIVE: finalize and rc sign with the Developer ID, submit to Apple and publish to GitHub.
# Agents never run them for real unless Jordan asks for that specific run.
#
# Environment:
#   SKIP_RELEASE=1     prepare: commit locally, no push, no PR. finalize/rc: stop before publishing; rc may then
#                      run on the local, unpushed release branch.
#   SKIP_NOTARIZE=1    finalize/rc: sign and package, but skip Apple's notary service.
#   SCOUT_SIGN_IDENTITY (default "Developer ID Application"), SCOUT_NOTARY_PROFILE (default "scout-notary")
#   SCOUT_NOTARY_KEYCHAIN  path of a file-based keychain holding the notary profile, passed to notarytool as
#                      --keychain. Unset: notarytool searches the default keychains, including the
#                      data-protection keychain, which macOS can't read while the screen is locked. Store the
#                      profile with `xcrun notarytool store-credentials <profile> --keychain <path>` and point
#                      this at the same path (e.g. ~/Library/Keychains/login.keychain-db) to notarize unattended.
#   SCOUT_PY           Python with the engine importable (default: the dev venv plugin/engine/.venv/bin/python,
#                      then plugin/.venv/bin/python). prepare's lint uses the ruff and mypy beside it.
#   SCOUT_RELEASE_CI_TIMEOUT   finalize/rc: seconds to wait for CI to finish on the commit (default 3600)
#   SCOUT_RELEASE_CI_INTERVAL  finalize/rc: seconds between looks at CI (default 60)
#   SCOUT_REPO_SLUG    tests only: skip deriving owner/repo from origin
#   SCOUT_RELEASE_SKIP_LINT=1  tests only: skip ruff/mypy/shellcheck in prepare
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXPECTED_SLUG="Raven-Scout/Scout"
# The branch marketplace installs read (#362): .claude-plugin/marketplace.json pins the plugin to it with a
# git-subdir `ref`. finalize fast-forwards it to the release commit after publishing; nothing else moves it.
STABLE_BRANCH="stable"
DEV_VENV_CMD="(cd plugin/engine && uv venv --python 3.12 && uv pip install -e '.[dev]')"
# The workflows (their `name:`) that must have passed on the commit finalize or rc publishes (#920). These are
# every workflow that tests or checks the code on a push to main; a release commit changes
# plugin/.claude-plugin/plugin.json, which all four's push `paths:` include, so its push runs every one of them.
# They are also the checks a pull request runs, which is what an rc's commit (the release PR's head) has. Only
# runs of the matching event count: push for a release, pull_request for an rc. A run is judged by its jobs, not
# its conclusion, so a failed advisory job (ADVISORY_JOBS in scout/scripts/release_ci.py) doesn't refuse it.
# Not here: e2e-self-update (runs on release branches, but "not a gate"), workflow-lint (only on workflow
# changes), and the rerun-unacquired / directory-branch / agnes-plugin helpers, which test nothing.
REQUIRED_CI=(plugin-test contract plugin-lint app-ci)
# Set by parse_publish_args: --allow-failed-ci's reason ("" without one).
CI_OVERRIDE=""

die() { echo "error: $*" >&2; exit 1; }
vers() { "$PY" -m scout.scripts.versioning --repo-root "$REPO_ROOT" "$@"; }

# SCOUT_PY if set, else the dev venv (it has the lint tools), else the plugin's runtime venv.
resolve_py() {
  local candidate
  if [ -n "${SCOUT_PY:-}" ]; then
    [ -x "$SCOUT_PY" ] || die "SCOUT_PY=$SCOUT_PY is not an executable Python"
    echo "$SCOUT_PY"
    return 0
  fi
  for candidate in "$REPO_ROOT/plugin/engine/.venv/bin/python" "$REPO_ROOT/plugin/.venv/bin/python"; do
    if [ -x "$candidate" ]; then
      echo "$candidate"
      return 0
    fi
  done
  die "no Python at $REPO_ROOT/plugin/engine/.venv/bin/python or $REPO_ROOT/plugin/.venv/bin/python." \
    "Build the dev venv: $DEV_VENV_CMD"
}

# prepare's fast local checks, with the tools beside $PY. They don't depend on the bump, so they run on main.
run_lint() {
  local bin tool
  bin="$(dirname "$PY")"
  for tool in ruff mypy; do
    [ -x "$bin/$tool" ] || die "no $tool at $bin/$tool; prepare's lint needs the dev venv: $DEV_VENV_CMD"
  done
  ( cd "$REPO_ROOT/plugin/engine" && "$bin/ruff" check scout tests && "$bin/ruff" format --check scout tests \
      && "$bin/mypy" scout )
  shellcheck -S error "$REPO_ROOT/scripts/release.sh"
}

repo_slug() {
  if [ -n "${SCOUT_REPO_SLUG:-}" ]; then echo "$SCOUT_REPO_SLUG"; return 0; fi
  local url
  url="$(git -C "$REPO_ROOT" config --get remote.origin.url || true)"
  case "$url" in
    https://github.com/*) url="${url#https://github.com/}" ;;
    git@github.com:*) url="${url#git@github.com:}" ;;
    *) echo "${url:-<no origin>}"; return 0 ;;
  esac
  echo "${url%.git}"
}

# Prints the slug; dies unless it is Raven-Scout/Scout (case-insensitive) or SCOUT_REPO_SLUG is set.
require_slug() {
  local slug lower expected
  slug="$(repo_slug)"
  lower="$(printf '%s' "$slug" | tr '[:upper:]' '[:lower:]')"
  expected="$(printf '%s' "$EXPECTED_SLUG" | tr '[:upper:]' '[:lower:]')"
  if [ -z "${SCOUT_REPO_SLUG:-}" ] && [ "$lower" != "$expected" ]; then
    die "origin is $slug, not $EXPECTED_SLUG. Run this from a clone of $EXPECTED_SLUG."
  fi
  echo "$slug"
}

require_clean_synced_main() {
  [ "$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD)" = main ] || die "run from main"
  [ -z "$(git -C "$REPO_ROOT" status --porcelain)" ] || die "working tree not clean"
  git -C "$REPO_ROOT" fetch -q origin
  [ "$(git -C "$REPO_ROOT" rev-parse HEAD)" = "$(git -C "$REPO_ROOT" rev-parse origin/main)" ] \
    || die "local main is not in sync with origin/main"
}

# eval_reminder PREV_TAG: print the pre-release eval step (eval-harness spec §9). Print only, never refuse:
# callers run it as `eval_reminder … || true`. Result dirs are named <scenario>-<arm>-<YYYYMMDD-HHMMSS>-<rep>.
eval_reminder() {
  local prev_tag="$1" newest="" d stamp when n verb
  for d in "$REPO_ROOT"/.eval-results/*/; do
    stamp="$(basename "$d" | sed -nE 's/.*-([0-9]{8}-[0-9]{6})-[0-9]+$/\1/p')"
    [ -z "$stamp" ] || [[ "$stamp" < "$newest" ]] || newest="$stamp"
  done
  verb="run <scenarios>"
  if [ -n "$prev_tag" ] && ! git -C "$REPO_ROOT" diff --quiet "$prev_tag" HEAD -- plugin/phases; then
    verb="compare <scenarios> --base $prev_tag"
  fi
  if [ -z "$newest" ]; then
    echo "→ Eval (a local step, not a gate): no local eval result yet."
  else
    when="${newest:0:4}-${newest:4:2}-${newest:6:2} ${newest:9:2}:${newest:11:2}"
    n="$(git -C "$REPO_ROOT" rev-list --count --since="$when:${newest:13:2}" HEAD -- plugin/phases)"
    if [ "$n" = 0 ]; then
      echo "→ Eval (a local step, not a gate): newest local eval result $when; plugin/phases unchanged since it."
    else
      echo "→ Eval (a local step, not a gate): newest local eval result $when;" \
        "plugin/phases changed since it ($n commit$([ "$n" = 1 ] || echo s))."
    fi
  fi
  echo "  Before merging the release PR, on your own Claude login (Sonnet, no API key):"
  echo "    plugin/scripts/eval.sh $verb    (scenarios: ls plugin/engine/tests/eval/scenarios)"
  echo "  then paste the summary it prints into the release PR."
}

# kb_gate_reminder RELEASE_BRANCH: print the KB-writing gate step. It IS a release gate, but one the
# maintainer runs: it starts a model session on their own Claude login, so neither this script nor CI
# can run or check it. Print only; callers run it as `kb_gate_reminder … || true`. Its result dirs are
# kb-front-page-kb-gate-<YYYYMMDD-HHMMSS>-1/, each with a kb-gate-report.json naming the commit it ran.
# prepare makes the release commit just before this, so the newest result can never be this
# release's run: it is shown with its commit and labelled as such, never as clearance.
kb_gate_reminder() {
  local release_branch="$1" newest="" verdict="" commit="" ran_on="" d stamp report
  for d in "$REPO_ROOT"/.eval-results/*-kb-gate-*/; do
    report="$d/kb-gate-report.json"
    [ -f "$report" ] || continue
    stamp="$(basename "$d" | sed -nE 's/.*-([0-9]{8}-[0-9]{6})-[0-9]+$/\1/p')"
    [ -z "$stamp" ] || [[ "$stamp" < "$newest" ]] || {
      newest="$stamp"
      verdict="$(sed -nE 's/^  "verdict": "([a-z]+)",?$/\1/p' "$report")"
      commit="$(sed -nE 's/^ *"commit": "([0-9a-f]{7,40})",?$/\1/p' "$report" | head -n 1)"
      ran_on="$(sed -nE 's/^ *"branch": "([^"]+)",?$/\1/p' "$report" | head -n 1)"
    }
  done
  if [ -z "$newest" ]; then
    echo "→ KB-writing gate (a release gate, run locally): no local result yet."
  else
    echo "→ KB-writing gate (a release gate, run locally): newest local result" \
      "${newest:0:4}-${newest:4:2}-${newest:6:2} ${newest:9:2}:${newest:11:2}, ${verdict:-unreadable}," \
      "on ${ran_on:-an unknown branch} @ ${commit:-no recorded commit}."
    echo "  That is NOT a run of this release: its commit was made just now, after that result."
  fi
  echo "  On ${release_branch}, before merging the release PR (1 session on your Claude login, no API key):"
  echo "    plugin/scripts/eval.sh kb-gate"
  echo "  Merge only on \"verdict\": \"pass\" (exit 0) from a report whose commit is ${release_branch}'s head,"
  echo "  with that JSON report pasted into the release PR. \"void\" (exit 3) is no verdict: the session"
  echo "  did nothing (its \"void\" lists the denied calls), so rerun it; \"fail\" (exit 1) blocks the release."
}

cmd_prepare() {
  local level="${1:-}" slug prev app_prev since app_since new branch rel today notes body t frag_dir
  slug="$(require_slug)"
  require_clean_synced_main
  vers check >/dev/null || die "versions drift across the manifests; run: versioning check"
  # Each artifact's own previous release: plugin/v0.15.0 shipped without the app (last: app/v0.14.0).
  prev="$(vers previous-release --for plugin)"
  app_prev="$(vers previous-release --for app)"
  [ "${app_prev%% *}" != "${prev%% *}" ] || app_prev=""
  if [ -z "$level" ]; then
    since=""
    app_since=""
    [ -z "$prev" ] || since="${prev#* }"
    [ -z "$app_prev" ] || app_since="${app_prev#* }"
    # shellcheck disable=SC2086
    level="$(vers recommend ${since:+--since "$since"} ${app_since:+--app-since "$app_since"})"
    echo "→ $level (feat→minor, else→patch) since ${prev%% *}${app_prev:+ (app: since ${app_prev%% *})}"
  fi
  new="$(vers next "$level")"
  branch="release/v$new"
  for t in "v$new" "app/v$new" "plugin/v$new"; do
    ! git -C "$REPO_ROOT" rev-parse -q --verify "refs/tags/$t" >/dev/null || die "tag $t already exists"
  done
  if git -C "$REPO_ROOT" rev-parse -q --verify "refs/heads/$branch" >/dev/null \
    || [ -n "$(git -C "$REPO_ROOT" ls-remote --heads origin "refs/heads/$branch")" ]; then
    die "$branch already exists (locally or on origin). Delete it or finish that release first."
  fi
  for rel in plugin/CHANGELOG.md apps/macos/CHANGELOG.md; do
    if grep -q "^## \[$new\]" "$REPO_ROOT/$rel"; then die "$rel already has a [$new] section"; fi
  done
  # Every changelog.d/ fragment must parse, and no [Unreleased] heading may be back, before anything
  # changes; promote writes the fragments into [$new].
  "$PY" -m scout.scripts.changelog --repo-root "$REPO_ROOT" check >/dev/null \
    || die "the changelog check failed (above); fix it on main first"
  [ "${SCOUT_RELEASE_SKIP_LINT:-0}" = 1 ] || run_lint
  git -C "$REPO_ROOT" checkout -q -b "$branch"
  vers set "$new" >/dev/null
  today="$(date '+%Y-%m-%d')"
  vers promote "$new" "$today"
  [ "$(vers check)" = "$new" ] || die "versioning check does not report $new after set"
  git -C "$REPO_ROOT" add .claude-plugin/marketplace.json plugin/.claude-plugin/marketplace.json \
    plugin/.claude-plugin/plugin.json \
    plugin/engine/pyproject.toml plugin/engine/scout/__init__.py \
    apps/macos/Scout.xcodeproj/project.pbxproj plugin/CHANGELOG.md apps/macos/CHANGELOG.md
  # promote deleted the fragments it assembled; the release commit deletes them too.
  for frag_dir in plugin/changelog.d apps/macos/changelog.d; do
    [ -z "$(git -C "$REPO_ROOT" ls-files -- "$frag_dir")" ] || git -C "$REPO_ROOT" add -A -- "$frag_dir"
  done
  git -C "$REPO_ROOT" commit -q -m "release: v$new"
  mkdir -p "$REPO_ROOT/.release"
  notes="$REPO_ROOT/.release/notes-v$new.md"
  "$PY" -m scout.scripts.release_notes --repo-root "$REPO_ROOT" "$new" --repo "$slug" --out "$notes" \
    ${prev:+--prev "${prev%% *}"} ${app_prev:+--app-prev "${app_prev%% *}"}
  eval_reminder "${prev%% *}" || true
  kb_gate_reminder "$branch" || true
  echo "→ Headless self-update rehearsal (not a gate): the previous release updating itself to this one,"
  echo "  in a throwaway Linux container. The e2e-self-update workflow runs it when $branch is pushed; by hand:"
  echo "    scripts/e2e/self-update/run.sh --from ${prev%% *} --to $branch"
  if [ "${SKIP_RELEASE:-0}" = 1 ]; then
    echo "→ SKIP_RELEASE=1: committed 'release: v$new' on $branch locally. Not pushing, no PR."
    echo "→ Release notes: $notes"
    return 0
  fi
  body="$REPO_ROOT/.release/pr-body-v$new.md"
  {
    printf '%s\n\n%s\n\n---\n\n' "Release prep for Scout v$new. Once the four required checks pass, merge it with \
**Create a merge commit** (not squash), so the final build's number is above every release candidate's. \
Then run \`scripts/release.sh finalize v$new\`: it waits for CI on the merge commit and publishes only \
once every required workflow has passed there." \
      "- [ ] KB-writing gate (local, **a release gate**): \`plugin/scripts/eval.sh kb-gate\` passed (exit 0) \
on this branch, on my own Claude login, and I pasted its JSON report here. A fail blocks the merge.
- [ ] Eval (local, not a gate): ran \`plugin/scripts/eval.sh\` on my own Claude login \
(\`compare --base <last tag>\` if \`plugin/phases/\` changed) and pasted its summary here, or said why not.
- [ ] Headless self-update rehearsal (not a gate): this PR's \`e2e\` check (the e2e-self-update workflow, which \
starts by itself; by hand: \`scripts/e2e/self-update/run.sh --from ${prev%% *} --to $branch\`) passed, or I said why not."
    cat "$notes"
  } >"$body"
  git -C "$REPO_ROOT" push -q -u origin "$branch"
  gh pr create --repo "$slug" --base main --head "$branch" --title "release: v$new" --body-file "$body"
  echo "→ Release PR opened. After it merges with a merge commit: scripts/release.sh finalize v$new"
}

check_bundled_engine() {
  local app="$1" v="$2" kind="$3" wt="$4" pin got
  pin="$app/Contents/Resources/engine-release.json"
  if [ ! -f "$pin" ]; then
    # A commit that ships Part C's bundler (#319) always bundles the engine, so a missing pin there is a broken
    # build, whatever is being cut. Only an older commit, without the bundler, may skip it for a dry run or an rc.
    if [ -e "$wt/apps/macos/scripts/bundle-engine.sh" ]; then
      die "Scout.app has no bundled engine (Contents/Resources/engine-release.json), although this commit ships" \
        "apps/macos/scripts/bundle-engine.sh: its Bundle Engine build phase did not run (see $wt/xcodebuild.log)"
    fi
    if [ "${SKIP_RELEASE:-0}" = 1 ] || [ "$kind" = rc ]; then
      echo "⚠ no bundled engine in Scout.app (Contents/Resources/engine-release.json): fine for a dry run or an rc"
      return 0
    fi
    die "Scout.app has no bundled engine (Contents/Resources/engine-release.json). A release needs Part C's bundling."
  fi
  got="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$pin")"
  [ "$got" = "$v" ] || die "bundled engine is $got, the app is $v"
}

# parse_publish_args ARGS...: finalize's and rc's `TAG [--allow-failed-ci REASON]`. Sets TAG_ARG and CI_OVERRIDE.
parse_publish_args() {
  local given=0
  TAG_ARG=""
  CI_OVERRIDE=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --allow-failed-ci)
        [ $# -ge 2 ] || die "--allow-failed-ci needs a reason: --allow-failed-ci \"<why the failure is safe to ship>\""
        CI_OVERRIDE="$2"; given=1; shift 2 ;;
      --allow-failed-ci=*) CI_OVERRIDE="${1#*=}"; given=1; shift ;;
      -*) die "unknown option '$1'" ;;
      *) [ -z "$TAG_ARG" ] || die "one tag only, got '$TAG_ARG' and '$1'"; TAG_ARG="$1"; shift ;;
    esac
  done
  if [ "$given" = 1 ] && [[ ! $CI_OVERRIDE =~ [^[:space:]] ]]; then
    die "--allow-failed-ci needs a non-empty reason: it is printed and recorded in the release notes"
  fi
}

# ci_gate TAG SHA SLUG KIND NOTES: refuse unless every REQUIRED_CI workflow completed with success on SHA (#920),
# before anything is signed, built or published. Waits while a run is still queued or running. Tests that
# ran and failed pass only with --allow-failed-ci, whose reason and the run results are appended to NOTES
# (the release body). A run that never ran to the end (still going, cancelled, never started) and a lookup
# that failed (gh signed out, no network) always refuse: the check never skips itself. A dry run (SKIP_RELEASE=1) publishes nothing and may run on an unpushed commit
# GitHub has never seen, so it doesn't ask.
ci_gate() {
  local tag="$1" sha="$2" slug="$3" kind="$4" notes="$5" rc=0 name summary rerun event=pull_request
  local req=()
  rerun="scripts/release.sh $([ "$kind" = release ] && echo finalize || echo rc) $tag"
  # A release commit is tested by its push to main; an rc's commit by the release PR's runs.
  [ "$kind" != release ] || event=push
  if [ "${SKIP_RELEASE:-0}" = 1 ]; then
    echo "→ SKIP_RELEASE=1: not checking CI on $sha. A real $rerun first requires ${REQUIRED_CI[*]} to have passed on it."
    return 0
  fi
  for name in "${REQUIRED_CI[@]}"; do req+=(--require "$name"); done
  summary="$(dirname "$notes")/ci-summary.md"
  echo "→ Checking CI on $sha (${REQUIRED_CI[*]})"
  "$PY" -m scout.scripts.release_ci --repo "$slug" --sha "$sha" "${req[@]}" --event "$event" \
    --timeout "${SCOUT_RELEASE_CI_TIMEOUT:-3600}" --interval "${SCOUT_RELEASE_CI_INTERVAL:-60}" \
    ${CI_OVERRIDE:+--wait-all} --summary-out "$summary" || rc=$?
  case "$rc" in
    0) return 0 ;;
    1)
      if [ -n "$CI_OVERRIDE" ]; then
        echo "⚠ --allow-failed-ci: publishing $tag although CI did not pass on $sha. Reason: $CI_OVERRIDE"
        {
          printf '\n## CI override\n\nPublished although CI did not pass on `%s`. Reason given:\n\n' "$sha"
          printf '%s\n' "$CI_OVERRIDE" | sed 's/^/> /'
          printf '\n'
          cat "$summary"
        } >>"$notes"
        return 0
      fi
      die "CI did not pass on $sha (above), so $tag is not built. Fix it or re-run the failed jobs, then: $rerun." \
        "For a failure known to be flaky: $rerun --allow-failed-ci \"<reason>\" (the reason goes into the release notes)."
      ;;
    3)
      die "CI did not run to the end on $sha (above: still going, cancelled, timed out or never started), so" \
        "$tag is not built. Re-run a cancelled run on that commit (\"re-run it\" above) and, once every run" \
        "has finished, re-run: $rerun." \
        "--allow-failed-ci does not cover that: those runs tested nothing."
      ;;
    *)
      die "could not check CI on $sha (above), so $tag is not built: a release never skips this check." \
        "Fix gh (gh auth status) or the network, then re-run: $rerun"
      ;;
  esac
}

# build_and_publish TAG APP_VERSION SHA SLUG KIND   (KIND: release | rc)
build_and_publish() {
  local tag="$1" v="$2" sha="$3" slug="$4" kind="$5"
  local wt="$REPO_ROOT/.release/$tag" ident profile notary idents build app count dmg_name dmg stage notes prev app_prev latest at hook
  [ "${SKIP_NOTARIZE:-0}" != 1 ] || [ "${SKIP_RELEASE:-0}" = 1 ] \
    || die "SKIP_NOTARIZE=1 would publish an app Gatekeeper blocks; add SKIP_RELEASE=1 for a dry run"
  ident="${SCOUT_SIGN_IDENTITY:-Developer ID Application}"
  profile="${SCOUT_NOTARY_PROFILE:-scout-notary}"
  notary=(--keychain-profile "$profile")
  [ -z "${SCOUT_NOTARY_KEYCHAIN:-}" ] || notary+=(--keychain "$SCOUT_NOTARY_KEYCHAIN")

  if [ -e "$wt" ]; then
    git -C "$REPO_ROOT" worktree remove --force "$wt" 2>/dev/null || rm -rf "$wt"
  fi
  git -C "$REPO_ROOT" worktree prune
  mkdir -p "$REPO_ROOT/.release"
  git -C "$REPO_ROOT" worktree add -q --detach "$wt" "$sha"

  at="$("$PY" -m scout.scripts.versioning --repo-root "$wt" check)" || die "versions drift across the manifests at $sha"
  if [ "$kind" = release ]; then
    [ "$at" = "$v" ] || die "$sha carries version $at, not $v. Merge the release PR first."
  else
    [ "$at" = "$v" ] \
      || die "$sha carries version $at, not $v. Cut release candidates from release/v$v (run scripts/release.sh prepare first)."
  fi
  grep -q "^## \[$v\]" "$wt/plugin/CHANGELOG.md" || die "plugin/CHANGELOG.md at $sha has no [$v] section"
  grep -q "^## \[$v\]" "$wt/apps/macos/CHANGELOG.md" || die "apps/macos/CHANGELOG.md at $sha has no [$v] section"

  # Sparkle hook (contract with #318): active when the commit being built ships it.
  hook="$wt/apps/macos/scripts/sparkle-release.sh"
  if [ -e "$hook" ] && [ ! -x "$hook" ]; then
    die "apps/macos/scripts/sparkle-release.sh exists but is not executable at $sha;" \
      "a release without the hook would ship without appcast.xml"
  fi

  # Notes first: a changelog problem should cost no build. At the worktree root, which already exists.
  notes="$wt/release-notes.md"
  if [ "$kind" = release ]; then
    prev="$("$PY" -m scout.scripts.versioning --repo-root "$REPO_ROOT" previous-release \
      --ref "$sha" --exclude "$tag" --for plugin)"
    app_prev="$("$PY" -m scout.scripts.versioning --repo-root "$REPO_ROOT" previous-release \
      --ref "$sha" --exclude "$tag" --for app)"
    [ "${app_prev%% *}" != "${prev%% *}" ] || app_prev=""
    "$PY" -m scout.scripts.release_notes --repo-root "$wt" "$v" --repo "$slug" --out "$notes" \
      ${prev:+--prev "${prev%% *}"} ${app_prev:+--app-prev "${app_prev%% *}"}
  else
    "$PY" -m scout.scripts.release_notes --repo-root "$wt" "$v" --repo "$slug" --out "$notes" --rc "$tag"
  fi

  # CI must have passed on $sha before anything is signed or built (#920). After the cheap checks above, so a
  # wrong version or changelog doesn't wait on CI first.
  ci_gate "$tag" "$sha" "$slug" "$kind" "$notes"

  idents="$(security find-identity -v -p codesigning)"
  case "$idents" in *"$ident"*) ;; *) die "no codesigning identity matching \"$ident\" in the keychain" ;; esac

  build="$wt/apps/macos/build"
  count="$(git -C "$REPO_ROOT" rev-list --count "$sha")"
  echo "→ Building Scout $v (build $count) from $sha"
  if ! xcodebuild -project "$wt/apps/macos/Scout.xcodeproj" -scheme Scout -configuration Release \
    -destination 'generic/platform=macOS' -derivedDataPath "$build" \
    MARKETING_VERSION="$v" CURRENT_PROJECT_VERSION="$count" SCOUT_PLUGIN_FLOOR="$v" \
    CODE_SIGNING_REQUIRED=NO CODE_SIGNING_ALLOWED=NO ONLY_ACTIVE_ARCH=NO ARCHS="arm64 x86_64" \
    clean build >"$wt/xcodebuild.log" 2>&1; then
    tail -n 40 "$wt/xcodebuild.log" >&2
    die "xcodebuild failed (full log: $wt/xcodebuild.log)"
  fi
  app="$build/Build/Products/Release/Scout.app"
  [ -d "$app" ] || die "Scout.app not found at $app"
  check_bundled_engine "$app" "$v" "$kind" "$wt"

  export SPARKLE_BIN="$build/SourcePackages/artifacts/sparkle/Sparkle/bin"
  if [ -x "$hook" ]; then
    "$hook" preflight "$app"
    "$hook" sign "$app" "$ident"     # inside-out: Sparkle's XPC services, Autoupdate and Updater.app first
  else
    codesign --force --options runtime --timestamp --sign "$ident" "$app"
  fi
  codesign --verify --strict --verbose=2 "$app"
  if [ "${SKIP_NOTARIZE:-0}" != 1 ]; then
    ditto -c -k --keepParent "$app" "$build/Scout-notarize.zip"
    xcrun notarytool submit "$build/Scout-notarize.zip" "${notary[@]}" --wait
    xcrun stapler staple "$app"
    spctl --assess --type execute --verbose=2 "$app"
  fi

  dmg_name="Scout-${tag#v}.dmg"
  dmg="$build/release/$dmg_name"
  stage="$build/dmg-stage"
  rm -rf "$stage"
  mkdir -p "$stage" "$build/release"
  cp -R "$app" "$stage/"
  ln -s /Applications "$stage/Applications"
  hdiutil create -volname "Scout ${tag#v}" -srcfolder "$stage" -ov -format UDZO "$dmg" >/dev/null
  codesign --force --timestamp --sign "$ident" "$dmg"
  if [ "${SKIP_NOTARIZE:-0}" != 1 ]; then
    xcrun notarytool submit "$dmg" "${notary[@]}" --wait
    xcrun stapler staple "$dmg"
    spctl --assess --type open --context context:primary-signature --verbose=2 "$dmg"
  fi

  if [ -x "$hook" ]; then
    "$hook" appcast "$dmg" "$tag" "$slug" "$notes" "$build/appcast.xml"
    if [ ! -f "$build/appcast.xml" ]; then
      if [ "$kind" = release ] && [ "${SKIP_RELEASE:-0}" != 1 ]; then
        die "no appcast.xml after sparkle-release.sh appcast: a Latest release without it 404s every installed app's update feed"
      fi
      echo "⚠ no appcast.xml: fine for an rc or a dry run"
    fi
  fi

  # scout-release.json: install.sh downloads it from /releases/latest/download/ to learn the current
  # version, and GitHub's download counter on it is how the project counts installer runs (PRIVACY.md).
  # Every release carries one, so that URL never 404s once a release has it. An rc carries one too
  # (version = the release it leads to, tag = the rc), for testing; /latest/ never serves a prerelease.
  # $v and $tag passed the tag-shape regexes, so they need no JSON escaping.
  printf '{"name": "scout", "version": "%s", "tag": "%s"}\n' "$v" "$tag" > "$build/release/scout-release.json"

  set -- "$dmg" "$build/release/scout-release.json"
  if [ "$kind" = release ]; then
    # The website's Download for Mac button links to /releases/latest/download/Scout.dmg, which
    # starts the download directly. This is a plain copy of the DMG signed, notarized and stapled
    # above: nothing re-signs it. An rc isn't Latest, so it doesn't get one. Sparkle's appcast
    # keeps the versioned name.
    cp "$dmg" "$build/release/Scout.dmg"
    set -- "$@" "$build/release/Scout.dmg"
  fi
  [ ! -f "$build/appcast.xml" ] || set -- "$@" "$build/appcast.xml"

  if [ "${SKIP_RELEASE:-0}" = 1 ]; then
    echo "→ SKIP_RELEASE=1: built $dmg (notes in $notes). Not publishing."
    return 0
  fi
  if [ "$kind" = release ]; then
    gh release create "$tag" "$@" --repo "$slug" --target "$sha" --title "Scout $v" --notes-file "$notes" --latest
    echo "✓ Published $tag"
    # Marketplace installs follow $STABLE_BRANCH, so they get $tag's tree from here on. A plain push only
    # fast-forwards; cmd_finalize already checked that it can.
    git -C "$REPO_ROOT" push -q origin "$sha:refs/heads/$STABLE_BRANCH" \
      || die "published $tag, but could not move $STABLE_BRANCH to it, so marketplace installs stay on the" \
        "previous release (the release is live). Run: git push origin $sha:refs/heads/$STABLE_BRANCH"
    echo "✓ $STABLE_BRANCH → $sha"
    latest="$(gh api "repos/$slug/releases/latest" --jq .tag_name)"
    [ "$latest" = "$tag" ] \
      || die "published $tag, but /releases/latest is $latest; fix it on GitHub (the release is live)"
  else
    gh release create "$tag" "$@" --repo "$slug" --target "$sha" --title "Scout ${tag#v}" --notes-file "$notes" \
      --prerelease --latest=false
    echo "✓ Published $tag"
  fi
  git -C "$REPO_ROOT" worktree remove --force "$wt" \
    || echo "⚠ $tag is published, but its build worktree stays at $wt: git worktree remove --force $wt" >&2
}

# Strict, bash-3.2-safe tag-shape regexes (no glob over-acceptance: no trailing junk, no leading zeros, no "-rc.0").
RELEASE_TAG_RE='^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
RC_TAG_RE='^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-rc\.[1-9][0-9]*$'

# The commit that released v$1 on origin/main's first-parent history: the release PR's merge commit, its squash,
# or the release commit itself (rebase or fast-forward). Prints nothing when there is none.
release_commit() {
  local v="$1" log line
  log="$(git -C "$REPO_ROOT" log --first-parent --format='%H %s' origin/main)"
  while IFS= read -r line; do
    case "${line#* }" in
      "Merge pull request #"*" from "*"/release/v$v" | "release: v$v (#"*")" | "release: v$v")
        echo "${line%% *}"
        return 0
        ;;
    esac
  done <<<"$log"
}

cmd_finalize() {
  local tag v slug sha after pj tip stable hint
  slug="$(require_slug)"
  parse_publish_args "$@"
  tag="$TAG_ARG"
  if [[ $tag =~ $RC_TAG_RE ]]; then
    die "finalize is for releases; use 'rc' for $tag"
  elif [[ ! $tag =~ $RELEASE_TAG_RE ]]; then
    die "finalize needs vX.Y.Z, got '$tag'"
  fi
  v="${tag#v}"
  git -C "$REPO_ROOT" fetch -q --tags origin
  # gh can fail after the release went live, before $STABLE_BRANCH moved; a re-run stops here, so say how to finish.
  hint="If its release is published but $STABLE_BRANCH was not moved to it, run: git push origin $tag^{commit}:refs/heads/$STABLE_BRANCH"
  ! git -C "$REPO_ROOT" rev-parse -q --verify "refs/tags/$tag" >/dev/null || die "tag $tag already exists locally. $hint"
  [ -z "$(git -C "$REPO_ROOT" ls-remote --tags origin "refs/tags/$tag")" ] || die "tag $tag already exists on origin. $hint"
  # Build the release commit, not origin/main's tip: anything merged after it is not part of $tag.
  sha="$(release_commit "$v")"
  [ -n "$sha" ] || die "no release commit for v$v on origin/main. Merge the release PR first."
  # A reverted release PR leaves its commit in main's history, so also require main to still carry v.
  pj="$(git -C "$REPO_ROOT" show origin/main:plugin/.claude-plugin/plugin.json)" \
    || die "cannot read plugin/.claude-plugin/plugin.json at origin/main"
  tip="$("$PY" -c 'import json,sys; print(json.load(sys.stdin)["version"])' <<<"$pj")"
  [ "$tip" = "$v" ] || die "origin/main now carries version $tip, not $v (was the release PR reverted, or a later release merged?). Not publishing."
  # Publishing ends by fast-forwarding stable to $sha; refuse now, before any build, if it could not.
  if stable="$(git -C "$REPO_ROOT" rev-parse -q --verify "refs/remotes/origin/$STABLE_BRANCH")"; then
    git -C "$REPO_ROOT" merge-base --is-ancestor "$stable" "$sha" \
      || die "origin's $STABLE_BRANCH ($stable) is not an ancestor of the release commit $sha, so it cannot" \
        "fast-forward to $tag. Point it at the previous release's commit, then re-run."
  fi
  after="$(git -C "$REPO_ROOT" rev-list --count "$sha..origin/main")"
  [ "$after" = 0 ] || echo "note: $after commit(s) on origin/main after the release commit are not in $tag"
  build_and_publish "$tag" "$v" "$sha" "$slug" release
}

cmd_rc() {
  local tag v slug sha
  slug="$(require_slug)"
  parse_publish_args "$@"
  tag="$TAG_ARG"
  [[ $tag =~ $RC_TAG_RE ]] || die "rc needs vX.Y.Z-rc.N, got '$tag'"
  v="${tag#v}"
  v="${v%%-rc.*}"
  [ -z "$(git -C "$REPO_ROOT" status --porcelain)" ] || die "working tree not clean"
  git -C "$REPO_ROOT" fetch -q --prune --tags origin
  ! git -C "$REPO_ROOT" rev-parse -q --verify "refs/tags/$tag" >/dev/null || die "tag $tag already exists locally"
  [ -z "$(git -C "$REPO_ROOT" ls-remote --tags origin "refs/tags/$tag")" ] || die "tag $tag already exists on origin"
  sha="$(git -C "$REPO_ROOT" rev-parse HEAD)"
  # A dry run (SKIP_RELEASE=1) publishes nothing, so it may run on the local, unpushed release branch.
  if [ "${SKIP_RELEASE:-0}" != 1 ]; then
    [ -n "$(git -C "$REPO_ROOT" branch -r --list 'origin/*' --contains "$sha")" ] \
      || die "HEAD $sha is not on any pushed branch; push it first"
  fi
  build_and_publish "$tag" "$v" "$sha" "$slug" rc
}

PY="$(resolve_py)"

case "${1:-}" in
  prepare) shift; cmd_prepare "$@" ;;
  finalize) shift; cmd_finalize "$@" ;;
  rc) shift; cmd_rc "$@" ;;
  *)
    echo "usage: scripts/release.sh {prepare [patch|minor|major|X.Y.Z] | finalize vX.Y.Z | rc vX.Y.Z-rc.N}" \
      "[--allow-failed-ci REASON]" >&2
    exit 2
    ;;
esac
