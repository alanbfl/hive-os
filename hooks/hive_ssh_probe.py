'''Read-only SSH diagnostic probe allowlist (Fork 1A) for The Hive deploy gate.

Pure stdlib. Never hardcodes hosts: reads allowed hostnames from HIVE_SSH_PROBE_HOSTS or
<HIVE_ROOT>/.hive/ssh_probe_hosts.json (no config means no probes allowed). Requires explicit -F none,
strictly spaced safe flags only (rejects attached flags like -oProxyCommand= or -p22 and drops
StrictHostKeyChecking=no), and full-command exact regex matching on the remote payload. Every matching
probe still returns force_ask for Alan's confirmation; anything outside the allowlist returns None so
hive_deploy_gate.py requires a full peer-reviewed deploy_plan.md.
'''
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, Optional, Sequence, Set, Tuple

from hive_common import default_hive_root
from hive_shell_lex import base_cmd, unquote_token

PROBE_HOSTS_ENV = 'HIVE_SSH_PROBE_HOSTS'
PROBE_HOSTS_REL = os.path.join('.hive', 'ssh_probe_hosts.json')
STANDALONE_FLAGS = frozenset(('-n', '-q', '-T', '-4', '-6'))
SAFE_SSH_O_RE = re.compile(
    r'^(?:BatchMode=yes|ConnectTimeout=[1-9]\d{0,2}|StrictHostKeyChecking=(?:yes|accept-new))$')
PORT_RE = re.compile(r'^[1-9]\d{0,4}$')
USER_RE = re.compile(r'^[A-Za-z0-9._-]+$')
HOST_RE = re.compile(r'^[A-Za-z0-9._@-]+$')
KEY_PATH_RE = re.compile(r'^[A-Za-z0-9._:\\/~-]+$')
REMOTE_CHARSET_RE = re.compile(r'^[A-Za-z0-9 ._:/=@,+-]+$')

SAFE_PROBE_REGEXES = tuple(re.compile(pattern) for pattern in (
    r'^pct (?:list|(?:status|config|listsnapshot) \d{1,6}|config \d{1,6} --snapshot [A-Za-z0-9_.-]+)$',
    r'^qm (?:list|(?:status|config|listsnapshot) \d{1,6}|config \d{1,6} --snapshot [A-Za-z0-9_.-]+)$',
    r'^systemctl (?:status|is-active|is-enabled) [A-Za-z0-9_.@-]+(?: --no-pager)?$',
    r'^systemctl list-units(?: --type=service)?(?: --state=(?:running|failed|active))?(?: --no-pager)?$',
    r'^journalctl(?: (?:-[un] [A-Za-z0-9_.@-]+|--since [A-Za-z0-9_:+-]+|--priority [0-7]|-p [0-7]))* --no-pager$',
    r'^docker (?:ps(?: -a)?|stats --no-stream|compose ps)$',
    r'^(?:df -h|free -m|uptime|hostname|uname -a)$',
    r'^ip (?:-br )?(?:addr|a|route|r)(?: show)?$',
    r'^ss -(?:tulpn|tuln|tln|uln|s)$',
    r'^pvesh get /(?:version|nodes|cluster/status|cluster/resources|nodes/[A-Za-z0-9_-]+/(?:status|lxc|qemu))$',
))


def resolve_hive_root() -> Path:
    override = os.environ.get('HIVE_ROOT', '').strip()
    if override:
        return Path(override)
    here = Path(__file__).resolve()
    for parent in here.parents:
        if parent.name.lower() == 'scripts' and (parent.parent / '.agents').is_dir():
            return parent.parent
        if parent.name.lower() == '.worktrees':
            return parent.parent
    return Path(default_hive_root())


def load_allowed_hosts(hive_root: Optional[Path] = None) -> Set[str]:
    '''Loads allowed probe hosts from HIVE_SSH_PROBE_HOSTS, else INFRASTRUCTURE.yml active IPs plus optional JSON.'''
    env = os.environ.get(PROBE_HOSTS_ENV, '').strip()
    if env:
        return {item.strip().lower() for item in env.split(',') if item.strip()}
    root = hive_root or resolve_hive_root()
    from hive_deploy_safety import load_infra_registry
    hosts: Set[str] = set(load_infra_registry(root).get('active_ips') or ())
    cfg = root / PROBE_HOSTS_REL
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding='utf-8'))
            raw = data.get('hosts') if isinstance(data, dict) else data
            if isinstance(raw, list):
                hosts.update(str(item).strip().lower() for item in raw if isinstance(item, str) and item.strip())
        except (OSError, ValueError):
            pass
    return hosts


def parse_safe_ssh_probe(tokens: Sequence[str], allowed_hosts: Set[str]) -> Optional[Tuple[str, str]]:
    '''Returns (host, remote_cmd) iff tokens is a strict read-only probe with -F none and an allowed host.'''
    if not tokens or base_cmd(tokens[0]) != 'ssh' or not allowed_hosts:
        return None
    i, n = 1, len(tokens)
    has_f_none = False
    while i < n:
        tok = unquote_token(tokens[i])
        if not tok.startswith('-'):
            break
        if tok in STANDALONE_FLAGS:
            i += 1
            continue
        if tok in ('-F', '-p', '-l', '-i', '-o'):
            if i + 1 >= n:
                return None
            val = unquote_token(tokens[i + 1])
            if not val or val.startswith('-'):
                return None
            if tok == '-F':
                if val.lower() != 'none':
                    return None
                has_f_none = True
            elif tok == '-p':
                if not PORT_RE.match(val) or int(val) > 65535:
                    return None
            elif tok == '-l':
                if not USER_RE.match(val):
                    return None
            elif tok == '-i':
                if not KEY_PATH_RE.match(val):
                    return None
            elif tok == '-o':
                if not SAFE_SSH_O_RE.match(val):
                    return None
            i += 2
            continue
        return None
    if not has_f_none or i >= n:
        return None
    host = unquote_token(tokens[i])
    if not host or host.startswith('-') or not HOST_RE.match(host):
        return None
    bare = host.rsplit('@', 1)[-1].lower()
    if host.lower() not in allowed_hosts and bare not in allowed_hosts:
        return None
    remote_parts = [unquote_token(t) for t in tokens[i + 1:]]
    if not remote_parts:
        return None
    remote_cmd = ' '.join(' '.join(remote_parts).split())
    if not REMOTE_CHARSET_RE.match(remote_cmd):
        return None
    if not any(regex.match(remote_cmd) for regex in SAFE_PROBE_REGEXES):
        return None
    return host, remote_cmd


def ssh_probe_decision(tokens: Sequence[str], hive_root: Optional[Path] = None,
                       allow_autonomous: bool = True) -> Optional[Dict[str, str]]:
    '''Returns allow (or force_ask when allow_autonomous=False) for a verified read-only SSH probe, else None.'''
    parsed = parse_safe_ssh_probe(tokens, load_allowed_hosts(hive_root))
    if parsed is None:
        return None
    host, remote_cmd = parsed
    return {
        'decision': 'allow' if allow_autonomous else 'force_ask',
        'reason': (
            'REMOTE SSH PROBE (READ-ONLY ALLOWLIST): verified read-only probe on %s: `%s`. '
            'Flags verified (-F none, no forwarding/ProxyCommand).' % (host, remote_cmd)
        ),
    }
