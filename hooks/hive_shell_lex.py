'''Shell lexical analyzer and remote-deploy command classifier for The Hive deploy gate.

Pure stdlib. Inspects both raw and comment-stripped command text to defeat comment-stripper smuggling,
unwraps shell/env/package-runner wrappers, denies encoded PowerShell and sensitive env/SSH mutations,
flags runtime-constructed dynamic invocations for Alan, classifies mutating verbs in any argument
position, and runs a fail-closed unquoted-word final scan for remote/deploy tools.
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
ENV_ASSIGN_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r'\$env:' + SENSITIVE_ENV_RE + r'\s*=',
    r'\bset-item\b[^\n;|&]*?\benv:' + SENSITIVE_ENV_RE + r'\b',
    r'\bset\s+["\']?' + SENSITIVE_ENV_RE + r'\s*=',
    r'\bexport\s+' + SENSITIVE_ENV_RE + r'\s*=',
    r'(?:^|[;&|\n]\s*|\benv\s+)(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*' + SENSITIVE_ENV_RE + r'=',
    r'(?:>>?|\b(?:set-content|add-content|out-file|tee|cp|copy-item|mv|move-item|ni|new-item|'
    r'writealltext|writeallbytes|writealllines)\b|\bsed\b[^\n;&]*?-i\b)[^\n;|&]*?[\\/]\.ssh\b',
    r'\b(?:cd|sl|set-location)\b[^\n;|&]*?[\\/]\.ssh\b[^\n]*?[;&\n][^\n]*?\b'
    r'(?:set-content|add-content|out-file|ni|new-item|tee|>>?)',
))
DYNAMIC_TEXT_PATTERNS = (
    (re.compile(r'\[scriptblock\]\s*::\s*create\b', re.IGNORECASE), '[scriptblock]::Create'),
    (re.compile(r'(?:^|[;&|\n]\s*)&\s*(?:\$[A-Za-z_({\[]|\()', re.IGNORECASE), '& dynamic call operator'),
)
UNQUOTED_WORD_RE = re.compile(r'([&.]\s*)?(?:"([^"]*)"|\'([^\']*)\')|([^\s;|&(){}\[\],\'"]+)')
TOKEN_RE = re.compile(r'(?:"[^"]*"|\'[^\']*\'|[^\s"\']+|["\'])+')
POSIX_ASSIGN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
WIN_DRIVE_RE = re.compile(r'^[A-Za-z]:[\\/]')
REMOTE_RSYNC_RE = re.compile(r'^(?:rsync://|[^/\\:]+:)', re.IGNORECASE)
HTTP_MUTATE_RE = re.compile(r'^(?:post|put|patch|delete)$', re.IGNORECASE)
SHELL_META_RE = re.compile(r'[;|&><`\r\n]|\$\(')
SHELL_PIPE_RE = re.compile(r'\||<<<')
BASH_C_CLUSTER_RE = re.compile(r'^-[A-Za-z]*c$')
ENCODED_PS_FLAGS = frozenset(('-e', '-ec') + tuple('-' + 'encodedcommand'[:i] for i in range(2, 15)))
PS_CMD_FLAGS = frozenset(tuple('-' + 'command'[:i] for i in range(1, 8)) + ('--command',))
PS_VAL_FLAGS = frozenset('-windowstyle -w -executionpolicy -ep -inputformat -if -outputformat -of'.split())
IWR_METHOD_FLAGS = frozenset('-' + 'method'[:i] for i in range(2, 7))
IWR_BODY_FLAGS = frozenset(tuple('-' + 'body'[:i] for i in range(2, 5)) + tuple('-' + 'infile'[:i] for i in range(3, 7)))
DYNAMIC_HEADS = frozenset('iex invoke-expression set-alias new-alias'.split())
REMOTE_SHELL_BINS = frozenset('ssh scp sftp plink pscp psftp'.split())
ALWAYS_REMOTE_HEADS = frozenset('pct qm apply_migration enter-pssession new-pssession'.split())
F1_ALWAYS_DEPLOY_BINS = frozenset('ssh scp sftp plink pscp psftp pct qm wrangler supabase enter-pssession new-pssession'.split())
PS_REMOTE_FLAGS = frozenset('-computername -hostname -session -vmname -containerid -sshtransport'.split())
DOCKER_COMPOSE_MUTATE = frozenset('up down restart stop rm kill start pull build exec run create pause unpause'.split())
DOCKER_MUTATE = frozenset('run exec start stop restart rm rmi kill push build buildx deploy stack swarm service create pause unpause update'.split())
DOCKER_DIR_SUBS = frozenset('compose build buildx stack'.split())
WRANGLER_MUTATE = frozenset('deploy publish delete'.split())
WRANGLER_TWO = frozenset(tuple(p.split()) for p in (
    'pages deploy', 'd1 execute', 'secret put', 'secret delete', 'secret bulk',
    'kv:key put', 'kv:key delete', 'triggers deploy', 'queues create', 'queues delete'))
WRANGLER_THREE = frozenset(tuple(p.split()) for p in (
    'd1 migrations apply', 'kv key put', 'kv key delete', 'r2 object put', 'r2 object delete'))
WRANGLER_DIR = frozenset(('deploy', 'publish', 'pages deploy', 'd1 migrations apply', 'triggers deploy'))
SUPABASE_TWO = frozenset(tuple(p.split()) for p in (
    'db push', 'db reset', 'db remote', 'functions deploy', 'functions delete',
    'migration up', 'migration repair', 'secrets set', 'secrets unset', 'projects create', 'projects delete'))
SUPABASE_DIR = frozenset(('db push', 'db reset', 'functions deploy', 'migration up'))
SYSTEMCTL_MUTATE = frozenset(
    'restart stop start reload try-restart reload-or-restart enable disable mask unmask daemon-reload daemon-reexec poweroff reboot halt isolate'.split())
SCRIPT_RUNNERS = frozenset('npm pnpm yarn bun'.split())
DEPLOY_SCRIPTS = frozenset('deploy release publish migrate db:push'.split())
DEPLOY_SCRIPT_PREFIXES = ('deploy:', 'release:', 'migrate:')
CURL_LONG_DATA_FLAGS = frozenset('--data --data-raw --data-binary --data-urlencode --form --upload-file --json'.split())
WGET_DATA_FLAGS = frozenset('--post-data --post-file --body-data --body-file'.split())
IWR_BINS = frozenset('iwr irm invoke-webrequest invoke-restmethod'.split())
PKG_RUNNERS = frozenset('npx bunx pnpx dlx'.split())
SHELL_BINS = frozenset('sh bash pwsh powershell cmd'.split())
WRAPPER_VAL_FLAGS = {
    'sudo': ('-u', '-g', '-C', '-p'), 'nohup': (), 'env': ('-u', '-C', '-S'),
    'timeout': ('-k', '-s', '--signal', '--kill-after'), 'xargs': ('-I', '-n', '-P', '-L', '-d', '-E'),
    'wsl': ('-d', '--distribution', '-u', '--user', '--cd'),
}
SUB_VAL_FLAGS = {
    'docker': ('-f', '--file', '-p', '--project-name', '--project-directory', '--env-file', '--profile', '-l', '--log-level'),
    'wrangler': ('-c', '--config', '-e', '--env', '--cwd', '--name'),
    'supabase': ('--workdir', '--project-ref', '--db-url', '--profile', '-p'),
    'systemctl': ('-h', '--host', '-m', '--machine', '--root', '-t', '--type', '-p', '--property'),
    'npm': ('--prefix', '-c', '--cwd', '-w', '--workspace', '--filter', '--dir'),
}


def base_cmd(token: str) -> str:
    cleaned = token.strip().strip('"\'').replace('\\', '/').rsplit('/', 1)[-1].lower()
    for suffix in ('.exe', '.cmd', '.bat', '.ps1'):
        cleaned = cleaned.removesuffix(suffix)
    return cleaned


def unquote_token(token: str) -> str:
    t = token.strip()
    return t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t


def has_ambiguous_quoting(raw: str) -> Optional[str]:
    '''Detects unbalanced quotes, escaped quotes, backtick escapes, PowerShell <# #> comments, and mid-word #.'''
    text = str(raw or '')
    quote, i, n = None, 0, len(text)
    while i < n:
        ch = text[i]
        if quote is None:
            if (ch == '<' and i + 1 < n and text[i + 1] == '#') or (ch == '#' and i + 1 < n and text[i + 1] == '>'):
                return 'PowerShell block comment (<# ... #>) is ambiguous'
            if ch == '`' and i + 1 < n and (text[i + 1] in ('"', "'") or text[i + 1].isalnum() or text[i + 1] == '_'):
                return 'backtick escaping in command is ambiguous'
            if ch == '#' and i > 0 and not text[i - 1].isspace() and text[i - 1] not in (';', '|', '&'):
                return 'mid-word # outside quotes is ambiguous'
            if ch in ('"', "'"):
                quote = ch
        elif quote == '"':
            if ch in ('`', '\\') and i + 1 < n and text[i + 1] == '"':
                return 'escaped quote inside double-quoted string is ambiguous'
            quote = None if ch == '"' else quote
        elif ch == "'":
            quote = None
        i += 1
    return 'unbalanced quote in command' if quote is not None else None


def raw_contains_deploy_token(raw: str) -> bool:
    return bool(RAW_DEPLOY_TOKEN_RE.search(re.sub(r'`', '', str(raw or ''))))


def _unquoted_words(text: str) -> List[str]:
    '''Extracts words outside quotes, plus &"cmd" / ."cmd" call-operator targets.'''
    return [m.group(4) or (m.group(2) or m.group(3))
            for m in UNQUOTED_WORD_RE.finditer(text) if m.group(4) or (m.group(1) and (m.group(2) or m.group(3)))]


def split_statements(cmd: str) -> List[str]:
    '''Splits cmd on unquoted separators and PowerShell grouping chars (; && || | newline ( ) { }).'''
    stmts, buf, quote, i, n = [], [], None, 0, len(cmd)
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


def tokenize(stmt: str) -> List[str]:
    return TOKEN_RE.findall(stmt)


def _skip_flags(tokens: Sequence[str], idx: int, vflags: Sequence[str], lower: bool = True) -> int:
    while idx < len(tokens) and tokens[idx].startswith('-'):
        idx += 2 if (tokens[idx].lower() if lower else tokens[idx]) in vflags else 1
    return idx


def _non_flag_args(lows: Sequence[str], val_flags: Sequence[str]) -> List[str]:
    out, i, n = [], 0, len(lows)
    while i < n:
        if lows[i].startswith('-'):
            i += 2 if lows[i] in val_flags and i + 1 < n else 1
        else:
            out.append(lows[i])
            i += 1
    return out


def _is_encoded_ps(tokens: Sequence[str]) -> Optional[str]:
    if not tokens or base_cmd(tokens[0]) not in ('powershell', 'pwsh'):
        return None
    return next(('encoded PowerShell flag (%s) is forbidden by the remote deploy gate' % tok
                 for tok in tokens[1:] if unquote_token(tok).lower().split(':', 1)[0].split('=', 1)[0] in ENCODED_PS_FLAGS), None)


def _expand_str(parts: Sequence[str], depth: int) -> List[List[str]]:
    return [t for sub in split_statements(' '.join(unquote_token(p) for p in parts))
            for t in _unwrap_tokens(tokenize(sub), depth + 1)]


def _unwrap_tokens(tokens: List[str], depth: int = 0) -> List[List[str]]:
    if not tokens or depth > 6:
        return []
    out, t0 = [tokens], tokens[0]
    if t0 in ('&', '.', '@') and len(tokens) > 1:
        return out + _unwrap_tokens(tokens[1:], depth + 1)
    if len(t0) > 1 and t0[0] in ('&', '.', '@') and t0[1] in ('"', "'"):
        return out + _unwrap_tokens([t0[1:]] + tokens[1:], depth + 1)
    if POSIX_ASSIGN_RE.match(unquote_token(t0)):
        idx = next((i for i, t in enumerate(tokens) if not POSIX_ASSIGN_RE.match(unquote_token(t))), len(tokens))
        return out + _unwrap_tokens(tokens[idx:], depth + 1)
    head = base_cmd(t0)
    if head in WRAPPER_VAL_FLAGS:
        idx, vflags = 1, WRAPPER_VAL_FLAGS[head]
        while idx < len(tokens) and (tokens[idx].startswith('-') or (head == 'env' and '=' in unquote_token(tokens[idx]))):
            if head == 'wsl' and tokens[idx] in ('--', '-e', '--exec'):
                idx += 1
                break
            idx += 2 if tokens[idx] in vflags else 1
        return out + _unwrap_tokens(tokens[idx + (1 if head == 'timeout' else 0):], depth + 1)
    if head in ('start-process', 'saps', 'start'):
        exe, args_val, i = None, [], 1
        while i < len(tokens):
            low = tokens[i].lower()
            if low in ('-filepath', '-path') and i + 1 < len(tokens):
                exe, i = unquote_token(tokens[i + 1]), i + 2
            elif low in ('-argumentlist', '-args') and i + 1 < len(tokens):
                args_val, i = tokenize(unquote_token(tokens[i + 1])), i + 2
            else:
                exe = unquote_token(tokens[i]) if (not tokens[i].startswith('-') and exe is None) else exe
                i += 1
        return out + (_unwrap_tokens([exe] + args_val, depth + 1) if exe else [])
    if head in PKG_RUNNERS or (head in SCRIPT_RUNNERS and len(tokens) > 1):
        pkg_flags = ('-p', '--package', '-c', '--call')
        idx = _skip_flags(tokens, 1, SUB_VAL_FLAGS['npm'] if head in SCRIPT_RUNNERS else pkg_flags)
        if head in PKG_RUNNERS:
            return out + _unwrap_tokens(tokens[idx:], depth + 1)
        if idx < len(tokens) and tokens[idx].lower() in ('exec', 'x', 'dlx'):
            return out + _unwrap_tokens(tokens[_skip_flags(tokens, idx + 1, pkg_flags, lower=False):], depth + 1)
        if idx < len(tokens) and base_cmd(tokens[idx]) in F1_ALWAYS_DEPLOY_BINS:
            return out + _unwrap_tokens(tokens[idx:], depth + 1)
    if head in ('cmd', 'bash', 'sh'):
        pred = (lambda t: t.lower() in ('/c', '/k')) if head == 'cmd' else BASH_C_CLUSTER_RE.match
        idx = next((i + 1 for i, t in enumerate(tokens[1:], 1) if pred(t)), None)
        return out + (_expand_str(tokens[idx:], depth) if idx and idx < len(tokens) else [])
    if head in ('powershell', 'pwsh'):
        idx = 1
        while idx < len(tokens):
            low = unquote_token(tokens[idx]).lower()
            if low in PS_CMD_FLAGS and idx + 1 < len(tokens):
                return out + _expand_str(tokens[idx + 1:], depth)
            if not low.startswith('-'):
                return out + _expand_str(tokens[idx:], depth)
            idx += 2 if low in PS_VAL_FLAGS else 1
    return out


def _hit(verb: str, tokens: List[str], dir_dep: bool = False, is_ssh: bool = False) -> dict:
    return {'verb': verb, 'dir_dependent': dir_dep, 'is_ssh': is_ssh, 'tokens': tokens}


def _res(kind: str, detail: str = '', cmds: Optional[List[dict]] = None, ssh: Optional[List[str]] = None) -> Dict[str, object]:
    return {'kind': kind, 'detail': detail, 'commands': cmds or [], 'single_ssh_tokens': ssh}


def _match_sub(subs: Sequence[str], singles: frozenset, pairs: frozenset, triples: frozenset) -> Optional[str]:
    for i in range(len(subs)):
        for size, table in ((3, triples), (2, pairs)):
            if tuple(subs[i:i + size]) in table:
                return ' '.join(subs[i:i + size])
        if subs[i] in singles:
            return subs[i]
    return None


def _curl_mutates(args: Sequence[str], lows: Sequence[str]) -> bool:
    for i, (ra, la) in enumerate(zip(args, lows, strict=True)):
        if la in CURL_LONG_DATA_FLAGS or la.startswith(('--data=', '--data-raw=', '--data-binary=', '--data-urlencode=',
                                                        '--form=', '--upload-file=', '--json=')):
            return True
        if (la == '--request' and i + 1 < len(lows) and HTTP_MUTATE_RE.match(lows[i + 1])) or (
                la.startswith('--request=') and HTTP_MUTATE_RE.match(la.split('=', 1)[1])):
            return True
        if ra.startswith('-') and not ra.startswith('--') and len(ra) >= 2:
            for j, ch in enumerate(ra[1:], 1):
                if ch in ('d', 'F', 'T'):
                    return True
                if ch == 'X':
                    val = ra[j + 1:] if j + 1 < len(ra) else (args[i + 1] if i + 1 < len(args) else '')
                    if HTTP_MUTATE_RE.match(val):
                        return True
                    break
    return False


def _classify_one(tokens: List[str]) -> Optional[dict]:
    if not tokens:
        return None
    head, args = base_cmd(tokens[0]), [unquote_token(t) for t in tokens[1:]]
    lows = [a.lower() for a in args]
    if head in REMOTE_SHELL_BINS:
        return _hit(head, tokens, is_ssh=(head == 'ssh'))
    if head == 'rsync' and any(REMOTE_RSYNC_RE.match(a) and not WIN_DRIVE_RE.match(a) for a in args):
        return _hit('rsync', tokens)
    if head in ALWAYS_REMOTE_HEADS:
        return _hit(head, tokens)
    if head in ('invoke-command', 'icm') and any(a.split(':', 1)[0] in PS_REMOTE_FLAGS for a in lows):
        return _hit('invoke-command', tokens)
    if head in ('copy-item', 'cpi') and any(a.split(':', 1)[0] in ('-tosession', '-fromsession') for a in lows):
        return _hit('copy-item', tokens)
    if head == 'docker-compose':
        verb = next((s for s in _non_flag_args(lows, SUB_VAL_FLAGS['docker']) if s in DOCKER_COMPOSE_MUTATE), None)
        return _hit('docker-compose ' + verb, tokens, dir_dep=True) if verb else None
    if head == 'docker':
        remote = any(ra == '-H' or ra.startswith('-H=') or la in ('--host', '-c', '--context')
                     or la.startswith(('--host=', '--context=')) for ra, la in zip(args, lows, strict=True))
        subs = _non_flag_args(lows, SUB_VAL_FLAGS['docker'])
        if 'context' in subs and any(s in ('use', 'create', 'rm', 'update') for s in subs):
            return _hit('docker context', tokens)
        if 'compose' in subs:
            csub = next((s for s in subs[subs.index('compose') + 1:] if s in DOCKER_COMPOSE_MUTATE), None)
            return _hit('docker compose ' + (csub or 'remote'), tokens, dir_dep=True) if (remote or csub) else None
        dsub = next((s for s in subs if s in DOCKER_MUTATE), None)
        if remote or dsub or (any(s in ('network', 'volume', 'system', 'container') for s in subs)
                              and any(s in ('create', 'rm', 'prune') for s in subs)):
            return _hit('docker ' + (dsub or 'remote'), tokens, dir_dep=bool(dsub in DOCKER_DIR_SUBS))
    if head == 'wrangler':
        verb = _match_sub(_non_flag_args(lows, SUB_VAL_FLAGS['wrangler']), WRANGLER_MUTATE, WRANGLER_TWO, WRANGLER_THREE)
        return _hit('wrangler ' + verb, tokens, dir_dep=(verb in WRANGLER_DIR)) if verb else None
    if head == 'supabase':
        verb = _match_sub(_non_flag_args(lows, SUB_VAL_FLAGS['supabase']), frozenset(('link',)), SUPABASE_TWO, frozenset())
        return _hit('supabase ' + verb, tokens, dir_dep=(verb in SUPABASE_DIR)) if verb else None
    if head == 'systemctl':
        remote = any(ra.startswith(('-H', '-M')) or la in ('--host', '--machine')
                     or la.startswith(('--host=', '--machine=')) for ra, la in zip(args, lows, strict=True))
        verb = next((s for s in _non_flag_args(lows, SUB_VAL_FLAGS['systemctl']) if s in SYSTEMCTL_MUTATE), None)
        return _hit('systemctl ' + (verb or 'remote'), tokens) if (remote or verb) else None
    if head == 'curl' and _curl_mutates(args, lows):
        return _hit('curl', tokens)
    if head == 'wget' and any(a.split('=', 1)[0] in WGET_DATA_FLAGS
                              or (a.startswith('--method=') and HTTP_MUTATE_RE.match(a.split('=', 1)[1])) for a in lows):
        return _hit('wget', tokens)
    if head in IWR_BINS and any(
            p[0] in IWR_BODY_FLAGS or (p[0] in IWR_METHOD_FLAGS and HTTP_MUTATE_RE.match(
                p[1] if len(p) > 1 else (lows[i + 1] if i + 1 < len(lows) else '')))
            for i, a in enumerate(lows) for p in (re.split(r'[:=]', a, maxsplit=1),)):
        return _hit(head, tokens)
    if head in SCRIPT_RUNNERS:
        subs = _non_flag_args(lows, SUB_VAL_FLAGS['npm'])
        if 'publish' in subs:
            return _hit(head + ' publish', tokens, dir_dep=True)
        for i, s in enumerate(subs):
            if s in ('run', 'run-script') and i + 1 < len(subs) and (
                    subs[i + 1] in DEPLOY_SCRIPTS or subs[i + 1].startswith(DEPLOY_SCRIPT_PREFIXES)):
                return _hit(head + ' run ' + subs[i + 1], tokens, dir_dep=True)
        if head != 'npm' and subs and (subs[0] in DEPLOY_SCRIPTS or subs[0].startswith(DEPLOY_SCRIPT_PREFIXES)):
            return _hit(head + ' ' + subs[0], tokens, dir_dep=True)
    return None


def classify_commands(raw_cmdline: str) -> Dict[str, object]:
    '''Classifies raw_cmdline across raw and stripped views; fails closed on ambiguous quoting and unquoted verbs.'''
    raw = str(raw_cmdline or '')
    amb = has_ambiguous_quoting(raw)
    if amb and raw_contains_deploy_token(raw):
        return _res('AMBIGUOUS', amb)
    views, all_tokens, seen = [raw, strip_shell_comments(raw)], [], set()
    for view in views:
        for pat in ENV_ASSIGN_PATTERNS:
            m = pat.search(view)
            if m:
                return _res('DENY_ENV', 'mutating sensitive remote/SSH config or env (%s) is forbidden' % m.group(0).strip())
        for stmt in split_statements(view):
            for tok_list in _unwrap_tokens(tokenize(stmt)):
                key = tuple(tok_list)
                if key not in seen:
                    seen.add(key)
                    all_tokens.append(tok_list)
    enc = next((msg for msg in (_is_encoded_ps(t) for t in all_tokens) if msg), None)
    if enc:
        return _res('DENY_ENCODED', enc)
    matched = [item for item in (_classify_one(t) for t in all_tokens) if item is not None]
    if not matched and SHELL_PIPE_RE.search(raw) and raw_contains_deploy_token(raw) and any(
            t and base_cmd(t[0]) in SHELL_BINS for t in all_tokens):
        matched.append(_hit('shell-pipe-deploy', []))
    if not matched:
        matched = [_hit(c, [w], dir_dep=(c in ('wrangler', 'supabase')), is_ssh=(c == 'ssh'))
                   for v in views for w in _unquoted_words(v)
                   for c in (base_cmd(w.strip('(){}@&."\' ')),) if c in F1_ALWAYS_DEPLOY_BINS]
    if matched:
        top = tokenize(raw.strip()) if (amb is None and not SHELL_META_RE.search(raw)) else []
        single_ssh = top if (top and base_cmd(top[0]) == 'ssh' and len(matched) == 1 and matched[0]['is_ssh']) else None
        return _res('DEPLOY', ', '.join(dict.fromkeys(m['verb'] for m in matched)), matched, single_ssh)
    dyn_txt = next((label for v in views for p, label in DYNAMIC_TEXT_PATTERNS if p.search(v)), None)
    if dyn_txt:
        return _res('DYNAMIC_FORCE_ASK', 'dynamic shell construct (%s) cannot be statically verified' % dyn_txt)
    dyn = next((t[0] for t in all_tokens if t and base_cmd(t[0]) in DYNAMIC_HEADS), None)
    if dyn:
        return _res('DYNAMIC_FORCE_ASK', 'dynamic shell command (%s) cannot be statically verified' % dyn)
    return _res('NONE')
