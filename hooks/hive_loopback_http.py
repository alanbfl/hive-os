'''Strict loopback HTTP exemption validator for The Hive remote deploy gate (W2b-4a).

Exempts mutating curl, wget, and PowerShell iwr/irm commands ONLY when:
1. No proxy or client-rc environment variables appear anywhere in the command line.
2. Every CLI flag belongs to a closed per-tool allowlist (rejecting --unix-socket, --resolve,
   --connect-to, -x/--proxy, --socks*, -K/--config, -L, --next, --alt-svc, -Proxy, -UnixSocket, etc.).
3. Every target URL has an explicit http:// or https:// scheme, passes both a strict regex and
   urllib.parse.urlsplit with no userinfo, targets localhost / 127.0.0.1 / ::1, and does not hit
   local daemon control ports (Docker 2375-2377, kubectl proxy 8001).

Multi-line curl/wget continuations stay fail-closed (not exempt) by design.
'''
from __future__ import annotations

import re
from typing import Sequence
from urllib.parse import urlsplit

from hive_deploy_verbs import is_whole_quoted, unquote_token
from hive_shell_text import blank_quoted_spans, strip_shell_comments

PROXY_NAME_RE = re.compile(
    r'\b(?:https?|ftp|all|no)_proxy\b|\bcurl_home\b|\bwgetrc\b|\bxdg_config_home\b',
    re.IGNORECASE,
)
ENV_MUTATE_RE = re.compile(
    r'\$env:|\$\{env:|(?:^|[\s\'"(])env:|setenvironmentvariable'
    r'|\bexport\s+[A-Za-z_][A-Za-z0-9_]*=|\bset\s+["\']?[A-Za-z_][A-Za-z0-9_]*='
    r'|(?:^|[;&|\n]\s*|\benv\s+)[A-Za-z_][A-Za-z0-9_]*='
    r'|\b(?:home|userprofile|appdata)\s*=',
    re.IGNORECASE,
)
LOOPBACK_URL_RE = re.compile(
    r'^https?://(localhost|127\.0\.0\.1|\[::1\])(?::(\d{1,5}))?(/[^\s@\\{}\[\]$%`^]*)?$',
    re.IGNORECASE,
)
URL_GLOB_IN_RAW_RE = re.compile(
    r'https?://[^\s\'"]*[{}()]|https?://(?!\[::1\])[^\s\'"]*[\[\]]',
    re.IGNORECASE,
)
SHELL_EXPANSION_RE = re.compile(r'[\$`]|@[({]')
UNQUOTED_EXPANSION_RE = re.compile(r'[{}]|[!+*?@]\(')
LOOPBACK_HOSTS = frozenset(('localhost', '127.0.0.1', '::1'))
BLOCKED_LOOPBACK_PORTS = frozenset((2375, 2376, 2377, 8001))

CURL_BOOL_SHORT = frozenset('sSfvkiG')
CURL_VAL_SHORT = frozenset('XHdFowmuAbc')
CURL_BOOL_LONG = frozenset('--compressed --silent --show-error --fail --verbose --include --insecure --get'.split())
CURL_VAL_LONG = frozenset(
    '--request --header --data --data-raw --data-binary --data-urlencode --data-ascii --json '
    '--form --form-string --output --write-out --max-time --connect-timeout --user --user-agent '
    '--cookie --cookie-jar'.split()
)
WGET_BOOL_FLAGS = frozenset(('-q', '--quiet'))
WGET_VAL_FLAGS = frozenset(('--method', '--post-data', '--body-data', '--header', '-O', '--output-document', '--timeout'))
IWR_BOOL_FLAGS = frozenset(('-usebasicparsing',))
IWR_VAL_FLAGS = frozenset(
    '-uri -method -body -contenttype -headers -outfile -timeoutsec -maximumredirection'.split()
)


def is_loopback_url(url: str) -> bool:
    '''True only when url is an explicit http(s) loopback URL without userinfo or blocked daemon ports.'''
    text = (url or '').strip()
    if not text or not LOOPBACK_URL_RE.match(text):
        return False
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in ('http', 'https'):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if (parsed.hostname or '').lower() not in LOOPBACK_HOSTS:
        return False
    if port is not None and (port < 1 or port > 65535 or port in BLOCKED_LOOPBACK_PORTS):
        return False
    return True


def _curl_loopback_ok(args: Sequence[str]) -> bool:
    url_count, i, n = 0, 0, len(args)
    while i < n:
        arg = args[i]
        if not arg:
            return False
        if arg.startswith('--'):
            flag, has_eq, _ = arg.lower().partition('=')
            if flag in CURL_BOOL_LONG and not has_eq:
                i += 1
            elif flag in CURL_VAL_LONG:
                if not has_eq and i + 1 >= n:
                    return False
                i += 1 if has_eq else 2
            else:
                return False
        elif arg.startswith('-') and len(arg) >= 2:
            consumed_next = False
            for j, ch in enumerate(arg[1:], 1):
                if ch in CURL_BOOL_SHORT:
                    continue
                if ch in CURL_VAL_SHORT:
                    if j + 1 >= len(arg):
                        if i + 1 >= n:
                            return False
                        consumed_next = True
                    break
                return False
            i += 2 if consumed_next else 1
        else:
            if not is_loopback_url(arg):
                return False
            url_count += 1
            i += 1
    return url_count >= 1


def _wget_loopback_ok(args: Sequence[str]) -> bool:
    url_count, i, n = 0, 0, len(args)
    while i < n:
        arg = args[i]
        if not arg:
            return False
        if arg.startswith('--'):
            flag, has_eq, _ = arg.lower().partition('=')
            if flag in WGET_BOOL_FLAGS and not has_eq:
                i += 1
            elif flag in WGET_VAL_FLAGS:
                if not has_eq and i + 1 >= n:
                    return False
                i += 1 if has_eq else 2
            else:
                return False
        elif arg.startswith('-') and len(arg) >= 2:
            if arg in WGET_BOOL_FLAGS:
                i += 1
            elif arg == '-O':
                if i + 1 >= n:
                    return False
                i += 2
            elif arg.startswith('-O') and len(arg) > 2:
                i += 1
            else:
                return False
        else:
            if not is_loopback_url(arg):
                return False
            url_count += 1
            i += 1
    return url_count >= 1


def _iwr_loopback_ok(args: Sequence[str]) -> bool:
    url_count, i, n = 0, 0, len(args)
    while i < n:
        arg = args[i]
        if not arg:
            return False
        if arg.startswith('-'):
            parts = re.split(r'[:=]', arg, maxsplit=1)
            flag = parts[0].lower()
            has_inline = len(parts) > 1
            if flag in IWR_BOOL_FLAGS and not has_inline:
                i += 1
            elif flag in IWR_VAL_FLAGS:
                if has_inline:
                    val = parts[1]
                    step = 1
                else:
                    if i + 1 >= n:
                        return False
                    val = args[i + 1]
                    step = 2
                if flag == '-uri':
                    if not is_loopback_url(val):
                        return False
                    url_count += 1
                i += step
            else:
                return False
        else:
            if not is_loopback_url(arg):
                return False
            url_count += 1
            i += 1
    return url_count >= 1


def _has_unquoted_split_or_glob(raw_tokens: Sequence[str]) -> bool:
    for tok in raw_tokens:
        if is_whole_quoted(tok):
            continue
        if ',' in tok:
            return True
        if any(ch in tok for ch in ('*', '?', '[')) and not is_loopback_url(tok):
            return True
    return False


def is_safe_loopback_http(head: str, raw_tokens: Sequence[str], raw_cmdline: str) -> bool:
    '''Returns True only when a mutating curl/wget/iwr command safely targets loopback with allowlisted flags.'''
    raw = str(raw_cmdline or '')
    if PROXY_NAME_RE.search(raw) or ENV_MUTATE_RE.search(raw) or URL_GLOB_IN_RAW_RE.search(raw):
        return False
    if head in ('curl', 'wget') and (
        SHELL_EXPANSION_RE.search(raw)
        or UNQUOTED_EXPANSION_RE.search(blank_quoted_spans(raw))
        or UNQUOTED_EXPANSION_RE.search(blank_quoted_spans(strip_shell_comments(raw)))
        or _has_unquoted_split_or_glob(raw_tokens)
    ):
        return False
    raw_args = [unquote_token(tok) for tok in raw_tokens]
    if head == 'curl':
        return _curl_loopback_ok(raw_args)
    if head == 'wget':
        return _wget_loopback_ok(raw_args)
    if head in ('iwr', 'irm', 'invoke-webrequest', 'invoke-restmethod'):
        return _iwr_loopback_ok(raw_args)
    return False
