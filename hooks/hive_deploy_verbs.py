'''Static regex, tool-verb, and CLI-flag tables for The Hive remote deploy lexer.

Pure stdlib data module imported by hooks/hive_shell_lex.py to keep lexical parsing
and verb catalogs decoupled and well under the 400-line module ceiling.
'''
from __future__ import annotations

import fnmatch
import re
from typing import Optional, Sequence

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
    r'writealltext|writeallbytes|writealllines)\b|(?:^|\s)(?:-o|--output|--output-document|-outfile)(?=[\s:=~./\\$])'
    r'|\bsed\b[^\n;&]*?-i\b)[^\n;|&]*?'
    r'(?:[\\/]\.ssh\b|(?:[\\/]|[\s"\'])[._]curlrc\b|(?:[\\/]|[\s"\'])\.wgetrc\b)',
    r'\b(?:cd|sl|set-location)\b[^\n;|&]*?[\\/]\.ssh\b[^\n]*?[;&\n][^\n]*?\b'
    r'(?:set-content|add-content|out-file|ni|new-item|tee|>>?)',
))
DYNAMIC_TEXT_PATTERNS = (
    (re.compile(r'\[scriptblock\]\s*::\s*create\b', re.IGNORECASE), '[scriptblock]::Create'),
    (re.compile(r'(?:^|[;&|\n({]\s*)[&.]\s*(?:\$[A-Za-z_({\[]|\()', re.IGNORECASE), '&/. dynamic call operator'),
    (re.compile(r'(?:^|[;&|\n({]\s*)[&.]\s*"[^"]*\$[^"]*"', re.IGNORECASE), '&/. interpolated call operator'),
    (re.compile(r'\]\s*::\s*start\s*\(|\bprocessstartinfo\b', re.IGNORECASE), '.NET Process.Start / ProcessStartInfo'),
)
TOKEN_RE = re.compile(r'(?:"[^"]*"|\'[^\']*\'|[^\s"\']+|["\'])+')
POSIX_ASSIGN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
WIN_DRIVE_RE = re.compile(r'^[A-Za-z]:[\\/]')
REMOTE_RSYNC_RE = re.compile(r'^(?:rsync://|[^/\\:]+:)', re.IGNORECASE)
HTTP_MUTATE_RE = re.compile(r'^(?:post|put|patch|delete)$', re.IGNORECASE)
SHELL_META_RE = re.compile(r'[;|&><`\r\n]|\$\(')
SHELL_PIPE_RE = re.compile(r'\||<<<')
BASH_C_CLUSTER_RE = re.compile(r'^-[A-Za-z]*c$')
CMD_VAR_EXP_RE = re.compile(r'%[^%\s]+%|![^!\s]+!|%%?[A-Za-z~]')
BASH_VAR_HEAD_RE = re.compile(r'(?:^|[;&|\n({]\s*)"?\$[\'"A-Za-z_{(]')
ENCODED_PS_FLAGS = frozenset(('-e', '-ec') + tuple('-' + 'encodedcommand'[:i] for i in range(2, 15)))
PS_CMD_FLAGS = frozenset(tuple('-' + 'command'[:i] for i in range(1, 8)) + ('--command',))
PS_VAL_FLAGS = frozenset('-windowstyle -w -executionpolicy -ep -inputformat -if -outputformat -of'.split())
IWR_METHOD_FLAGS = frozenset('-' + 'method'[:i] for i in range(2, 7))
IWR_CUSTOM_METHOD_FLAGS = frozenset('-' + 'custommethod'[:i] for i in range(2, 13))
IWR_BODY_FLAGS = frozenset(
    tuple('-' + 'body'[:i] for i in range(2, 5))
    + tuple('-' + 'infile'[:i] for i in range(3, 7))
    + tuple('-' + 'form'[:i] for i in range(2, 5))
)
IWR_READ_METHODS = frozenset(('get', 'head', 'options'))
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
CURL_LONG_DATA_FLAGS = frozenset(
    '--data --data-raw --data-binary --data-urlencode --data-ascii --form --form-string --upload-file --json'.split())
WGET_DATA_PREFIXES = ('--post-d', '--post-f', '--body-d', '--body-f')
WGET_METHOD_FLAGS = frozenset('--' + 'method'[:i] for i in range(2, 7))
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
DEPLOY_HEADS = (
    REMOTE_SHELL_BINS | ALWAYS_REMOTE_HEADS | F1_ALWAYS_DEPLOY_BINS | IWR_BINS | SCRIPT_RUNNERS
    | frozenset('rsync docker docker-compose systemctl curl wget invoke-command icm copy-item cpi'.split())
)
KNOWN_COMMAND_HEADS = (
    DEPLOY_HEADS | PKG_RUNNERS | SHELL_BINS | DYNAMIC_HEADS
    | frozenset(WRAPPER_VAL_FLAGS) | frozenset(('start-process', 'saps', 'start'))
)
GLOB_SUFFIX_RE = re.compile(r'\.(?:exe|cmd|bat|ps1|\*)$')
SORTED_F1_BINS = tuple(sorted(F1_ALWAYS_DEPLOY_BINS))
SORTED_DEPLOY_HEADS = tuple(sorted(DEPLOY_HEADS))


def is_whole_quoted(tok: str) -> bool:
    return len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'") and tok[0] not in tok[1:-1]


def clean_head(text: str) -> str:
    s = re.sub(r'["\'`^]', '', text.strip()).lower()
    for suffix in ('.exe', '.cmd', '.bat', '.ps1'):
        s = s.removesuffix(suffix)
    return s


def base_cmd(token: str) -> str:
    '''Normalizes command heads across Windows paths and shell escapes (quotes, backticks, carets, backslash).'''
    raw = token.strip()
    path_cand = clean_head(raw.replace('\\', '/').rsplit('/', 1)[-1])
    if path_cand in DEPLOY_HEADS:
        return path_cand
    esc_cand = clean_head(re.sub(r'\\([A-Za-z])', r'\1', raw).rsplit('/', 1)[-1])
    return esc_cand if (esc_cand in DEPLOY_HEADS or esc_cand in KNOWN_COMMAND_HEADS) else path_cand


def unquote_token(token: str) -> str:
    t = token.strip()
    return t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t


def deescape_arg(token: str) -> str:
    t = token.strip()
    if is_whole_quoted(t):
        return t[1:-1]
    cleaned = re.sub(r'["\'`^]', '', t)
    return re.sub(r'\\([A-Za-z])', r'\1', cleaned) if (not WIN_DRIVE_RE.match(cleaned) and '/' not in cleaned) else cleaned


def match_deploy_glob(token: str, is_head: bool = False) -> Optional[str]:
    '''Matches globbed head/path/exe tokens (*, ?, [) against deploy binaries; skips bare non-paths and catch-alls.'''
    raw = token.strip().strip('"\'(){}@& ')
    if not raw or not any(ch in raw for ch in ('*', '?', '[')):
        return None
    low_raw = raw.lower()
    if not (is_head or '\\' in raw or '/' in raw or low_raw.endswith(('.exe', '.cmd', '.bat', '.ps1'))):
        return None
    base = re.sub(r'["\'`^]', '', raw.replace('\\', '/').rsplit('/', 1)[-1]).lower()
    base = GLOB_SUFFIX_RE.sub('', base)
    if not base or base in ('*', '**', '?', '*.*'):
        return None
    for candidate in SORTED_F1_BINS:
        if fnmatch.fnmatchcase(candidate, base):
            return candidate
    for candidate in SORTED_DEPLOY_HEADS:
        if fnmatch.fnmatchcase(candidate, base):
            return candidate
    return None


TRANSFER_VAL_FLAGS = frozenset(('-f', '-p', '-i', '-o', '-c', '-l', '-s', '-j', '-d', '-e', '--rsh', '--exclude',
                                '--include', '--port', '--bwlimit', '--chmod', '--chown'))


def has_relative_local_path(args: Sequence[str]) -> bool:
    '''True when a transfer command (scp/pscp/rsync) passes a relative local path argument.'''
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg == '--':
            continue
        if arg.startswith('-'):
            low = arg.lower()
            if '=' not in low and low in TRANSFER_VAL_FLAGS:
                skip = True
            continue
        if REMOTE_RSYNC_RE.match(arg) and not WIN_DRIVE_RE.match(arg):
            continue
        if not (arg.startswith(('/', '~')) or WIN_DRIVE_RE.match(arg)):
            return True
    return False
