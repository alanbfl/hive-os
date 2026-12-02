'''Shared shell text utilities (comment stripping and statement splitting) for The Hive hooks.

Pure stdlib module imported by both hooks/hive_sterilization.py and hooks/hive_shell_lex.py
to avoid circular imports and keep each hook brick cleanly under 400 lines.
'''
from __future__ import annotations

import re
from typing import List, Optional

LINE_CONT_RE = re.compile(r'(?:\\|`[ \t]*|\^)\r?\n')


def join_line_continuations(cmdline: str) -> str:
    '''Joins bash (\\), PowerShell (`), and cmd (^) line continuations so split commands cannot hide deploys.'''
    return LINE_CONT_RE.sub('', str(cmdline or ''))


def strip_shell_comments(cmdline: str) -> str:
    '''Strips unquoted PowerShell <# ... #> block comments and whitespace-bounded # line comments.

    Preserves mid-word # (e.g. a#b, URL fragments) and does NOT treat backslash-quote as an escape
    inside double quotes (matching PowerShell semantics so "x\\" closes the string). Honors PowerShell
    backtick-quote (`") inside double quotes.
    '''
    text = str(cmdline or '')
    out: List[str] = []
    quote: Optional[str] = None
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if quote == '"' and ch == '`' and i + 1 < n and text[i + 1] == '"':
                out.append(ch)
                out.append(text[i + 1])
                i += 2
                continue
            out.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
        elif ch == '<' and i + 1 < n and text[i + 1] == '#':
            end = text.find('#>', i + 2)
            if end == -1:
                break
            out.append(' ')
            i = end + 2
        elif ch == '#' and (i == 0 or text[i - 1].isspace() or text[i - 1] in ';|&({'):
            nl = text.find('\n', i)
            if nl == -1:
                break
            out.append('\n')
            i = nl + 1
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def split_statements(cmd: str) -> List[str]:
    '''Splits cmd on unquoted separators and PowerShell grouping chars (; && || | newline ( ) { }).'''
    stmts: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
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
