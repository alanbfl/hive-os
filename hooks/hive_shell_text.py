'''Shared shell text utilities (comment stripping and statement splitting) for The Hive hooks.

Pure stdlib module imported by both hooks/hive_sterilization.py and hooks/hive_shell_lex.py
to avoid circular imports and keep each hook brick cleanly under 400 lines.
'''
from __future__ import annotations

from typing import List


def strip_shell_comments(cmdline: str) -> str:
    '''Removes unquoted # ... comments from each line so a fake tag (e.g. # pytest) cannot satisfy any check.'''
    cleaned_lines: List[str] = []
    for line in str(cmdline or '').split('\n'):
        out: List[str] = []
        quote = None
        for ch in line:
            if quote:
                out.append(ch)
                if ch == quote:
                    quote = None
            elif ch in ('"', "'"):
                quote = ch
                out.append(ch)
            elif ch == '#':
                break
            else:
                out.append(ch)
        cleaned_lines.append(''.join(out))
    return '\n'.join(cleaned_lines)


def split_statements(cmd: str) -> List[str]:
    '''Splits cmd on unquoted separators and PowerShell grouping chars (; && || | newline ( ) { }).'''
    stmts: List[str] = []
    buf: List[str] = []
    quote = None
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote is None and (ch in (';', '|', '\n', '\r', '(', ')', '{', '}') or (
                ch == '&' and (i + 1 < n and cmd[i + 1] == '&' or ''.join(buf).strip()))):
            i += 1 if ch in ('|', '&') and i + 1 < n and cmd[i + 1] == ch else 0
            seg = ''.join(buf).strip()
            stmts += [seg] if seg else []
            buf = []
        else:
            if quote is None and ch in ('"', "'"):
                quote = ch
            elif quote == ch:
                quote = None
            buf.append(ch)
        i += 1
    seg = ''.join(buf).strip()
    return stmts + ([seg] if seg else [])
