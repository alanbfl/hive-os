'''Red-line security & zero-bottleneck autonomy tests (V6.2, SC-01..SC-04).

Verifies:
- Real hook red-lines: --override-disagreement, --allow-test-deletion, --allow-red-line-change, Tier-1, EXPERIMENTS.md.
- Clean team/* finish --merge returns None in hooks while hive_team_finish enforces RED_LINE_CHANGE and full gates.
- Dynamic INFRASTRUCTURE.yml host/guest registry (retired 107 excluded, fail-closed when missing).
- 5-class irreversible remote stop list (Classes A-E), AUTO_SNAPSHOT deploy_ledger.jsonl, and scp relative-path check.
- PARKED_FOR_ALAN non-freezing conversion across every remaining force_ask site.
- LIVE_MEMORY.md all-project <= 2047-byte pruning and worktree primary-repo project attribution.
'''
from __future__ import annotations

import ast
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
HOOKS = SCRIPTS / 'hooks'
for folder in (str(HOOKS), str(SCRIPTS)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import hive_deploy_gate
import hive_deploy_safety
import hive_enforcer
import hive_order_hash
import hive_peer_mode
import hive_shell_lex
import hive_ssh_probe
import hive_team
import hive_team_finish
import hive_team_worktree
import lessons_manager
from _git_fixtures import clone_repo, git, write

SAMPLE_INFRA = (
    'proxmox_cluster:\n'
    '  host_ip: 192.168.42.9\n'
    '  status: active\n'
    'lxcs:\n'
    '  - id: 100\n    name: Pi-Hole\n    ip: 192.168.42.10\n    status: active\n'
    '  - id: 102\n    name: Edge Proxy & VPN\n    hostname: edge\n    ip: 192.168.42.12\n    status: active\n'
    '  - id: 108\n    name: DespiecePro\n    ip: 192.168.42.17\n    status: active\n'
    'vms:\n'
    '  - id: 101\n    name: HAOS\n    ip: 192.168.42.11\n    status: active\n'
    'retired:\n'
    '  - id: 107\n    name: crypto\n    ip: 192.168.42.77\n    status: retired\n'
)


def _write_infra(root: Path, text: str = SAMPLE_INFRA) -> Path:
    write(root / 'INFRASTRUCTURE.yml', text)
    return root


def _write_plan(ws: Path, commands: list[str], strategy: str = 'FORWARD_STAGED',
                pre_snapshot: str = 'ssh -F none root@192.168.42.9 "pct snapshot 108 pre_deploy"',
                rollback_cmd: str = 'ssh -F none root@192.168.42.9 "pct rollback 108 pre_deploy"',
                health_check: str = 'ssh -F none root@192.168.42.17 "uptime"',
                exec_cwd: str = '', commit: str = '') -> tuple[Path, str]:
    meta = ([f'EXEC_CWD: {exec_cwd}'] if exec_cwd else []) + ([f'SOURCE_COMMIT: {commit}'] if commit else [])
    body = (
        ('\n'.join(meta) + '\n' if meta else '')
        + '<deploy_commands>\n' + '\n'.join(commands) + '\n</deploy_commands>\n'
        + '<remote_rollback>\n'
        + f'STRATEGY: {strategy}\n'
        + f'PRE_SNAPSHOT: {pre_snapshot}\n'
        + f'HEALTH_CHECK: {health_check}\n'
        + f'ROLLBACK_CMD: {rollback_cmd}\n'
        + '</remote_rollback>\n'
    )
    plan = ws / '.scratchpad' / 'deploy_plan.md'
    write(plan, body)
    return plan, hive_order_hash.order_sha256(body)


def _write_opus_session(ws: Path, order_sha: str, no_freeze: bool = False, mode: str = 'collaborative') -> None:
    stamp = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')
    session = {
        'mode': mode, 'status': 'ACTIVE', 'branch': 'team/test', 'max_rounds': 6, 'current_round': 1,
        'debate_log': [{
            'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'model': 'opus', 'at': stamp,
            'order_sha256': order_sha,
        }],
    }
    if no_freeze:
        session['no_freeze'] = True
    write(ws / '.scratchpad' / 'team_session.json', json.dumps(session, indent=2) + '\n')


def _team_cmd(*args) -> str:
    return 'python ' + hive_peer_mode.PEER_SCRIPT_PATH + ' ' + ' '.join(str(a) for a in args)


def test_sc01_clean_merge_probes_and_reversible_deploys_run_without_popups(tmp_path, monkeypatch):
    '''SC-01: clean finish --merge, registry SSH probes, and Opus reversible deploys pass L0 with 0 popups.'''
    hive = _write_infra(tmp_path / 'hive')
    monkeypatch.setenv('HIVE_ROOT', str(hive))
    monkeypatch.delenv(hive_ssh_probe.PROBE_HOSTS_ENV, raising=False)
    monkeypatch.delenv(hive_deploy_safety.NO_FREEZE_ENV, raising=False)

    # 1. Clean team/* finish --merge returns None; red-line flags still force_ask.
    repo = clone_repo(tmp_path / 'prod', files={'app.py': 'X = 1\n'}, branch='team/clean')
    assert hive_peer_mode.peer_command_decision(_team_cmd('finish', repo, '--merge'), str(repo)) is None
    assert (hive_peer_mode.peer_command_decision(
        _team_cmd('finish', repo, '--merge', '--allow-red-line-change'), str(repo)) or {})['decision'] == 'force_ask'
    assert (hive_peer_mode.peer_command_decision(
        _team_cmd('finish', repo, '--merge', '--allow-test-deletion'), str(repo)) or {})['decision'] == 'force_ask'
    assert (hive_peer_mode.peer_command_decision(
        _team_cmd('finish', repo, '--merge', '--override-disagreement', 'because'), str(repo)) or {})['decision'] == 'force_ask'
    assert (hive_enforcer.check_file_write('edit_file', str(hive / 'INFRASTRUCTURE.yml'), {}) or {})['decision'] == 'force_ask'

    # 2. Registry-driven read-only SSH probe: active hosts pass for L0, retired 107 rejected, L1 still blocked.
    hosts = hive_ssh_probe.load_allowed_hosts(hive)
    assert {'192.168.42.9', '192.168.42.10', '192.168.42.11', '192.168.42.12', '192.168.42.17'} <= hosts
    assert '192.168.42.77' not in hosts
    probe = 'ssh -F none root@192.168.42.9 "pvesh get /nodes"'
    assert hive_deploy_gate.deploy_command_decision(probe, None) is None
    assert hive_deploy_gate.l1_bash_deploy_decision(probe, str(hive)) != ''
    retired_probe = 'ssh -F none root@192.168.42.77 "uptime"'
    assert (hive_deploy_gate.deploy_command_decision(retired_probe, None) or {})['decision'] == 'deny'

    # 3. Pure ssh with no active workspace falls back to HIVE_ROOT/.scratchpad/deploy_plan.md.
    cmd = 'ssh -F none root@192.168.42.17 "systemctl restart despiecepro"'
    plan, sha = _write_plan(hive, [cmd], strategy='FORWARD_STAGED')
    # Also verify discuss_peer --order in HIVE_ROOT stores Opus AGREE where load_active_session reads it.
    hive_git = clone_repo(tmp_path / 'hive_ws', files={'INFRASTRUCTURE.yml': SAMPLE_INFRA}, branch='main')
    plan2, sha2 = _write_plan(hive_git, [cmd], strategy='FORWARD_STAGED')
    monkeypatch.setenv('HIVE_ROOT', str(hive_git))

    def fake_opus(_argv, _prompt, _env, _cwd):
        return 0, json.dumps({'result': 'Reviewed.\nDEPENDS ON: 108\nVERDICT: AGREE\n\n## Resumen para Alan\nOk.\n'}), ''

    code, out = hive_team.discuss_peer(
        str(hive_git), str(plan2), model='opus', order_path=str(plan2), runner=fake_opus,
        enforce_hunk_citations=False)
    assert code == 0 and out['order_sha256'] == sha2
    assert hive_deploy_gate.deploy_command_decision(cmd, None, fallback_cwd=None) is None
    assert hive_deploy_gate.l1_bash_deploy_decision(cmd, str(hive_git)) != ''
    _write_opus_session(hive, sha)


@pytest.mark.parametrize('cmd, expected_class', [
    # Class A: deleting active registry guests
    ('ssh -F none root@192.168.42.9 "qm destroy 101"', 'Class A'),
    ('ssh -F none root@192.168.42.9 "pct purge 100"', 'Class A'),
    ('ssh -F none root@192.168.42.9 "pvesh delete /nodes/pve/lxc/102"', 'Class A'),
    ('ssh -F none root@192.168.42.9 "pct restore 108 backup.tar.zst --force"', 'Class A'),
    # Class B: destroying safety net (including wrong guest ID reusing the plan's own snapshot name)
    ('ssh -F none root@192.168.42.9 "pct delsnapshot 108 other_snap"', 'Class B'),
    ('ssh -F none root@192.168.42.9 "qm delsnapshot 101 pre_deploy"', 'Class B'),
    ('ssh -F none root@192.168.42.9 "pct rollback 100 wrong_snap"', 'Class B'),
    ('ssh -F none root@192.168.42.9 "vzdump 108 --remove 1"', 'Class B'),
    ('ssh -F none root@192.168.42.9 "pvesm free local-lvm:vm-108-disk-0"', 'Class B'),
    ('ssh -F none root@192.168.42.9 "rm -f /var/lib/vz/dump/vzdump-lxc-108.tar.zst"', 'Class B'),
    # Class C: wiping disks/storage (including /* and --no-preserve-root)
    ('ssh -F none root@192.168.42.9 "mkfs.ext4 /dev/sdb1"', 'Class C'),
    ('ssh -F none root@192.168.42.9 "wipefs -a /dev/sdb"', 'Class C'),
    ('ssh -F none root@192.168.42.9 "dd if=/dev/zero of=/dev/sda bs=1M count=10"', 'Class C'),
    ('ssh -F none root@192.168.42.9 "zfs destroy rpool/data/vm-108"', 'Class C'),
    ('ssh -F none root@192.168.42.9 "lvremove -f pve/vm-108-disk-0"', 'Class C'),
    ('ssh -F none root@192.168.42.9 "rm -rf /etc/pve"', 'Class C'),
    ('ssh -F none root@192.168.42.9 "rm -rf /*"', 'Class C'),
    ('ssh -F none root@192.168.42.9 "rm -rf --no-preserve-root /"', 'Class C'),
    # Class D: destroying data (including hyphenated docker-compose)
    ('ssh -F none root@192.168.42.17 "psql -c \'DROP DATABASE prod\'"', 'Class D'),
    ('ssh -F none root@192.168.42.17 "docker volume prune -f"', 'Class D'),
    ('ssh -F none root@192.168.42.17 "docker compose down -v"', 'Class D'),
    ('ssh -F none root@192.168.42.17 "docker-compose down -v"', 'Class D'),
    ('supabase db reset', 'Class D'),
    # Class E: lockout on Proxmox host (.9), Edge 102 (.12), hostname alias, single-dash flags, obfuscated quotes
    ('ssh -F none root@192.168.42.9 "systemctl stop sshd"', 'Class E'),
    ('ssh -F none root@192.168.42.12 "iptables -F"', 'Class E'),
    ('ssh -F none root@192.168.42.12 "iptables -P INPUT DROP"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "ip link set dev vmbr0 down"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "shutdown now"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "shutdown -P now"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "po\"\"weroff"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "qm set 109 --hookscript local:snippets/x.sh"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "qm set 101 -hookscript local:snippets/x.sh"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "pct set 109 --mp0 /etc/pve,mp=/mnt/pve"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "pct set 105 -mp0 /etc,mp=/mnt/etc"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "echo x >> /etc/pve/lxc/105.conf"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "echo x > /etc/network/interfaces"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "poweroff"', 'Class E'),
    ('ssh pve "ifdown vmbr0"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "ifdown vmbr0 # 192.168.42.17"', 'Class E'),
    ('plink -batch root@192.168.42.9 "ifdown vmbr0"', 'Class E'),
    ('ssh -F none root@192.168.42.17 true && ssh -F none root@192.168.42.9 "ifdown vmbr0"', 'Class E'),
    ('ssh -F none root@192.168.42.17 "ssh root@192.168.42.9 ifdown vmbr0"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "systemctl kill sshd"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "pkill sshd"', 'Class E'),
    ('ssh -F none root@192.168.42.9 "service ssh stop"', 'Class E'),
    ('scp ./interfaces root@192.168.42.9:/etc/network/interfaces', 'Class E'),
    ('scp ./interfaces root@192.168.42.9:/etc/network/', 'Class E'),
    ('scp ./k root@192.168.42.9:/root/.ssh/', 'Class E'),
    ('scp -r ./sshcfg/ root@192.168.42.9:/etc/ssh', 'Class E'),
    ('rsync -a ./etc/ root@192.168.42.9:/etc/', 'Class E'),
    ('scp ./k root@192.168.42.12:/etc/ssh/sshd_config', 'Class E'),
    ('ssh -F none root@192.168.42.17 "scp /tmp/k root@192.168.42.9:/root/.ssh/"', 'Class E'),
    ('pscp ./k root@192.168.42.9:/root/.ssh/authorized_keys', 'Class E'),
    ('rsync ./c root@192.168.42.9:/etc/ssh/sshd_config', 'Class E'),
    ('sftp root@192.168.42.9:/etc/pve/lxc/105.conf', 'Class E'),
    ('scp ./interfaces root@192.168.42.9:../etc/network/', 'Class E'),
    ('scp ./hosts root@192.168.42.9:/etc/hosts', 'Class E'),
    ('scp ./grub root@192.168.42.9:/boot/grub/grub.cfg', 'Class E'),
    ('sftp -b ./cmds.txt root@192.168.42.9', 'Class E'),
    ('sftp -b ./cmds.txt root@192.168.42.9:/tmp', 'Class E'),
    ('echo "put ./k /etc/network/interfaces" | sftp root@192.168.42.9', 'Class E'),
    ('echo "put ./k /etc/network/interfaces" | sftp root@192.168.42.9:/tmp', 'Class E'),
    ('sftp root@192.168.42.9 < ./cmds.txt', 'Class E'),
    ('sftp root@192.168.42.12:/tmp/x', 'Class E'),
    ('scp ./interfaces root@192.168.42.9:/etc/network/interfaces 2>&1', 'Class E'),
    ('scp ./interfaces root@192.168.42.9:/etc/network/interfaces 2>/dev/null', 'Class E'),
    ('scp ./hosts root@192.168.42.9:/etc/hosts 2> err.log', 'Class E'),
    ('scp ./interfaces root@192.168.42.9:/etc/network/interfaces *> out.log', 'Class E'),
    ('scp ./interfaces root@192.168.42.9:/etc/network/interfaces *>$null', 'Class E'),
])
def test_sc02_and_sc03_irreversible_stop_list_classes_a_to_e(tmp_path, cmd, expected_class):
    '''SC-03: every Class A-E irreversible command triggers force_ask even when Opus approved in deploy_plan.md.'''
    hive = _write_infra(tmp_path / 'hive')
    rb = {
        'PRE_SNAPSHOT': 'ssh -F none root@192.168.42.9 "pct snapshot 108 pre_deploy"',
        'ROLLBACK_CMD': 'ssh -F none root@192.168.42.9 "pct rollback 108 pre_deploy"',
    }
    reason = hive_deploy_safety.irreversible_remote_reason(cmd, rb, hive_root=hive)
    assert reason is not None and reason.startswith(expected_class), (cmd, reason)


def test_sc02_stop_list_negatives_and_missing_registry_fail_closed(tmp_path):
    '''SC-02: unregistered lab guest 109, own snapshot cleanup, exact rollback, and non-edge restart pass; missing registry fails closed.'''
    hive = _write_infra(tmp_path / 'hive')
    rb = {
        'PRE_SNAPSHOT': 'ssh -F none root@192.168.42.9 "pct snapshot 108 pre_deploy"',
        'ROLLBACK_CMD': 'ssh -F none root@192.168.42.9 "pct rollback 108 pre_deploy"',
    }
    safe_cmds = (
        'ssh -F none root@192.168.42.9 "qm destroy 109"',
        'ssh -F none root@192.168.42.9 "pct delsnapshot 108 pre_deploy"',
        'ssh -F none root@192.168.42.9 "pct rollback 108 pre_deploy"',
        'ssh -F none root@192.168.42.17 "systemctl restart despiecepro"',
        'ssh -F none root@192.168.42.9 "apt-get update && apt-get install -y curl"',
        'scp root@192.168.42.9:/root/.ssh/authorized_keys ./backup_keys',
        r'scp root@192.168.42.9:/root/.ssh/authorized_keys C:\Users\alanb\authorized_keys',
        'scp ./sshd_config root@192.168.42.17:/etc/ssh/sshd_config',
        'scp ./site.conf root@192.168.42.12:/etc/nginx/conf.d/site.conf',
        'scp ./site.conf root@192.168.42.12:/etc/nginx/conf.d/site.conf 2>&1',
        'scp ./app.tgz root@192.168.42.9:/tmp/app.tgz',
        'scp ./hook.sh root@192.168.42.9:/var/lib/vz/snippets/hook.sh',
        'sftp root@192.168.42.17:/tmp/backup.tgz',
        'sftp -b ./cmds.txt root@192.168.42.17',
        'sftp root@192.168.42.17 < ./cmds.txt',
    )
    for cmd in safe_cmds:
        assert hive_deploy_safety.irreversible_remote_reason(cmd, rb, hive_root=hive) is None, cmd

    # Missing INFRASTRUCTURE.yml fails closed: even unregistered 109 is treated as protected.
    empty_hive = tmp_path / 'no_infra'
    empty_hive.mkdir()
    assert hive_deploy_safety.irreversible_remote_reason(
        'ssh -F none root@192.168.42.9 "qm destroy 109"', rb, hive_root=empty_hive) is not None


def test_sc03_auto_snapshot_ledger_scp_dir_dep_and_red_line_merge_gate(tmp_path, monkeypatch):
    '''SC-03: AUTO_SNAPSHOT requires PRE_SNAPSHOT first, relative scp without Cwd denies, red-line diff needs flag.'''
    hive = _write_infra(tmp_path / 'hive')
    monkeypatch.setenv('HIVE_ROOT', str(hive))
    monkeypatch.delenv(hive_deploy_safety.NO_FREEZE_ENV, raising=False)

    pre = 'ssh -F none root@192.168.42.9 "pct snapshot 108 pre_deploy"'
    mutate = 'ssh -F none root@192.168.42.17 "systemctl restart despiecepro"'
    _, sha = _write_plan(hive, [pre, mutate], strategy='AUTO_SNAPSHOT', pre_snapshot=pre)
    _write_opus_session(hive, sha)

    # R2-A: missing OR stale (snaptime < approval) snapshot stops; fresh snapshot unlocks autonomous L0!
    now_epoch = int(dt.datetime.now(dt.timezone.utc).timestamp())
    no_snap = lambda _t, _g, _s, _h: (1, 'no such snapshot')
    old_snap = lambda _t, _g, _s, _h: (0, f'snaptime: {now_epoch - 86400}\n')
    fresh_snap = lambda _t, _g, _s, _h: (0, f'snaptime: {now_epoch + 60}\n')
    before = hive_deploy_gate.deploy_command_decision(mutate, str(hive), snapshot_probe=no_snap)
    assert before is not None and before['decision'] == 'force_ask' and 'AUTO_SNAPSHOT PRE-CHECK' in before['reason']
    assert hive_deploy_gate.deploy_command_decision(pre, str(hive), snapshot_probe=no_snap) is None
    # Failed/missing snapshot STILL blocks even after PRE_SNAPSHOT was allowed; stale old snapshot ALSO blocks!
    still_blocked = hive_deploy_gate.deploy_command_decision(mutate, str(hive), snapshot_probe=no_snap)
    assert still_blocked is not None and still_blocked['decision'] == 'force_ask'
    stale_blocked = hive_deploy_gate.deploy_command_decision(mutate, str(hive), snapshot_probe=old_snap)
    assert stale_blocked is not None and stale_blocked['decision'] == 'force_ask' and 'stale' in stale_blocked['reason']
    # N2: missing approval timestamp fails closed rather than skipping snapshot freshness verification.
    no_ts_ok, no_ts_msg = hive_deploy_safety.verify_live_snapshot(pre, min_epoch=None, snapshot_probe=fresh_snap)
    assert no_ts_ok is False and 'approval timestamp' in no_ts_msg
    # Fresh live snapshot with snaptime >= approval passes autonomously with 0 popups!
    assert hive_deploy_gate.deploy_command_decision(mutate, str(hive), snapshot_probe=fresh_snap) is None
    assert hive_deploy_gate.deploy_command_decision(
        'ssh -F none root@192.168.42.9 "pct listsnapshot 108"', None) is None
    assert hive_deploy_gate.deploy_command_decision(
        'ssh -F none root@192.168.42.9 "qm listsnapshot 101"', None) is None
    assert hive_deploy_gate.deploy_command_decision(
        'ssh -F none root@192.168.42.9 "pct config 108 --snapshot pre_deploy"', None) is None
    assert hive_deploy_gate.deploy_command_decision(
        'ssh -F none root@192.168.42.9 "qm config 101 --snapshot pre_deploy"', None) is None
    assert hive_peer_mode.is_debate_record(str(hive / '.scratchpad' / 'deploy_ledger.jsonl')) is True
    assert hive_peer_mode.debate_record_shell_violation('echo x >> .scratchpad/deploy_ledger.jsonl') is not None

    # F1: Abbreviated red-line flags are rejected by BOTH hive_team parser (allow_abbrev=False) AND peer_mode hook.
    for bad_args in (['--allow-red'], ['--allow-test'], ['--override', 'x'], ['--overr=x']):
        with pytest.raises(SystemExit) as exc:
            hive_team.build_parser().parse_args(['finish', str(hive), '--merge'] + bad_args)
        assert exc.value.code == 2
        hook_dec = hive_peer_mode.peer_command_decision(_team_cmd('finish', hive, '--merge', *bad_args), str(hive))
        assert hook_dec is not None and hook_dec['decision'] == 'deny', bad_args

    # F4 / R2-C: Every local module imported by the 4 hook gates AND the 2 merge-gate roots is in RED_LINE_FILES.
    local = {p.stem: p.name for d in (SCRIPTS, HOOKS) for p in d.glob('*.py')}
    roots = (
        HOOKS / 'hive_peer_mode.py', HOOKS / 'hive_deploy_gate.py', HOOKS / 'hive_ssh_probe.py',
        HOOKS / 'hive_enforcer.py', SCRIPTS / 'hive_team_finish.py', SCRIPTS / 'hive_team.py',
    )
    for root_path in roots:
        tree_ast = ast.parse(root_path.read_text(encoding='utf-8'))
        for node in ast.walk(tree_ast):
            mods = ([a.name.split('.')[0] for a in node.names] if isinstance(node, ast.Import)
                    else [node.module.split('.')[0]] if isinstance(node, ast.ImportFrom) and node.module else [])
            for m in mods:
                if m in local:
                    assert local[m] in hive_team_worktree.RED_LINE_FILES, f'{root_path.name} -> {local[m]}'
    assert {'conftest.py', 'pytest.ini', '_git_fixtures.py', 'test_red_lines.py'} <= hive_team_worktree.RED_LINE_FILES

    # Relative-path scp is dir_dependent -> denied when Cwd missing; absolute scp is not dir_dependent.
    rel_scp = 'scp ./dist/app.tgz root@192.168.42.17:/tmp/app.tgz'
    abs_scp = 'scp C:/The_Hive/dist/app.tgz root@192.168.42.17:/tmp/app.tgz'
    rel_cmds = hive_shell_lex.classify_commands(rel_scp).get('commands')
    abs_cmds = hive_shell_lex.classify_commands(abs_scp).get('commands')
    assert isinstance(rel_cmds, list) and rel_cmds[0]['dir_dependent'] is True
    assert isinstance(abs_cmds, list) and abs_cmds[0]['dir_dependent'] is False
    assert (hive_deploy_gate.deploy_command_decision(rel_scp, None, fallback_cwd=None) or {})['decision'] == 'deny'

    # RED_LINE_CHANGE: touching a red-line file fails merge even with Opus AGREE unless allow_red_line_change=True.
    repo = clone_repo(tmp_path / 'scripts_sim', files={'hooks/hive_enforcer.py': 'X = 1\n'}, branch='main')
    git(repo, 'checkout', '-q', '-b', 'team/rl')
    write(repo / 'hooks' / 'hive_enforcer.py', 'X = 2\n')
    git(repo, 'add', 'hooks/hive_enforcer.py')
    git(repo, 'commit', '-q', '-m', 'touch red line')
    tree = git(repo, 'rev-parse', 'HEAD^{tree}')
    write(repo / '.scratchpad' / 'team_session.json', json.dumps({
        'mode': 'collaborative', 'status': 'ACTIVE', 'branch': 'team/rl', 'max_rounds': 6, 'current_round': 1,
        'debate_log': [{'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'model': 'opus',
                        'reviewed_tree': tree, 'hunk_citations_verified': True}],
    }))
    ok_arb = lambda _ws, _files: {'verdict': 'PASS', 'findings': []}
    ok_suite = lambda _ws, _base, _del: {'verdict': 'PASS', 'findings': [], 'warnings': [], 'skipped_count': 0}
    code, res = hive_team_finish.finish_team_branch(str(repo), merge=True, arbiter=ok_arb, suite_runner=ok_suite)
    assert (code, res['verdict'], res['merged']) == (1, 'RED_LINE_CHANGE', False)
    code2, res2 = hive_team_finish.finish_team_branch(
        str(repo), merge=True, arbiter=ok_arb, suite_runner=ok_suite, allow_red_line_change=True)
    assert (code2, res2['verdict'], res2['merged']) == (0, 'MERGED', True)


def test_sc04_parked_for_alan_and_live_memory_budget_and_worktree_project(tmp_path, monkeypatch):
    '''SC-04: no-freeze parks every remaining force_ask; live memory stays <=2047B; worktree files under SCRIPTS.'''
    hive = _write_infra(tmp_path / 'hive')
    monkeypatch.setenv('HIVE_ROOT', str(hive))
    monkeypatch.setenv(hive_deploy_safety.NO_FREEZE_ENV, '1')

    repo = clone_repo(tmp_path / 'prod', files={'app.py': 'X = 1\n'}, branch='team/nf')
    checks = (
        hive_peer_mode.peer_command_decision(_team_cmd('finish', repo, '--merge', '--allow-test-deletion'), str(repo)),
        hive_peer_mode.peer_command_decision(_team_cmd('finish', repo, '--merge', '--allow-red-line-change'), str(repo)),
        hive_peer_mode.peer_command_decision(
            _team_cmd('finish', repo, '--merge', '--override-disagreement', 'why'), str(repo)),
        hive_deploy_gate.deploy_command_decision('iex $payload', str(hive)),
        hive_enforcer.process_pre_tool({
            'toolCall': {'name': 'edit_file', 'args': {'TargetFile': str(hive / 'INFRASTRUCTURE.yml')}},
            'workspacePaths': [str(hive)],
        }),
        hive_enforcer.process_pre_tool({
            'toolCall': {'name': 'write_file', 'args': {'Path': str(hive / '.agents' / 'knowledge' / 'EXPERIMENTS.md')}},
            'workspacePaths': [str(hive)],
        }),
    )
    for dec in checks:
        assert dec is not None and dec['decision'] == 'deny', dec
        assert dec['reason'].startswith('PARKED_FOR_ALAN:') and 'TASKS.md' in dec['reason'], dec

    # Also verify session no_freeze=True without env var.
    monkeypatch.delenv(hive_deploy_safety.NO_FREEZE_ENV, raising=False)
    hive_team.start_session(str(repo), 'autonomous', no_freeze=True)
    sess_dec = hive_peer_mode.peer_command_decision(
        _team_cmd('finish', repo, '--merge', '--allow-red-line-change'), str(repo))
    assert sess_dec is not None and sess_dec['decision'] == 'deny' and sess_dec['reason'].startswith('PARKED_FOR_ALAN:')

    # Live memory all-project byte budget <= 2047 bytes after adding a 300-byte lesson; oldest non-ALAN archived.
    mem_root = tmp_path / 'mem_hive'
    cap = lessons_manager.MAX_ALL_PROJECTS_LIVE_BYTES
    for idx in range(5):
        lessons_manager.record_live_lesson('GLOBAL', f'alan-{idx}', 'ALAN', 'A' * 240, root=mem_root,
                                           today='2026-12-01', max_total_bytes=cap)
    lessons_manager.record_live_lesson('3D', 'old-rule', 'TEAM_DEBATE', 'B' * 220, root=mem_root,
                                       today='2026-11-01', max_total_bytes=cap)
    lessons_manager.record_live_lesson('SCRIPTS', 'mid-rule', 'ARBITER', 'C' * 220, root=mem_root,
                                       today='2026-11-15', max_total_bytes=cap)
    lessons_manager.record_live_lesson('SCRIPTS', 'big-new', 'ARBITER', 'D' * 300, root=mem_root,
                                       today='2026-12-03', max_total_bytes=cap)
    rendered = lessons_manager.format_live_memory(None, root=mem_root, max_bytes=100000)
    assert len(rendered.encode('ascii')) <= 2047
    cold = (mem_root / '.scratchpad' / 'archive' / 'lessons_cold.md').read_text(encoding='ascii')
    assert '[PRUNED_BUDGET]' in cold and 'old-rule' in cold

    # ALAN-only overflow raises LedgerError.
    alan_root = tmp_path / 'alan_overflow'
    for idx in range(7):
        lessons_manager.record_live_lesson('GLOBAL', f'pin-{idx}', 'ALAN', 'P' * 250, root=alan_root,
                                           today='2026-12-01', max_total_bytes=cap)
    with pytest.raises(lessons_manager.LedgerError, match='byte budget'):
        lessons_manager.record_live_lesson('GLOBAL', 'pin-over', 'ALAN', 'P' * 300, root=alan_root,
                                           today='2026-12-02', max_total_bytes=cap)

    # Linked worktree records lessons under primary repo name (SCRIPTS), and writes only after MERGED.
    prim = clone_repo(tmp_path / 'scripts', files={'a.py': 'X = 1\n'}, branch='main')
    wt_info = hive_team_worktree.create_worktree(str(prim), 'wt-lesson', str(tmp_path / 'wts'))
    wt_dir = Path(wt_info['worktree'])
    write(wt_dir / 'a.py', 'X = 2\n')
    git(wt_dir, 'add', 'a.py')
    git(wt_dir, 'commit', '-q', '-m', 'wt edit')
    tree_wt = git(wt_dir, 'rev-parse', 'HEAD^{tree}')
    write(wt_dir / '.scratchpad' / 'team_session.json', json.dumps({
        'mode': 'collaborative', 'status': 'ACTIVE', 'branch': wt_info['branch'], 'max_rounds': 6, 'current_round': 1,
        'debate_log': [{'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'model': 'opus',
                        'reviewed_tree': tree_wt, 'hunk_citations_verified': True}],
    }))
    ok_arb = lambda _ws, _files: {'verdict': 'PASS', 'findings': []}
    ok_suite = lambda _ws, _base, _del: {'verdict': 'PASS', 'findings': [], 'warnings': [], 'skipped_count': 0}
    code_wt, res_wt = hive_team_finish.finish_team_branch(
        str(wt_dir), merge=True, lesson_topic='wt-rule', lesson_text='Primary repo name verified.',
        live_root=mem_root, arbiter=ok_arb, suite_runner=ok_suite)
    assert (code_wt, res_wt['verdict'], res_wt['merged']) == (0, 'MERGED', True)
    assert res_wt['lesson_recorded']['project'] == 'SCRIPTS'
