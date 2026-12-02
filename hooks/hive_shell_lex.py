'''Shell lexical analyzer and remote-deploy command classifier for The Hive deploy gate.

Pure stdlib. Inspects both raw and comment-stripped command text to defeat comment-stripper smuggling,
unwraps common shell/env/package-runner wrappers, denies encoded PowerShell and sensitive env overrides,
flags runtime-constructed dynamic invocations for Alan, and classifies remote/mutating deploy commands
without matching prose inside unrelated commands (e.g. git commit messages or pytest filters).
'''
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence

from hive_sterilization import strip_shell_comments

RAW_DEPLOY_TOKEN_RE = re.compile(
    r'\b(?:ssh|scp|sftp|plink|pscp|psftp|pct|qm|wrangler|supabase|systemctl|docker|docker-compose|rsync|'
    r'apply_migration|enter-pssession|invoke-command|new-pssession|copy-item|curl|wget|iwr|irm|'
    r'invoke-webrequest|invoke-restmethod|npm|pnpm|yarn|bun)\b', re.IGNORECASE)
SENSITIVE_ENV_RE = r'(?:DOCKER_HOST|DOCKER_CONTEXT|CLOUDFLARE_[A-Z0-9_]*|SUPABASE_[A-Z0-9_]*|GIT_SSH[A-Z0-9_]*)'
ENV_ASSIGN_PATTERNS = (
    re.compile(r'\$env:' + SENSITIVE_ENV_RE + r'\s*=', re.IGNORECASE),
    re.compile(r'\bset-item\b[^\n;|&]*?\benv:' + SENSITIVE_ENV_RE + r'\b', re.IGNORECASE),
    re.compile(r'\bset\s+["\']?' + SENSITIVE_ENV_RE + r'\s*=', re.IGNORECASE),
    re.compile(r'\bexport\s+' + SENSITIVE_ENV_RE + r'\s*=', re.IGNORECASE),
    re.compile(r'(?:^|[;&|\n]\s*|\benv\s+)(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*' + SENSITIVE_ENV_RE + r'=', re.IGNORECASE),
    re.compile(r'(?:>>?|\b(?:set-content|add-content|out-file|tee|cp|copy-item|mv|move-item)\b|\bsed\b[^\n;&]*?-i\b)'
               r'[^\n;|&]*?[\\/]\.ssh[\\/]', re.IGNORECASE),
)
DYNAMIC_TEXT_PATTERNS = (
    (re.compile(r'\[scriptblock\]\s*::\s*create\b', re.IGNORECASE), '[scriptblock]::Create'),
    (re.compile(r'(?:^|[;&|\n]\s*)&\s*\$[A-Za-z_({\[]', re.IGNORECASE), '& $var call operator'),
)
DYNAMIC_HEADS = frozenset(('iex', 'invoke-expression', 'set-alias', 'new-alias'))
POSIX_ASSIGN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
WIN_DRIVE_RE = re.compile(r'^[A-Za-z]:[\\/]')
REMOTE_RSYNC_RE = re.compile(r'^(?:rsync://|[^/\\:]+:)', re.IGNORECASE)
HTTP_MUTATE_RE = re.compile(r'^(?:post|put|patch|delete)$', re.IGNORECASE)
SHELL_META_RE = re.compile(r'[;|&><`\r\n]|\$\(')
ENCODED_PS_FLAGS = frozenset(
    ('-e', '-ec') + tuple('-' + 'encodedcommand'[:i] for i in range(2, len('encodedcommand') + 1)))

REMOTE_SHELL_BINS = frozenset(('ssh', 'scp', 'sftp', 'plink', 'pscp', 'psftp'))
PROXMOX_BINS = frozenset(('pct', 'qm'))
PS_REMOTE_ALWAYS = frozenset(('enter-pssession', 'new-pssession'))
PS_REMOTE_FLAGS = frozenset(('-computername', '-hostname', '-session', '-vmname', '-containerid', '-sshtransport'))
DOCKER_COMPOSE_MUTATE = frozenset(('up', 'down', 'restart', 'stop', 'rm', 'kill', 'start', 'pull', 'build',
                                   'exec', 'run', 'create', 'pause', 'unpause'))
DOCKER_MUTATE = frozenset(('run', 'exec', 'start', 'stop', 'restart', 'rm', 'rmi', 'kill', 'push', 'build',
                           'buildx', 'deploy', 'stack', 'swarm', 'service', 'create', 'pause', 'unpause', 'update'))
DOCKER_DIR_SUBS = frozenset(('compose', 'build', 'buildx', 'stack'))
WRANGLER_MUTATE = frozenset(('deploy', 'publish', 'delete'))
WRANGLER_TWO = frozenset((('pages', 'deploy'), ('d1', 'execute'), ('secret', 'put'), ('secret', 'delete'),
                          ('secret', 'bulk'), ('kv:key', 'put'), ('kv:key', 'delete'), ('triggers', 'deploy'),
                          ('queues', 'create'), ('queues', 'delete')))
WRANGLER_THREE = frozenset((('d1', 'migrations', 'apply'), ('kv', 'key', 'put'), ('kv', 'key', 'delete'),
                            ('r2', 'object', 'put'), ('r2', 'object', 'delete')))
WRANGLER_DIR = frozenset(('deploy', 'publish', 'pages deploy', 'd1 migrations apply', 'triggers deploy'))
SUPABASE_TWO = frozenset((('db', 'push'), ('db', 'reset'), ('db', 'remote'), ('functions', 'deploy'),
                          ('functions', 'delete'), ('migration', 'up'), ('migration', 'repair'),
                          ('secrets', 'set'), ('secrets', 'unset'), ('projects', 'create'), ('projects', 'delete')))
SUPABASE_DIR = frozenset(('db push', 'db reset', 'functions deploy', 'migration up'))
SYSTEMCTL_MUTATE = frozenset(('restart', 'stop', 'start', 'reload', 'try-restart', 'reload-or-restart',
                              'enable', 'disable', 'mask', 'unmask', 'daemon-reload', 'daemon-reexec',
                              'poweroff', 'reboot', 'halt', 'isolate'))
SCRIPT_RUNNERS = frozenset(('npm', 'pnpm', 'yarn', 'bun'))
DEPLOY_SCRIPTS = frozenset(('deploy', 'release', 'publish', 'migrate', 'db:push'))
DEPLOY_SCRIPT_PREFIXES = ('deploy:', 'release:', 'migrate:')
CURL_LONG_DATA_FLAGS = frozenset(('--data', '--data-raw', '--data-binary', '--data-urlencode', '--form',
                                  '--upload-file', '--json'))
CURL_SHORT_DATA_FLAGS = frozenset(('-d', '-F', '-T'))
WGET_DATA_FLAGS = frozenset(('--post-data', '--post-file', '--body-data', '--body-file'))
IWR_BINS = frozenset(('iwr', 'irm', 'invoke-webrequest', 'invoke-restmethod'))
PKG_RUNNERS = frozenset(('npx', 'bunx', 'pnpx', 'dlx'))
WRAPPER_VAL_FLAGS = {
    'sudo': ('-u', '-g', '-C', '-p'), 'nohup': (), 'env': ('-u', '-C', '-S'),
    'timeout': ('-k', '-s', '--signal', '--kill-after'), 'xargs': ('-I', '-n', '-P', '-L', '-d', '-E'),
    'wsl': ('-d', '--distribution', '-u', '--user', '--cd'),
}


def base_cmd(token: str) -> str:
    cleaned = token.strip().strip('"\'').replace('\\', '/').rsplit('/', 1)[-1].lower()
    for suffix in ('.exe', '.cmd', '.bat', '.ps1'):
        if cleaned.endswith(suffix):
            return cleaned[:-len(suffix)]
    return cleaned


def unquote_token(token: str) -> str:
    t = token.strip()
    return t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t


def has_ambiguous_quoting(raw: str) -> Optional[str]:
    '''Detects unbalanced quotes, escaped quotes, backtick escapes, PowerShell <# #> comments, and mid-word #.'''
    text, quote, i, n = str(raw or ''), None, 0, len(str(raw or ''))
    while i < n:
        ch = text[i]
        if quote is None:
            if (ch == '<' and i + 1 < n and text[i + 1] == '#') or (ch == '#' and i + 1 < n and text[i + 1] == '>'):
                return 'PowerShell block comment (<# ... #>) is ambiguous'
            if ch == '`':
                nxt = text[i + 1] if i + 1 < n else ''
                if nxt in ('"', "'") or nxt.isalnum() or nxt == '_':
                    return 'backtick escaping in command is ambiguous'
            if ch == '#' and i > 0 and not text[i - 1].isspace() and text[i - 1] not in (';', '|', '&'):
                return 'mid-word # outside quotes is ambiguous'
            if ch in ('"', "'"):
                quote = ch
        elif quote == '"':
            if ch in ('`', '\\') and i + 1 < n and text[i + 1] == '"':
                return 'escaped quote inside double-quoted string is ambiguous'
            if ch == '"':
                quote = None
        elif ch == "'":
            quote = None
        i += 1
    return 'unbalanced quote in command' if quote is not None else None


def raw_contains_deploy_token(raw: str) -> bool:
    return bool(RAW_DEPLOY_TOKEN_RE.search(re.sub(r'`', '', str(raw or ''))))


def _extract_subshells(text: str) -> List[str]:
    found, i, n, quote = [], 0, len(text), None
    while i < n:
        ch = text[i]
        if quote == "'":
            quote = None if ch == "'" else quote
        elif ch == '"' and quote in (None, '"'):
            quote = None if quote == '"' else '"'
        elif ch == '$' and i + 1 < n and text[i + 1] == '(':
            depth, j = 1, i + 2
            while j < n and depth > 0:
                depth += 1 if text[j] == '(' else (-1 if text[j] == ')' else 0)
                j += 1
            inner = text[i + 2:j - 1] if depth == 0 else text[i + 2:]
            if inner.strip():
                found.append(inner)
                found.extend(_extract_subshells(inner))
            i = j
            continue
        i += 1
    return found


def split_statements(cmd: str) -> List[str]:
    '''Splits cmd on unquoted ;, &&, ||, |, newline, and background &, plus nested $(...) subshells.'''
    stmts, buf, quote, i, n = [], [], None, 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote is not None:
            buf.append(ch)
            quote = None if ch == quote else quote
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
        elif ch in (';', '|', '\n', '\r') or (ch == '&' and (i + 1 < n and cmd[i + 1] == '&' or ''.join(buf).strip())):
            if ch in ('|', '&') and i + 1 < n and cmd[i + 1] == ch:
                i += 1
            seg = ''.join(buf).strip()
            if seg:
                stmts.append(seg)
            buf = []
        else:
            buf.append(ch)
        i += 1
    if ''.join(buf).strip():
        stmts.append(''.join(buf).strip())
    for sub in _extract_subshells(cmd):
        stmts.extend(split_statements(sub))
    return stmts


def tokenize(stmt: str) -> List[str]:
    tokens, buf, quote = [], [], None
    for ch in stmt:
        if quote is not None:
            buf.append(ch)
            quote = None if ch == quote else quote
        elif ch in ('"', "'"):
            quote = ch
            buf.append(ch)
        elif ch.isspace():
            if buf:
                tokens.append(''.join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append(''.join(buf))
    return tokens


def _is_encoded_ps(tokens: Sequence[str]) -> Optional[str]:
    if not tokens or base_cmd(tokens[0]) not in ('powershell', 'pwsh'):
        return None
    for tok in tokens[1:]:
        low = unquote_token(tok).lower().split(':', 1)[0].split('=', 1)[0]
        if low in ENCODED_PS_FLAGS:
            return 'encoded PowerShell flag (%s) is forbidden by the remote deploy gate' % tok
    return None


def _unwrap_tokens(tokens: List[str], depth: int = 0) -> List[List[str]]:
    if not tokens or depth > 6:
        return []
    out: List[List[str]] = [tokens]
    head = base_cmd(tokens[0])
    if tokens[0] == '&' and len(tokens) > 1:
        return out + _unwrap_tokens(tokens[1:], depth + 1)
    if POSIX_ASSIGN_RE.match(unquote_token(tokens[0])):
        idx = 0
        while idx < len(tokens) and POSIX_ASSIGN_RE.match(unquote_token(tokens[idx])):
            idx += 1
        return out + _unwrap_tokens(tokens[idx:], depth + 1)
    if head in WRAPPER_VAL_FLAGS:
        idx, vflags = 1, WRAPPER_VAL_FLAGS[head]
        while idx < len(tokens) and (tokens[idx].startswith('-') or (head == 'env' and '=' in unquote_token(tokens[idx]))):
            if head == 'wsl' and tokens[idx] in ('--', '-e', '--exec'):
                idx += 1
                break
            idx += 2 if tokens[idx] in vflags else 1
        return out + _unwrap_tokens(tokens[idx + (1 if head == 'timeout' else 0):], depth + 1)
    if head in ('start-process', 'saps'):
        exe, args_val, i = None, [], 1
        while i < len(tokens):
            low = tokens[i].lower()
            if low in ('-filepath', '-path') and i + 1 < len(tokens):
                exe, i = unquote_token(tokens[i + 1]), i + 2
            elif low in ('-argumentlist', '-args') and i + 1 < len(tokens):
                args_val, i = tokenize(unquote_token(tokens[i + 1])), i + 2
            elif not tokens[i].startswith('-') and exe is None:
                exe, i = unquote_token(tokens[i]), i + 1
            else:
                i += 1
        return out + (_unwrap_tokens([exe] + args_val, depth + 1) if exe else [])
    if head in PKG_RUNNERS or (head in ('pnpm', 'yarn') and len(tokens) > 1 and tokens[1].lower() == 'dlx'):
        idx = 2 if head in ('pnpm', 'yarn') else 1
        while idx < len(tokens) and tokens[idx].startswith('-'):
            idx += 2 if tokens[idx] in ('-p', '--package', '-c', '--call') else 1
        return out + _unwrap_tokens(tokens[idx:], depth + 1)
    shell_flags = {'cmd': ('/c', '/k'), 'powershell': ('-c', '-command', '--command'),
                   'pwsh': ('-c', '-command', '--command'), 'bash': ('-c', '-lc'), 'sh': ('-c', '-lc')}.get(head)
    if shell_flags:
        for i, tok in enumerate(tokens[1:], 1):
            if tok.lower() in shell_flags and i + 1 < len(tokens):
                for sub in split_statements(' '.join(unquote_token(t) for t in tokens[i + 1:])):
                    out.extend(_unwrap_tokens(tokenize(sub), depth + 1))
                break
    return out


def _hit(verb: str, tokens: List[str], dir_dep: bool = False, is_ssh: bool = False) -> dict:
    return {'verb': verb, 'dir_dependent': dir_dep, 'is_ssh': is_ssh, 'tokens': tokens}


def _classify_one(tokens: List[str]) -> Optional[dict]:
    if not tokens:
        return None
    head, args = base_cmd(tokens[0]), [unquote_token(t) for t in tokens[1:]]
    lows = [a.lower() for a in args]
    subs = [a for a in lows if not a.startswith('-')]
    if head in REMOTE_SHELL_BINS:
        return _hit(head, tokens, is_ssh=(head == 'ssh'))
    if head == 'rsync' and any(REMOTE_RSYNC_RE.match(a) and not WIN_DRIVE_RE.match(a) for a in args):
        return _hit('rsync', tokens)
    if head in PROXMOX_BINS or head == 'apply_migration' or head in PS_REMOTE_ALWAYS:
        return _hit(head, tokens)
    if head in ('invoke-command', 'icm') and any(a.split(':', 1)[0] in PS_REMOTE_FLAGS for a in lows):
        return _hit('invoke-command', tokens)
    if head in ('copy-item', 'cpi') and any(a.split(':', 1)[0] in ('-tosession', '-fromsession') for a in lows):
        return _hit('copy-item', tokens)
    if head == 'docker-compose' and subs and subs[0] in DOCKER_COMPOSE_MUTATE:
        return _hit('docker-compose ' + subs[0], tokens, dir_dep=True)
    if head == 'docker':
        remote = any(a in ('-h', '--host', '-c', '--context') or a.startswith(('--host=', '--context=', '-h=')) for a in lows)
        if subs[:2] in (['context', 'use'], ['context', 'create'], ['context', 'rm'], ['context', 'update']):
            return _hit('docker context ' + subs[1], tokens)
        if subs and subs[0] == 'compose' and (remote or (len(subs) > 1 and subs[1] in DOCKER_COMPOSE_MUTATE)):
            return _hit('docker compose ' + (subs[1] if len(subs) > 1 else 'remote'), tokens, dir_dep=True)
        if remote or (subs and subs[0] in DOCKER_MUTATE) or (
                len(subs) >= 2 and subs[0] in ('network', 'volume', 'system', 'container') and subs[1] in ('create', 'rm', 'prune')):
            return _hit('docker ' + (subs[0] if subs else 'remote'), tokens, dir_dep=bool(subs and subs[0] in DOCKER_DIR_SUBS))
    if head == 'wrangler':
        if (subs and subs[0] in WRANGLER_MUTATE) or tuple(subs[:2]) in WRANGLER_TWO or tuple(subs[:3]) in WRANGLER_THREE:
            verb = ' '.join(subs[:3] if tuple(subs[:3]) in WRANGLER_THREE else subs[:2] if tuple(subs[:2]) in WRANGLER_TWO else subs[:1])
            return _hit('wrangler ' + verb, tokens, dir_dep=(verb in WRANGLER_DIR))
    if head == 'supabase' and (tuple(subs[:2]) in SUPABASE_TWO or (subs and subs[0] == 'link')):
        verb = ' '.join(subs[:2]) if tuple(subs[:2]) in SUPABASE_TWO else subs[0]
        return _hit('supabase ' + verb, tokens, dir_dep=(verb in SUPABASE_DIR))
    if head == 'systemctl' and subs and subs[0] in SYSTEMCTL_MUTATE:
        return _hit('systemctl ' + subs[0], tokens)
    if head == 'curl':
        mut = any(ra in CURL_SHORT_DATA_FLAGS or ra.startswith('-d') or la in CURL_LONG_DATA_FLAGS
                  or la.startswith(('--data=', '--data-raw=', '--data-binary=', '--data-urlencode=', '--form=', '--upload-file=', '--json='))
                  for ra, la in zip(args, lows, strict=True))
        for i, (ra, la) in enumerate(zip(args, lows, strict=True)):
            if ((ra == '-X' or la == '--request') and i + 1 < len(lows) and HTTP_MUTATE_RE.match(lows[i + 1])) or (
                    ra.startswith('-X') and len(ra) > 2 and HTTP_MUTATE_RE.match(ra[2:])) or (
                    la.startswith('--request=') and HTTP_MUTATE_RE.match(la.split('=', 1)[1])):
                mut = True
        if mut:
            return _hit('curl', tokens)
    if head == 'wget' and any(a.split('=', 1)[0] in WGET_DATA_FLAGS
                              or (a.startswith('--method=') and HTTP_MUTATE_RE.match(a.split('=', 1)[1])) for a in lows):
        return _hit('wget', tokens)
    if head in IWR_BINS and (any(a.split(':', 1)[0] in ('-body', '-infile') for a in lows) or any(
            lows[i] == '-method' and i + 1 < len(lows) and HTTP_MUTATE_RE.match(lows[i + 1]) for i in range(len(lows)))):
        return _hit(head, tokens)
    if head in SCRIPT_RUNNERS:
        if subs and subs[0] == 'publish':
            return _hit(head + ' publish', tokens, dir_dep=True)
        script = subs[1] if len(subs) >= 2 and subs[0] == 'run' else (subs[0] if head != 'npm' and subs else '')
        if script in DEPLOY_SCRIPTS or script.startswith(DEPLOY_SCRIPT_PREFIXES):
            return _hit(head + ' run ' + script, tokens, dir_dep=True)
    return None


def classify_commands(raw_cmdline: str) -> Dict[str, object]:
    '''Classifies raw_cmdline across both raw and stripped views; fails closed on ambiguous quoting.'''
    raw = str(raw_cmdline or '')
    amb = has_ambiguous_quoting(raw)
    if amb and raw_contains_deploy_token(raw):
        return {'kind': 'AMBIGUOUS', 'detail': amb, 'commands': [], 'single_ssh_tokens': None}
    views, all_tokens, seen = [raw, strip_shell_comments(raw)], [], set()
    for view in views:
        for pat in ENV_ASSIGN_PATTERNS:
            m = pat.search(view)
            if m:
                return {'kind': 'DENY_ENV', 'detail': 'mutating sensitive remote/SSH config or env (%s) is forbidden' % m.group(0).strip(),
                        'commands': [], 'single_ssh_tokens': None}
        for stmt in split_statements(view):
            for tok_list in _unwrap_tokens(tokenize(stmt)):
                key = tuple(tok_list)
                if key not in seen:
                    seen.add(key)
                    all_tokens.append(tok_list)
    for tok_list in all_tokens:
        enc = _is_encoded_ps(tok_list)
        if enc:
            return {'kind': 'DENY_ENCODED', 'detail': enc, 'commands': [], 'single_ssh_tokens': None}
    matched = [item for item in (_classify_one(t) for t in all_tokens) if item is not None]
    if matched:
        single_ssh = None
        if amb is None and not SHELL_META_RE.search(raw):
            top = tokenize(raw.strip())
            if top and base_cmd(top[0]) == 'ssh' and len(matched) == 1 and matched[0]['is_ssh']:
                single_ssh = top
        return {'kind': 'DEPLOY', 'detail': ', '.join(dict.fromkeys(m['verb'] for m in matched)),
                'commands': matched, 'single_ssh_tokens': single_ssh}
    for view in views:
        for pat, label in DYNAMIC_TEXT_PATTERNS:
            if pat.search(view):
                return {'kind': 'DYNAMIC_FORCE_ASK', 'detail': 'dynamic shell construct (%s) cannot be statically verified' % label,
                        'commands': [], 'single_ssh_tokens': None}
    for tok_list in all_tokens:
        if tok_list and base_cmd(tok_list[0]) in DYNAMIC_HEADS:
            return {'kind': 'DYNAMIC_FORCE_ASK', 'detail': 'dynamic shell command (%s) cannot be statically verified' % tok_list[0],
                    'commands': [], 'single_ssh_tokens': None}
    return {'kind': 'NONE', 'detail': '', 'commands': [], 'single_ssh_tokens': None}
