"""Command approval metadata shared by the service and native host."""
import os
import re
import shlex

from .i18n import load_ui_lang_pref, resolve_lang, t

PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}", re.ASCII)
SUBCOMMAND_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}", re.ASCII)
SHELL_SYNTAX = frozenset("|&;<>`$(){}[]*?~#\\\n\r")
HIGH_RISK = {
    "bash", "sh", "dash", "zsh", "fish", "env", "eval", "exec", "source",
    "sudo", "su", "doas", "rm", "dd", "mkfs", "shutdown", "poweroff", "reboot",
    "kill", "pkill", "killall", "systemctl", "chmod", "chown", "curl", "wget",
}


WINDOWS_HIGH_RISK = set("""
pwsh powershell powershell_ise cmd del erase rd rmdir rm ri format diskpart reg regedit
schtasks icacls cacls takeown iex invoke-expression invoke-command remove-item clear-content
remove-itemproperty start-process saps start rundll32 regsvr32 wscript cscript mshta
stop-computer restart-computer stop-process kill sp sc sc.exe bcdedit
""".split())

# Tools where the first subcommand (and for `run`, the script name) scopes risk.
SUBCOMMAND_TOOLS = frozenset({
    "npm", "pnpm", "yarn", "git", "cargo", "go", "pip", "pip3",
    "uv", "poetry", "dotnet", "docker", "kubectl", "gh", "winget", "choco", "conda",
})

SCRIPT_RUNNER_SUBCOMMANDS = frozenset({
    ("npm", "run"),
    ("pnpm", "run"),
    ("yarn", "run"),
})

HIGH_RISK_SUBCOMMANDS = frozenset({
    ("git", "push"),
    ("npm", "exec"),
    ("npm", "publish"),
    ("pnpm", "dlx"),
    ("pnpm", "publish"),
    ("yarn", "dlx"),
    ("yarn", "publish"),
    ("docker", "run"),
    ("docker", "exec"),
    ("docker", "rm"),
    ("docker", "rmi"),
    ("kubectl", "delete"),
    ("kubectl", "exec"),
    ("kubectl", "apply"),
    ("winget", "uninstall"),
    ("choco", "uninstall"),
})


def _extract_scoped_prefix(words, *, windows=False):
    if not words or not PREFIX.fullmatch(words[0]):
        return None
    head = words[0]
    name = head.lower().removesuffix(".exe") if windows else head.casefold()
    blocked = (WINDOWS_HIGH_RISK | HIGH_RISK) if windows else HIGH_RISK
    if name in blocked or (not windows and name.startswith("mkfs.")):
        return None
    if name == "git" and any(w.casefold() == "push" for w in words[1:]):
        return None
    if name not in SUBCOMMAND_TOOLS:
        return head
    # Find the first positional subcommand token (skipping leading flags like `git -C repo status`?
    # For safety, if flags precede the subcommand on a subcommand tool, fall back to None when
    # a high-risk subcommand appears, or require immediate subcommand token to avoid flag smuggling.)
    if len(words) < 2:
        return head
    sub = words[1]
    if not SUBCOMMAND_TOKEN.fullmatch(sub):
        return head
    sub_lower = sub.casefold()
    if (name, sub_lower) in HIGH_RISK_SUBCOMMANDS:
        return None
    if (name, sub_lower) in SCRIPT_RUNNER_SUBCOMMANDS:
        if len(words) >= 3 and SUBCOMMAND_TOKEN.fullmatch(words[2]):
            return f"{head} {sub} {words[2]}"
        return f"{head} {sub}"
    return f"{head} {sub}"


def windows_prefix(command):
    # Only this literal subset of PowerShell has a shareable prefix. Quotes
    # may group ordinary arguments, while backslashes remain path separators.
    if any(not (ch.isalnum() or ch in "_./:\\-+=' \"\t") for ch in command):
        return None
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    if not words or not PREFIX.fullmatch(words[0]) or not command.lstrip().startswith(words[0]):
        return None
    return _extract_scoped_prefix(words, windows=True)


def command_prefix(command):
    if os.name == "nt":
        return windows_prefix(command)
    if any(char in SHELL_SYNTAX or (ord(char) < 32 and char != "\t") for char in command):
        return None
    try:
        words = shlex.split(command, comments=False)
    except ValueError:
        return None
    return _extract_scoped_prefix(words, windows=False)


def prefix_matches(prefix, allow_prefixes):
    """Match an extracted command prefix against saved allowlist entries.

    Supports exact subcommand matches (e.g. 'npm test', 'npm run dev') as well as
    backward-compatible legacy single-token prefixes (e.g. 'npm').
    """
    if not prefix or not allow_prefixes:
        return False
    if prefix in allow_prefixes:
        return True
    head = prefix.split(" ", 1)[0]
    return head in allow_prefixes


def valid_prefixes(value):
    return (
        isinstance(value, list)
        and len(value) <= 64
        and all(isinstance(item, str) and command_prefix(item) == item for item in value)
        and len(set(value)) == len(value)
    )


def command_allow_options(prefix, prefixes, *, lang=None, directory=None):
    effective = resolve_lang(lang if lang is not None else load_ui_lang_pref(directory))
    options = []
    if prefix is not None and not prefix_matches(prefix, prefixes) and len(prefixes) < 64:
        options.append({
            "decision": "allow_similar",
            "label": t("command.allow_similar", lang=effective, prefix=prefix),
            "prefix": prefix,
        })
    options.append({
        "decision": "allow_all",
        "label": t("command.allow_all", lang=effective),
        "hint": t("command.allow_all_hint", lang=effective),
    })
    return options
