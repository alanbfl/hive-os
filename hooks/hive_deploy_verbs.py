'''Static regex, tool-verb, and CLI-flag tables for The Hive remote deploy lexer.

Pure stdlib data module imported by hooks/hive_shell_lex.py to keep lexical parsing
and verb catalogs decoupled and well under the 400-line module ceiling.
'''
from __future__ import annotations

import re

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
CMD_VAR_EXP_RE = re.compile(r'%[^%\s]+%|![^!\s]+!')
BASH_VAR_HEAD_RE = re.compile(r'(?:^|[;&|\n({]\s*)"?\$[A-Za-z_{]')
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
DEPLOY_HEADS = (
    REMOTE_SHELL_BINS | ALWAYS_REMOTE_HEADS | F1_ALWAYS_DEPLOY_BINS | IWR_BINS | SCRIPT_RUNNERS
    | frozenset('rsync docker docker-compose systemctl curl wget invoke-command icm copy-item cpi'.split())
)
KNOWN_COMMAND_HEADS = (
    DEPLOY_HEADS | PKG_RUNNERS | SHELL_BINS | DYNAMIC_HEADS
    | frozenset(WRAPPER_VAL_FLAGS) | frozenset(('start-process', 'saps', 'start'))
)
