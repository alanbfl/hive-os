'''Plain-Spanish report checker for The Hive summaries addressed to Alan.

Pure stdlib brick shared by hooks/stop_sentinel.py and hive_team_audit.py to flag
technical jargon, raw file paths, backticks, snake_case identifiers, and file
extensions inside a 'Resumen para Alan' block without ever deadlocking verbatim quotes.
'''
from __future__ import annotations

import re
from typing import Dict, List

MAX_PLAIN_WORDS = 120
BACKTICK_RE = re.compile(r'`')
WIN_PATH_RE = re.compile(r'[A-Za-z]:[\\/][^\s,;)]+')
REL_OR_POSIX_PATH_RE = re.compile(
    r'(?:^|[\s(\'"])(?:/(?:home|etc|opt|var|usr|tmp)/|(?:hooks|scripts|tests|src)/)[A-Za-z0-9_./-]+'
)
CODE_EXT_RE = re.compile(
    r'\b[A-Za-z0-9_-]+\.(?:py|pyi|tsx?|jsx?|mjs|json|ya?ml|md|sh|ps1|sql|toml|cfg|ini|css|html|txt)\b',
    re.IGNORECASE,
)
SNAKE_CASE_RE = re.compile(r'\b[a-z][a-z0-9]*_[a-z0-9_]+\b')
JARGON_RE = re.compile(
    r'\b(?:pytest|pyright|ruff|arbiter|worktree|regex|verdict:|exit\s*\d+|returncode|traceback|stdout|stderr|sha256)\b',
    re.IGNORECASE,
)


def word_count(text: str) -> int:
    return len(re.findall(r'\S+', str(text or '')))


def plain_spanish_findings(text: str) -> List[str]:
    '''Returns deterministic finding messages when a user-facing summary leaks code jargon or paths.'''
    body = str(text or '').strip()
    if not body:
        return []
    findings: List[str] = []
    if BACKTICK_RE.search(body):
        findings.append('contains backticks')
    win = WIN_PATH_RE.search(body)
    posix = REL_OR_POSIX_PATH_RE.search(body)
    if win is not None:
        findings.append('contains file path (%s)' % win.group(0).strip()[:48])
    elif posix is not None:
        findings.append('contains file path (%s)' % posix.group(0).strip()[:48])
    ext = CODE_EXT_RE.search(body)
    if ext:
        findings.append('contains file name/extension (%s)' % ext.group(0))
    snake = SNAKE_CASE_RE.search(body)
    if snake:
        findings.append('contains code identifier (%s)' % snake.group(0))
    jargon = JARGON_RE.search(body)
    if jargon:
        findings.append('contains technical jargon (%s)' % jargon.group(0))
    words = word_count(body)
    if words > MAX_PLAIN_WORDS:
        findings.append('exceeds plain summary budget (%d > %d words)' % (words, MAX_PLAIN_WORDS))
    return findings


def check_plain_spanish(text: str) -> Dict[str, object]:
    '''Returns a structured plain-language verdict dict suitable for logs and tests.'''
    findings = plain_spanish_findings(text)
    return {'ok': not findings, 'word_count': word_count(text), 'findings': findings}
