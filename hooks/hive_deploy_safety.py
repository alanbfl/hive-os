'''Deploy safety brick for The Hive Peer Team: registry-driven homelab hosts/guests from INFRASTRUCTURE.yml,
5-class irreversible remote-action stop list (Classes A-E), live AUTO_SNAPSHOT verification via read-only
pct/qm listsnapshot, and non-freezing autonomous PARKED_FOR_ALAN conversion. Stdlib only.
'''
from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from hive_common import deny
from hive_shell_text import split_statements_all

DEPLOY_LEDGER_NAME = 'deploy_ledger.jsonl'
DEPLOY_LEDGER_REL = os.path.join('.scratchpad', DEPLOY_LEDGER_NAME)
NO_FREEZE_ENV = 'HIVE_AUTONOMOUS_NO_FREEZE'
PARKED_HEAD = 'PARKED_FOR_ALAN: '
PARKED_TAIL = ' Record it in TASKS.md, do not retry, continue with the next task.'
SNAPSHOT_PROBE_TIMEOUT = 8
TOP_KEY_RE = re.compile(r'^([A-Za-z0-9_]+):\s*$')
ITEM_START_RE = re.compile(r'^(\s+)-\s+([A-Za-z0-9_]+):\s*(.*)$')
ITEM_FIELD_RE = re.compile(r'^(\s+)([A-Za-z0-9_]+):\s*(.*)$')
IPV4_RE = re.compile(r'^\d{1,3}(?:\.\d{1,3}){3}$')
SNAP_TARGET_RE = re.compile(r'\b(qm|pct)\s+snapshot\s+(\d+)\s+([A-Za-z0-9_.-]+)', re.IGNORECASE)
SNAPTIME_RE = re.compile(r'^\s*snaptime\s*:\s*(\d+)\s*$', re.MULTILINE)
DELSNAPSHOT_RE = re.compile(r'\b(?:qm|pct)\s+delsnapshot\s+(\d+)\s+([A-Za-z0-9_.-]+)', re.IGNORECASE)
ROLLBACK_RE = re.compile(r'\b(?:qm|pct)\s+rollback\s+(\d+)\b', re.IGNORECASE)
NESTED_HOP_RE = re.compile(r'\b(?:ssh|plink|pct|qm|pvesh|pvesm|pveproxy|pve-cluster|corosync)\b', re.IGNORECASE)
SSH_VAL_FLAGS = frozenset(('-F', '-p', '-l', '-i', '-o', '-c', '-J', '-W', '-b', '-e', '-m', '-S', '-D', '-L', '-R',
                           '-E', '-I', '-O', '-Q', '-B', '-w'))
TRANSFER_BINS = frozenset(('scp', 'pscp', 'rsync', 'sftp'))
TRANSFER_VAL_FLAGS = frozenset(('-F', '-P', '-i', '-o', '-c', '-l', '-S', '-J', '-D', '-b', '-B', '-R', '-s', '-e',
                                '-T', '-pw', '--rsh', '--exclude', '--include', '--port', '--bwlimit', '--chmod',
                                '--chown', '--files-from', '--temp-dir', '--backup-dir'))
URI_DEST_RE = re.compile(r'^(?:scp|sftp|rsync)://(?:[^@/]+@)?(\[[^\]]+\]|[^/:]+)(?::\d+)?(/.*)?$', re.I)
REMOTE_DEST_RE = re.compile(r'^(?:[^@:/\\]+@)?(\[[^\]]+\]|[^:/\\]+):(.*)$')
WIN_DRIVE_RE = re.compile(r'^[A-Za-z]:[\\/]')

CLASS_C_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ('mkfs', re.compile(r'\bmkfs(?:\.\w+)?\b', re.I)),
    ('wipefs', re.compile(r'\bwipefs\b', re.I)),
    ('dd-block-dev', re.compile(r'\bdd\b[^\n]*\bof=/dev/', re.I)),
    ('sgdisk-zap', re.compile(r'\bsgdisk\b[^\n]*(?:-Z|--zap)\b', re.I)),
    ('shred', re.compile(r'\bshred\b', re.I)),
    ('blkdiscard', re.compile(r'\bblkdiscard\b', re.I)),
    ('zpool-destroy', re.compile(r'\bzpool\s+(?:destroy|labelclear)\b', re.I)),
    ('zfs-destroy', re.compile(r'\bzfs\s+destroy\b', re.I)),
    ('lvm-remove', re.compile(r'\b(?:lv|vg|pv)remove\b', re.I)),
    ('pvesm-remove', re.compile(r'\bpvesm\s+remove\b', re.I)),
    ('rm-critical-root', re.compile(
        r'\brm\s+(?:--?[A-Za-z0-9-]+\s+)*-[A-Za-z]*[rf][A-Za-z]*(?:\s+--?[A-Za-z0-9-]+)*\s+'
        r'(?:/\*?(?=\s|$|["\'])|/etc(?:\b|/)|/etc/pve\b|/var/lib/(?:vz|docker)\b)', re.I)),
)
CLASS_D_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ('sql-drop', re.compile(r'\bdrop\s+(?:database|schema|table)\b', re.I)),
    ('sql-truncate', re.compile(r'\btruncate\s+table\b', re.I)),
    ('supabase-reset', re.compile(r'\bsupabase\s+db\s+reset\b', re.I)),
    ('redis-flushall', re.compile(r'\bflushall\b', re.I)),
    ('docker-volume-rm', re.compile(r'\bdocker\s+volume\s+(?:rm|prune)\b', re.I)),
    ('docker-prune-volumes', re.compile(r'\bdocker\s+system\s+prune\b[^\n]*--volumes\b', re.I)),
    ('docker-compose-down-v', re.compile(
        r'\bdocker[\s-]+compose\b[^\n]*\bdown\b[^\n]*(?:\s-[A-Za-z]*v\b|\s--volumes\b)', re.I)),
)
CLASS_E_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ('net-ssh-config-write', re.compile(
        r'(?:>|>>|\b(?:tee|sed\s+-i|mv|cp|rm|truncate)\b)[^\n]*'
        r'(?:/etc/network/interfaces|authorized_keys|sshd_config|/etc/pve/(?:lxc|qemu-server)/\d+\.conf)', re.I)),
    ('ifdown-ifreload', re.compile(r'\b(?:ifdown|ifreload)\b', re.I)),
    ('ip-link-down', re.compile(r'\bip\s+link\s+set\s+(?:dev\s+)?\S+\s+down\b', re.I)),
    ('firewall-lockout', re.compile(
        r'\bip6?tables\s+(?:-F\b|-P\s+(?:INPUT|OUTPUT|FORWARD)\s+(?:DROP|REJECT)\b)|\bnft\s+flush\b', re.I)),
    ('core-service-stop', re.compile(
        r'\bsystemctl\s+(?:stop|disable|mask|kill)\s+(?:ssh|sshd|pveproxy|pve-cluster|corosync|networking)\b'
        r'|\bpkill\b[^\n]*\b(?:sshd|pveproxy|pve-cluster|corosync)\b'
        r'|\bservice\s+(?:ssh|sshd|networking)\s+stop\b', re.I)),
    ('host-shutdown', re.compile(r'\b(?:poweroff|halt)\b|\bshutdown\s+(?:-[A-Za-z]*[hP]\b|now\b|\+0\b)', re.I)),
    ('qm-host-escape', re.compile(r'\bqm\s+(?:set|create)\b[^\n]*--?(?:hostpci\d*|hookscript|args)\b', re.I)),
    ('pct-host-mount', re.compile(r'\bpct\s+(?:set|create)\b[^\n]*--?mp\d+\s+/(?:etc|\s|,|$)', re.I)),
)

SnapshotProbe = Callable[[str, str, str, Optional[str]], Tuple[int, str]]


def _scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1].strip()
    return val


def load_infra_registry(hive_root: Optional[Path] = None) -> Dict[str, Any]:
    '''Reads active guest IDs, active IPs, proxmox IP, and edge IPs from INFRASTRUCTURE.yml (retired excluded).'''
    if hive_root is None:
        from hive_ssh_probe import resolve_hive_root
        hive_root = resolve_hive_root()
    path = Path(hive_root) / 'INFRASTRUCTURE.yml'
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines() if path.is_file() else None
    except OSError:
        lines = None
    if lines is None:
        return {'available': False, 'proxmox_ip': '', 'active_guest_ids': frozenset(),
                'active_ips': frozenset(), 'edge_ips': frozenset()}
    proxmox: Dict[str, str] = {}
    items: Dict[str, List[Dict[str, str]]] = {'lxcs': [], 'vms': []}
    sec: Optional[str] = None
    cur: Optional[Dict[str, str]] = None
    indent = 0
    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith('#'):
            continue
        if (top := TOP_KEY_RE.match(raw)):
            sec, cur = top.group(1), None
        elif sec == 'proxmox_cluster' and (fld := ITEM_FIELD_RE.match(raw)):
            proxmox[fld.group(2)] = _scalar(fld.group(3))
        elif sec in items and (st := ITEM_START_RE.match(raw)) and (cur is None or len(st.group(1)) <= indent):
            cur = {st.group(2): _scalar(st.group(3))}
            indent = len(st.group(1))
            items[sec].append(cur)
        elif sec in items and cur is not None and (fld := ITEM_FIELD_RE.match(raw)) and len(fld.group(1)) > indent:
            if fld.group(2) in ('id', 'ip', 'name', 'hostname', 'status'):
                cur[fld.group(2)] = _scalar(fld.group(3))
    pve_ip = proxmox.get('host_ip', '').strip().lower() if proxmox.get('status', 'active').lower() != 'retired' else ''
    guest_ids, active_ips, edge_ips = set(), set(), set()
    if pve_ip:
        active_ips.add(pve_ip)
        edge_ips.add(pve_ip)
    for group in items.values():
        for node in group:
            if node.get('status', 'active').lower() == 'retired':
                continue
            nid, nip = node.get('id', '').strip(), node.get('ip', '').strip().lower()
            if nid:
                guest_ids.add(nid)
            if nip:
                active_ips.add(nip)
                hint = (node.get('name', '') + ' ' + node.get('hostname', '')).lower()
                if nid == '102' or 'edge' in hint or 'vpn' in hint:
                    edge_ips.add(nip)
    return {
        'available': True, 'proxmox_ip': pve_ip,
        'active_guest_ids': frozenset(guest_ids),
        'active_ips': frozenset(active_ips),
        'edge_ips': frozenset(edge_ips),
    }


def _candidate_views(raw_cmdline: str) -> Tuple[str, str, str]:
    '''Returns (original, space-unquoted, quote-deleted) views so both quoted remote args and po""weroff match.'''
    text = str(raw_cmdline or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    unesc = re.sub(r'\\(["\'])', r'\1', text)
    space_unquoted = ' '.join(unesc.replace('"', ' ').replace("'", ' ').split())
    fused_unquoted = ' '.join(unesc.replace('"', '').replace("'", '').split())
    return text, space_unquoted, fused_unquoted


def _id_pattern(registry: Dict[str, Any]) -> str:
    if not registry.get('available'):
        return r'\d+'
    ids: FrozenSet[str] = registry.get('active_guest_ids') or frozenset()
    if not ids:
        return r'(?!x)x'
    return '(?:' + '|'.join(re.escape(i) for i in sorted(ids)) + ')'


def _extract_ssh_target_and_payload(raw_cmdline: str) -> Optional[Tuple[str, str]]:
    '''Returns (destination_host, remote_payload) iff raw_cmdline is a single leading ssh command, else None.'''
    stmts = [s.strip() for s in split_statements_all(raw_cmdline) if s.strip()]
    if len(stmts) != 1:
        return None
    try:
        tokens = shlex.split(stmts[0], posix=True)
    except ValueError:
        return None
    if not tokens or os.path.basename(tokens[0]).lower().removesuffix('.exe') != 'ssh':
        return None
    i, n = 1, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == '--':
            if i + 1 >= n:
                return None
            return tokens[i + 1].rsplit('@', 1)[-1].lower(), ' '.join(tokens[i + 2:])
        if tok.startswith('-'):
            i += 2 if tok in SSH_VAL_FLAGS else 1
            continue
        return tok.rsplit('@', 1)[-1].lower(), ' '.join(tokens[i + 1:])
    return None


def _is_non_edge_active_ip(host: str, registry: Dict[str, Any]) -> bool:
    return (bool(registry.get('available')) and bool(IPV4_RE.match(host))
            and host in (registry.get('active_ips') or ()) and host not in (registry.get('edge_ips') or ()))


def _targets_edge_or_host(raw_cmdline: str, _views: Tuple[str, str, str], registry: Dict[str, Any]) -> bool:
    '''Fails closed into Class E unless single ssh statement targets a known non-edge active IP with no nested hop.'''
    parsed = _extract_ssh_target_and_payload(raw_cmdline)
    if parsed is None:
        return True
    ssh_host, payload = parsed
    return (not _is_non_edge_active_ip(ssh_host, registry)) or bool(NESTED_HOP_RE.search(payload))


def _parse_remote_dest(dest: str) -> Optional[Tuple[str, str]]:
    if (m := URI_DEST_RE.match(dest)):
        return m.group(1).strip('[]').lower(), m.group(2) or '/'
    if WIN_DRIVE_RE.match(dest) or dest.startswith(('/', '.', '~')):
        return None
    if (m := REMOTE_DEST_RE.match(dest)):
        return m.group(1).strip('[]').lower(), m.group(2)
    return None


def _is_sensitive_remote_path(path: str, broad_host: bool = False) -> bool:
    raw = path.strip().replace('\\', '/')
    if not raw or raw in ('.', '~', '~/'):
        return True
    if '..' in [p for p in raw.split('/') if p]:
        return True
    if not raw.startswith('/'):
        raw = '/root/' + (raw[2:] if raw.startswith('~/') else raw)
    norm = posixpath.normpath(raw).lower()
    prefixes = ('/etc', '/boot', '/root/.ssh') if broad_host else ('/etc/network', '/etc/ssh', '/etc/pve', '/root/.ssh')
    if norm in ('/', '/etc', '/root') or any(norm == p or norm.startswith(p + '/') for p in prefixes):
        return True
    parts = [p for p in norm.split('/') if p]
    return '.ssh' in parts or (bool(parts) and parts[-1] in ('authorized_keys', 'sshd_config'))


def _is_broad_host(host: str, registry: Dict[str, Any]) -> bool:
    if not registry.get('available') or not IPV4_RE.match(host):
        return True
    return host == (registry.get('proxmox_ip') or '') or host not in (registry.get('active_ips') or ())


def _transfer_lockout_reason(raw_cmdline: str, registry: Dict[str, Any]) -> Optional[str]:
    '''Flags scp/pscp/rsync uploads to sensitive host/edge paths and any non-normal sftp session.'''
    checks: List[Tuple[str, Optional[str]]] = [(raw_cmdline, None)]
    parsed_ssh = _extract_ssh_target_and_payload(raw_cmdline)
    if parsed_ssh and parsed_ssh[1]:
        checks.append((parsed_ssh[1], parsed_ssh[0]))
    for text, local_host in checks:
        for stmt in split_statements_all(text):
            s = stmt.strip()
            if not s:
                continue
            try:
                toks = [t.replace('"', '').replace("'", '') for t in shlex.split(s, posix=False)]
            except ValueError:
                if os.path.basename(s.split()[0]).lower().removesuffix('.exe') in TRANSFER_BINS:
                    return 'Class E (host/edge lockout risk: net-ssh-config-transfer)'
                continue
            head = os.path.basename(toks[0]).lower().removesuffix('.exe') if toks else ''
            if head not in TRANSFER_BINS:
                continue
            pos: List[str] = []
            i = 1
            while i < len(toks):
                if toks[i] == '--':
                    pos.extend(toks[i + 1:])
                    break
                if toks[i] in ('<', '>', '>>', '<<'):
                    i += 2
                    continue
                if toks[i].startswith(('<', '>')):
                    i += 1
                    continue
                if toks[i].startswith('-'):
                    i += 2 if toks[i] in TRANSFER_VAL_FLAGS else 1
                    continue
                pos.append(toks[i])
                i += 1
            if head == 'sftp':
                sftp_hosts = []
                for tok in pos:
                    rem = _parse_remote_dest(tok)
                    if rem is not None:
                        sftp_hosts.append(rem[0])
                    elif not (WIN_DRIVE_RE.match(tok) or tok.startswith(('/', '.', '~'))):
                        sftp_hosts.append(tok.rsplit('@', 1)[-1].strip('[]').lower())
                if not sftp_hosts or any(not _is_non_edge_active_ip(h, registry) for h in sftp_hosts):
                    return 'Class E (host/edge lockout risk: opaque-sftp-session)'
                continue
            if not pos:
                continue
            remote = _parse_remote_dest(pos[-1])
            host, rpath = remote if remote is not None else ((local_host, pos[-1]) if local_host else (None, ''))
            if host and not _is_non_edge_active_ip(host, registry) and _is_sensitive_remote_path(
                    rpath, broad_host=_is_broad_host(host, registry)):
                return 'Class E (host/edge lockout risk: net-ssh-config-transfer)'
    return None


def irreversible_remote_reason(raw_cmdline: str, rb_fields: Optional[Dict[str, str]] = None,
                               hive_root: Optional[Path] = None) -> Optional[str]:
    '''Returns a reason string if raw_cmdline matches any Class A-E irreversible remote stop-list rule, else None.'''
    registry = load_infra_registry(hive_root)
    views = _candidate_views(raw_cmdline)
    id_pat = _id_pattern(registry)
    fields = rb_fields or {}
    pre_snap = fields.get('PRE_SNAPSHOT', '').strip()
    rollback_cmd = fields.get('ROLLBACK_CMD', '').strip()
    snap_match = SNAP_TARGET_RE.search(_candidate_views(pre_snap)[1]) if pre_snap else None
    own_gid = snap_match.group(2) if snap_match else ''
    own_snap = snap_match.group(3).lower() if snap_match else ''

    # Class A: Deleting an active registry guest
    class_a = (
        re.compile(r'\b(?:qm|pct)\s+(?:destroy|purge)\s+' + id_pat + r'\b', re.I),
        re.compile(r'\bpvesh\s+delete\s+\S*/(?:qemu|lxc)/' + id_pat + r'\b', re.I),
        re.compile(r'\b(?:qmrestore|pct\s+restore)\b[^\n]*\s' + id_pat + r'\b[^\n]*--force\b', re.I),
    )
    for view in views:
        for pat in class_a:
            if pat.search(view):
                return 'Class A (deleting active registry guest)'

    # Class B: Destroying the safety net (guest ID AND snapshot name must both match plan's PRE_SNAPSHOT to exempt)
    active_ids = registry.get('active_guest_ids') or frozenset()
    avail = bool(registry.get('available'))
    for view in views:
        for match in DELSNAPSHOT_RE.finditer(view):
            gid, sname = match.group(1), match.group(2).lower()
            is_own = bool(own_gid and own_snap and gid == own_gid and sname == own_snap)
            if (not avail or gid in active_ids) and not is_own:
                return 'Class B (deleting snapshot on active guest %s)' % gid
        for match in ROLLBACK_RE.finditer(view):
            gid = match.group(1)
            if (not avail or gid in active_ids) and views[0] != rollback_cmd:
                return 'Class B (unplanned rollback on active guest %s)' % gid
        if re.search(r'\bvzdump\b[^\n]*--remove\s+1\b|\bpvesm\s+free\b|\brm\b[^\n]*/var/lib/vz/dump\b', view, re.I):
            return 'Class B (removing backup/dump safety net)'

    # Class C: Wiping disks or storage
    for view in views:
        for label, pat in CLASS_C_PATTERNS:
            if pat.search(view):
                return 'Class C (wiping disk/storage: %s)' % label

    # Class D: Destroying data
    for view in views:
        for label, pat in CLASS_D_PATTERNS:
            if pat.search(view):
                return 'Class D (destroying data: %s)' % label

    # Class E: Lockout on Proxmox host or Edge/VPN node (or unresolvable hostname alias)
    if (transfer_reason := _transfer_lockout_reason(raw_cmdline, registry)):
        return transfer_reason
    if _targets_edge_or_host(raw_cmdline, views, registry):
        for view in views:
            for label, pat in CLASS_E_PATTERNS:
                if pat.search(view):
                    return 'Class E (host/edge lockout risk: %s)' % label
    return None


def is_pre_snapshot_line(normalized_cmd: str, rb_fields: Dict[str, str]) -> bool:
    pre = (rb_fields.get('PRE_SNAPSHOT') or '').strip()
    return bool(pre) and normalized_cmd.strip() == pre


def is_safety_line(normalized_cmd: str, rb_fields: Dict[str, str]) -> bool:
    cmd = normalized_cmd.strip()
    return bool(cmd) and cmd in (
        (rb_fields.get('PRE_SNAPSHOT') or '').strip(),
        (rb_fields.get('ROLLBACK_CMD') or '').strip(),
        (rb_fields.get('HEALTH_CHECK') or '').strip(),
    )


def parse_pre_snapshot(pre_snapshot: str) -> Optional[Tuple[Optional[List[str]], str, str, str]]:
    '''Extracts (ssh_argv_prefix_or_None, tool, guest_id, snap_name) from PRE_SNAPSHOT, else None.'''
    views = _candidate_views(pre_snapshot)
    match = SNAP_TARGET_RE.search(views[1])
    if not match:
        return None
    tool, gid, snap = match.group(1).lower(), match.group(2), match.group(3)
    try:
        tokens = shlex.split(pre_snapshot, posix=True)
    except ValueError:
        return None
    if tokens and os.path.basename(tokens[0]).lower().removesuffix('.exe') == 'ssh':
        prefix: List[str] = ['ssh', '-F', 'none', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5']
        i, n = 1, len(tokens)
        target: Optional[str] = None
        while i < n:
            tok = tokens[i]
            if tok == '--':
                target = tokens[i + 1] if i + 1 < n else None
                break
            if tok.startswith('-'):
                if tok in ('-i', '-p', '-l') and i + 1 < n:
                    prefix.extend([tok, tokens[i + 1]])
                    i += 2
                else:
                    i += 2 if tok in SSH_VAL_FLAGS else 1
                continue
            target = tok
            break
        if not target:
            return None
        prefix.append(target)
        return prefix, tool, gid, snap
    return None, tool, gid, snap


def verify_live_snapshot(pre_snapshot: str, min_epoch: Optional[int] = None,
                         snapshot_probe: Optional[SnapshotProbe] = None) -> Tuple[bool, str]:
    '''Verifies PRE_SNAPSHOT exists right now via read-only pct/qm config <id> --snapshot <name> and snaptime >= min_epoch.'''
    if min_epoch is None:
        return False, 'approval timestamp unavailable; cannot verify snapshot freshness'
    parsed = parse_pre_snapshot(pre_snapshot)
    if parsed is None:
        return False, 'PRE_SNAPSHOT is not a verifiable qm/pct snapshot command'
    ssh_prefix, tool, gid, snap = parsed
    ssh_target = ssh_prefix[-1] if ssh_prefix else None
    if snapshot_probe is not None:
        code, stdout = snapshot_probe(tool, gid, snap, ssh_target)
    else:
        argv = (ssh_prefix + [f'{tool} config {gid} --snapshot {snap}']) if ssh_prefix else [
            tool, 'config', gid, '--snapshot', snap]
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                  timeout=SNAPSHOT_PROBE_TIMEOUT)
            code, stdout = proc.returncode, proc.stdout or ''
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f'live snapshot probe failed ({type(exc).__name__}: {exc})'
    if code != 0:
        return False, f'{tool} config {gid} --snapshot {snap} exited {code}'
    match = SNAPTIME_RE.search(stdout or '')
    if not match:
        return False, f'snapshot {snap} on guest {gid} missing snaptime (run PRE_SNAPSHOT first)'
    snap_epoch = int(match.group(1))
    if min_epoch is not None and snap_epoch < min_epoch:
        return False, f'snapshot {snap} on guest {gid} is stale (snaptime {snap_epoch} < approval {min_epoch})'
    return True, f'verified fresh live snapshot {snap} on guest {gid} (snaptime={snap_epoch})'


def is_no_freeze_active(workspace: Optional[str] = None) -> bool:
    '''True when HIVE_AUTONOMOUS_NO_FREEZE=1 or workspace team_session.json is ACTIVE autonomous with no_freeze=True.'''
    if os.environ.get(NO_FREEZE_ENV, '').strip() == '1':
        return True
    if not workspace:
        return False
    session_path = os.path.join(str(workspace), '.scratchpad', 'team_session.json')
    try:
        data = json.loads(Path(session_path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return (isinstance(data, dict) and data.get('mode') == 'autonomous'
            and data.get('status') == 'ACTIVE' and data.get('no_freeze') is True)


def park_or_ask(decision: Optional[Dict[str, str]], workspace: Optional[str] = None) -> Optional[Dict[str, str]]:
    '''Converts a force_ask decision into a non-freezing PARKED_FOR_ALAN deny when no-freeze autonomy is active.'''
    if not decision or decision.get('decision') != 'force_ask':
        return decision
    if not is_no_freeze_active(workspace):
        return decision
    return deny(PARKED_HEAD + str(decision.get('reason') or '') + PARKED_TAIL)
