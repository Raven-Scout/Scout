"""What kind of call the gate refused, from the form a ``kb_read_gate.hook_skip`` record holds.

The recorded form can hold a word of the refused command (a config key, a folder), so run health counts these kinds
and never shows a form. A form no rule here knows is :data:`OTHER`.
"""

from __future__ import annotations

from scout.kb import hook_paths as hp
from scout.kb import live_run as lr
from scout.kb.file_runners import RUNS_FILES

COMMIT_HOOKS = "commit hooks"
GIT_SETTINGS = "git settings"
GIT_COMMANDS = "other git commands"
SIGN_INS = "secrets and sign-ins"
SCOUT_FILES = "Scout's own files"
STARTUP = "agent settings and startup files"
AGENT_TEXT = "agents' notes"
UNCHECKED = "commands the gate can't check"
OTHER = "other"
# In the order run health lists them: what skips or redirects the commit hooks (#607) first.
KINDS = (COMMIT_HOOKS, GIT_SETTINGS, GIT_COMMANDS, SIGN_INS, SCOUT_FILES, STARTUP, AGENT_TEXT, UNCHECKED, OTHER)

_BY_FORM: dict[str, str] = {
    form: kind
    for kind, forms in {
        # `commit-tree` and the rest write a commit or move a branch with no hook.
        COMMIT_HOOKS: (
            hp.GIT_HOOKS, "--no-verify", "-n", "update-ref", "hash-object -t commit", *lr._WRITES_COMMITS,
            "git clone --template", "git init --template",
        ),
        GIT_SETTINGS: (
            hp.GIT_CONFIG_FILE, hp.GIT_DIR, hp.USER_GIT_CONFIG, lr.GIT_CONFIG_FORM, lr.XDG_CONFIG_FORM,
            lr.GH_DEFAULT_REPO,
        ),
        GIT_COMMANDS: tuple(lr._GIT_PROGRAM_ENV),
        SIGN_INS: (
            hp.SECRETS, hp.CREDENTIALS, hp.CREDENTIAL_CONFIG, hp.KEYCHAINS, hp.SSH_CONFIG, hp.GH_CONFIG,
            hp.AGENT_CLI_DATA, hp.AGENT_HOMES,
        ),
        SCOUT_FILES: (
            hp.ENGINE, hp.OWNER_STATE, hp.RUNNER_SCRIPTS, hp.INSTALLED_SCRIPTS, hp.LAB_WEIGHTS, hp.SCHEDULE,
            hp.PROGRAMS, hp.DELEGATE_STATE, hp.TELEGRAM_INBOUND, hp.OWNER_SNAPSHOT, hp.TITLE_REWRITES,
            hp.SESSION_BRIEFS,
        ),
        STARTUP: (
            hp.AGENT_SETTINGS, hp.PLUGIN_FOLDERS, hp.STARTUP, hp.PYTHON_STARTUP, hp.GH_EXTENSIONS, lr.GH_SKILLS,
            lr.GH_COPILOT,
        ),
        AGENT_TEXT: (hp.AGENT_TEXT, hp.AGENT_NOTES, hp.UNACCEPTED_NOTES, hp.UNACCEPTED_GIT),
        UNCHECKED: (
            hp.HARD_LINK, hp.TOO_MANY, hp.TOO_BIG, hp.UNRESOLVED, hp.LINKS_UNSEEN, hp.INLINE_WRITE, hp.ANYWHERE,
            lr.BUILT_COMMAND, lr.SQLITE_UNCHECKED, lr.HEREDOC_UNENDED, lr.EVAL_TEXT_FORM, lr.EVAL_SINK_FORM,
            lr.INTERACTIVE_FORM, lr.PATH_FORM,
        ),
    }.items()
    for form in forms
}  # fmt: skip

# Forms with a detail after them, by how they start; the first that fits counts.
_BY_START: tuple[tuple[str, str], ...] = (
    ("-c core.hooksPath", COMMIT_HOOKS),
    ("--config-env core.hooksPath", COMMIT_HOOKS),
    ("git config core.hooksPath", COMMIT_HOOKS),
    ("-c ", GIT_SETTINGS),
    ("--config-env ", GIT_SETTINGS),
    ("git config ", GIT_SETTINGS),
    ("git ", GIT_COMMANDS),  # GIT_FORM's too
    (hp.UNPACKED, UNCHECKED),
    (lr.SHIELD_CHARS, UNCHECKED),
    (lr.COMMAND_WORD_FORM, UNCHECKED),
    (RUNS_FILES, UNCHECKED),
)


def kind_of(form: object) -> str:
    """One of :data:`KINDS` for a recorded form, whatever the record holds."""
    if not isinstance(form, str):
        return OTHER
    known = _BY_FORM.get(form)
    if known is not None:
        return known
    return next((kind for start, kind in _BY_START if form.startswith(start)), OTHER)
