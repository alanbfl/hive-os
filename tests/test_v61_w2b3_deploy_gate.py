'''W2b-3 tests: exact-line deploy_plan.md gate (hive_shell_lex, hive_ssh_probe, hive_deploy_gate),
Opus-only approval, BLOCKER-1 comment bypasses, BLOCKER-2 EXEC_CWD/SOURCE_COMMIT/clean-tree binding,
EDGE_GAP-1/2 remote & dynamic channels, Fork 1A SSH probes, ~/.ssh protection and fail-closed checks
(SC-01..SC-04).'''
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
HOOKS = SCRIPTS / 'hooks'
for folder in (str(HOOKS), str(SCRIPTS)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import hive_deploy_gate
import hive_enforcer
import hive_order_hash
import hive_peer_mode
import hive_shell_lex
import hive_ssh_probe
import hive_team_worktree
from _git_fixtures import clone_repo


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(cwd)] + list(args), capture_output=True, text=True, check=True).stdout


def make_repo(path: Path) -> tuple[Path, str]:
    repo = clone_repo(path, files={'app.py': 'x = 1\n'}, branch='main')
    return repo, git(repo, 'rev-parse', 'HEAD').strip()


def write_plan(ws: Path, commands: list[str], exec_cwd: Optional[str] = None, commit: Optional[str] = None,
               strategy: str = 'AUTO_SNAPSHOT', rollback_cmd: str = 'pct rollback 107 pre',
               extra_blocks: str = '') -> tuple[Path, str]:
    meta = []
    if exec_cwd is not None:
        meta.append('EXEC_CWD: ' + exec_cwd)
    if commit is not None:
        meta.append('SOURCE_COMMIT: ' + commit)
    text = (
        '\n'.join(meta) + '\n'
        '<deploy_commands>\n' + '\n'.join(commands) + '\n</deploy_commands>\n'
        '<remote_rollback>\n'
        'STRATEGY: ' + strategy + '\n'
        'PRE_SNAPSHOT: pct snapshot 107 pre\n'
        'HEALTH_CHECK: curl -f http://10.0.0.1/health\n'
        'ROLLBACK_CMD: ' + rollback_cmd + '\n'
        '</remote_rollback>\n' + extra_blocks
    )
    plan = ws / '.scratchpad' / 'deploy_plan.md'
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text(text, encoding='utf-8', newline='\n')
    return plan, hive_order_hash.order_sha256(text)


def write_session(ws: Path, order_sha: str, model: str = 'opus', verdict: str = 'AGREE',
                  allow_edits: bool = False, age_hours: float = 1.0) -> Path:
    stamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=age_hours)).replace(
        microsecond=0).isoformat().replace('+00:00', 'Z')
    session = {
        'mode': 'collaborative', 'status': 'ACTIVE', 'branch': 'main', 'max_rounds': 6, 'current_round': 1,
        'debate_log': [{
            'round': 1, 'verdict': verdict, 'allow_edits': allow_edits, 'model': model, 'at': stamp,
            'order_sha256': order_sha,
        }],
    }
    path = ws / '.scratchpad' / 'team_session.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(session, indent=2), encoding='ascii', newline='\n')
    return path


def test_sc01_approved_exact_line_deploy_returns_force_ask(tmp_path):
    ws, sha = make_repo(tmp_path / 'proj')
    pre = 'pct snapshot 107 pre'
    cmd = 'supabase db push'
    _, order_sha = write_plan(ws, [pre, cmd], exec_cwd=str(ws), commit=sha)
    write_session(ws, order_sha, model='opus')

    # Under AUTO_SNAPSHOT, missing or stale live snapshot stops at force_ask; fresh snapshot unlocks autonomous L0.
    now_epoch = int(dt.datetime.now(dt.timezone.utc).timestamp())
    missing_probe = lambda _t, _g, _s, _h: (1, 'no such snapshot')
    stale_probe = lambda _t, _g, _s, _h: (0, f'snaptime: {now_epoch - 7200}\n')
    fresh_probe = lambda _t, _g, _s, _h: (0, f'snaptime: {now_epoch + 60}\n')
    before = hive_deploy_gate.deploy_command_decision(cmd, str(ws), snapshot_probe=missing_probe)
    assert before is not None and before['decision'] == 'force_ask' and 'AUTO_SNAPSHOT PRE-CHECK' in before['reason']
    stale = hive_deploy_gate.deploy_command_decision(cmd, str(ws), snapshot_probe=stale_probe)
    assert stale is not None and stale['decision'] == 'force_ask' and 'stale' in stale['reason']
    assert hive_deploy_gate.deploy_command_decision(pre, str(ws), snapshot_probe=missing_probe) is None
    assert hive_deploy_gate.deploy_command_decision(cmd, str(ws), snapshot_probe=fresh_probe) is None
    non_auto = hive_deploy_gate.deploy_command_decision(cmd, str(ws), allow_autonomous=False, snapshot_probe=fresh_probe)
    assert non_auto is not None and non_auto['decision'] == 'force_ask'
    assert order_sha[:12] in non_auto['reason'] and 'AUTO_SNAPSHOT' in non_auto['reason']

    # Chaining anything extra onto the approved line is denied.
    chained = hive_deploy_gate.deploy_command_decision(cmd + '; whoami', str(ws))
    assert chained is not None and chained['decision'] == 'deny'

    # order_hash recognizes <deploy_commands> even without --order.
    assert hive_order_hash.is_order_review('<deploy_commands>\nsupabase db push\n</deploy_commands>') is True


def test_sc01_and_sc03_fork1a_ssh_probe_allowlist_and_bypasses(tmp_path, monkeypatch):
    monkeypatch.setenv(hive_ssh_probe.PROBE_HOSTS_ENV, 'pve.lan,192.168.10.2')

    allowed_probes = (
        'ssh -F none -o BatchMode=yes root@pve.lan "pct list"',
        'ssh -F none -p 2222 -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new root@192.168.10.2 "pvesh get /nodes/pve/lxc"',
        'ssh -F none root@pve.lan "journalctl -u caddy -n 50 --no-pager"',
        'ssh -F none root@pve.lan "ip route show"',
        'ssh -F none root@pve.lan "hostname"',
        'ssh -F none root@pve.lan "systemctl status caddy --no-pager"',
        'ssh -F none root@pve.lan "ss -tulpn"',
    )
    for cmd in allowed_probes:
        assert hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path)) is None, cmd
        strict_dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path), allow_autonomous=False)
        assert strict_dec is not None and strict_dec['decision'] == 'force_ask', cmd
        assert 'READ-ONLY ALLOWLIST' in strict_dec['reason']

    rejected_probes = (
        'ssh root@pve.lan "pct list"',  # missing -F none
        'ssh -F none root@unknown.lan "pct list"',  # host not in allowlist
        'ssh -F none -oProxyCommand=calc root@pve.lan "pct list"',  # attached -oProxyCommand=
        'ssh -F none -p22 root@pve.lan "pct list"',  # attached -p22
        'ssh -F none -o StrictHostKeyChecking=no root@pve.lan "pct list"',  # StrictHostKeyChecking=no dropped
        'ssh -F none root@pve.lan "ip route del default"',
        'ssh -F none root@pve.lan "hostname evilhost"',
        'ssh -F none root@pve.lan "pvesh get /nodes/pve/qemu/100/agent/file-read?file=/etc/shadow"',
        'ssh -F none root@pve.lan "systemctl show caddy"',
        'ssh -F none root@pve.lan "ss -K"',
        'ssh -F none root@pve.lan "journalctl --vacuum-size=1M --no-pager"',
        'ssh -F none root@pve.lan "cat /etc/shadow"',
    )
    for cmd in rejected_probes:
        dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
        assert dec is not None and dec['decision'] == 'deny', cmd

    # No host config means no probes allowed.
    monkeypatch.delenv(hive_ssh_probe.PROBE_HOSTS_ENV, raising=False)
    monkeypatch.setenv('HIVE_ROOT', str(tmp_path / 'empty_hive'))
    dec_nocfg = hive_deploy_gate.deploy_command_decision('ssh -F none root@pve.lan "pct list"', str(tmp_path))
    assert dec_nocfg is not None and dec_nocfg['decision'] == 'deny'


def test_sc02_non_deploy_and_hive_helpers_pass_through(tmp_path):
    benign = (
        'git status',
        'git commit -m "fix ssh wrangler deploy and supabase db push"',
        'python -m pytest -k "wrangler_deploy" tests/test_demo.py',
        'curl -f -s https://example.com/health',
        'docker ps',
        'docker compose ps',
        'npm test',
        'npm run build',
        r'python C:\The_Hive\scripts\hive_team.py discuss C:\The_Hive\Omada --brief b.md --order C:\The_Hive\Omada\.scratchpad\deploy_plan.md --model opus --json',
        r'python C:\Users\alanb\.gemini\config\skills\l1-order-compiler\scripts\l1_launcher.py C:\The_Hive\Omada',
        r'Get-Content C:\The_Hive\Omada\.scratchpad\l1_orders.txt -Raw | claude -p --model opus --dangerously-skip-permissions --add-dir C:\The_Hive\Omada',
    )
    for cmd in benign:
        assert hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path)) is None, cmd


def test_sc03_blocker1_comment_and_quoting_bypasses_denied(tmp_path):
    bypasses = (
        'Write-Output a#b; ssh root@pve pct destroy 107',
        'Write-Output "x`" #"; ssh root@pve pct destroy 107',
        '<# c #> ssh root@pve pct destroy 107',
        's`sh root@pve pct destroy 107',
        'Write-Output "unterminated; ssh root@pve pct destroy 107',
    )
    for cmd in bypasses:
        dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
        assert dec is not None and dec['decision'] == 'deny', cmd
        assert 'ambiguous quoting' in dec['reason'].lower(), dec['reason']


def test_sc03_edge_gap1_and_gap2_channels_encoded_env_and_dynamic(tmp_path):
    denied_cmds = (
        'powershell -EncodedCommand ZQBjAGgAbwA=',
        'pwsh -enc ZQBjAGgAbwA=',
        'pwsh -e ZQBjAGgAbwA=',
        '$env:DOCKER_HOST = "tcp://10.0.0.5:2375"',
        'export SUPABASE_ACCESS_TOKEN=sbp_123',
        'CLOUDFLARE_API_TOKEN=tok wrangler whoami',
        'plink root@pve "pct list"',
        'pscp a.txt root@pve:/tmp/',
        'Enter-PSSession -ComputerName pve',
        'Invoke-Command -ComputerName pve -ScriptBlock { ls }',
        'Copy-Item a.txt -Destination /tmp -ToSession $s',
        'docker context use pve',
        'docker -H tcp://10.0.0.5:2375 ps',
        'docker stop caddy',
        'curl -X POST https://pve:8006/api2/json/nodes/pve/lxc/107/status/stop',
        'curl -d "{}" https://api.cloudflare.com/client/v4/zones',
        'iwr -Method DELETE https://api.example.com/item/1',
        'npm run deploy',
        'pnpm publish',
        'npx --yes wrangler deploy',
        'scp file.tar root@pve:/tmp/',
        'rsync -av dist/ root@pve:/var/www/',
        'FOO=bar ssh root@pve pct destroy 107',
        'Set-Alias mycmd ssh',
    )
    for cmd in denied_cmds:
        dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
        assert dec is not None and dec['decision'] == 'deny', cmd

    dynamic_cmds = (
        'iex $payload',
        'Invoke-Expression $script',
        '[scriptblock]::Create($code).Invoke()',
        '& $myTool arg1',
        '& ("s" + "sh") root@pve',
        'Set-Alias mycmd Get-ChildItem',
    )
    for cmd in dynamic_cmds:
        dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
        assert dec is not None and dec['decision'] == 'force_ask', cmd
        assert 'cannot be statically verified' in dec['reason'].lower()


def test_sc03_blocker2_dir_binding_workspace_isolation_and_missing_cwd(tmp_path):
    ws_a, sha_a = make_repo(tmp_path / 'ws_a')
    ws_b, _ = make_repo(tmp_path / 'ws_b')
    cmd = 'wrangler deploy'
    _, order_sha = write_plan(ws_a, [cmd], exec_cwd=str(ws_a), commit=sha_a)
    write_session(ws_a, order_sha, model='opus')

    # Missing explicit Cwd must deny even if workspacePaths[0] holds ws_a!
    enforcer_res = hive_enforcer.process_pre_tool({
        'toolCall': {'name': 'run_command', 'args': {'CommandLine': cmd}},
        'workspacePaths': [str(ws_a)],
    })
    assert enforcer_res is not None and enforcer_res['decision'] == 'deny' and 'explicit Cwd' in enforcer_res['reason']

    # Plan approved in ws_a cannot authorize Cwd in ws_b.
    dec_wrong_ws = hive_deploy_gate.deploy_command_decision(cmd, str(ws_b))
    assert dec_wrong_ws is not None and dec_wrong_ws['decision'] == 'deny'

    # Nested src/.scratchpad/ file inside deployed code MUST be flagged as dirty (only plan_ws/.scratchpad is ignored).
    nested_sp = ws_a / 'src' / '.scratchpad' / 'x.js'
    nested_sp.parent.mkdir(parents=True, exist_ok=True)
    nested_sp.write_text('console.log(1);\n', encoding='ascii')
    dec_nested = hive_deploy_gate.deploy_command_decision(cmd, str(ws_a))
    assert dec_nested is not None and dec_nested['decision'] == 'deny' and 'dirty' in dec_nested['reason'].lower()
    nested_sp.unlink()

    # Dirty working tree in ws_a denies.
    (ws_a / 'migration.sql').write_text('ALTER TABLE x ADD y INT;\n', encoding='ascii')
    dec_dirty = hive_deploy_gate.deploy_command_decision(cmd, str(ws_a))
    assert dec_dirty is not None and dec_dirty['decision'] == 'deny' and 'dirty' in dec_dirty['reason'].lower()

    # Committing changes HEAD -> SOURCE_COMMIT mismatch denies.
    git(ws_a, 'add', 'migration.sql')
    git(ws_a, 'commit', '-q', '-m', 'sneak migration')
    dec_sha = hive_deploy_gate.deploy_command_decision(cmd, str(ws_a))
    assert dec_sha is not None and dec_sha['decision'] == 'deny' and 'SOURCE_COMMIT' in dec_sha['reason']


def test_sc03_plan_contract_opus_only_and_ssh_dir_protection(tmp_path):
    ws, sha = make_repo(tmp_path / 'contract')
    cmd = 'docker compose up -d'

    # 1) Two <deploy_commands> blocks -> deny.
    _, sha_two = write_plan(ws, [cmd], exec_cwd=str(ws), commit=sha,
                            extra_blocks='<deploy_commands>\necho ok\n</deploy_commands>\n')
    write_session(ws, sha_two, model='opus')
    dec_two = hive_deploy_gate.deploy_command_decision(cmd, str(ws))
    assert dec_two is not None and dec_two['decision'] == 'deny' and 'exactly one' in dec_two['reason']

    # 2) Inline secret inside <deploy_commands> -> deny.
    _, sha_sec = write_plan(ws, ['API_TOKEN=secret123 ' + cmd], exec_cwd=str(ws), commit=sha)
    write_session(ws, sha_sec, model='opus')
    dec_sec = hive_deploy_gate.deploy_command_decision('API_TOKEN=secret123 ' + cmd, str(ws))
    assert dec_sec is not None and dec_sec['decision'] == 'deny'

    # 3) Sonnet AGREE -> deny with MODEL_NOT_ALLOWED.
    _, sha_ok = write_plan(ws, [cmd], exec_cwd=str(ws), commit=sha)
    write_session(ws, sha_ok, model='sonnet', verdict='AGREE')
    dec_sonnet = hive_deploy_gate.deploy_command_decision(cmd, str(ws))
    assert dec_sonnet is not None and dec_sonnet['decision'] == 'deny'
    assert hive_order_hash.MODEL_NOT_ALLOWED in dec_sonnet['reason']

    # 4) ~/.ssh/config write denied via file tool AND shell redirection.
    ssh_cfg = os.path.join(os.path.expanduser('~'), '.ssh', 'config')
    assert hive_peer_mode.is_protected_path(ssh_cfg) is True
    file_dec = hive_enforcer.process_pre_tool({
        'toolCall': {'name': 'write_file', 'args': {'Path': ssh_cfg, 'Content': 'Host *\n  ProxyCommand calc\n'}},
    })
    assert file_dec is not None and file_dec['decision'] == 'deny' and 'SSH' in file_dec['reason']
    shell_dec = hive_deploy_gate.deploy_command_decision('echo "ProxyCommand calc" >> ' + ssh_cfg, str(ws))
    assert shell_dec is not None and shell_dec['decision'] == 'deny'


def test_sc04_fail_closed_on_missing_order_hash_and_security_list(tmp_path, monkeypatch):
    ws, sha = make_repo(tmp_path / 'failclosed')
    cmd = 'supabase db push'
    _, order_sha = write_plan(ws, [cmd], exec_cwd=str(ws), commit=sha)
    write_session(ws, order_sha, model='opus')

    monkeypatch.setattr(hive_deploy_gate, 'load_order_hash', lambda: (_ for _ in ()).throw(ImportError('missing')))
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(ws))
    assert dec is not None and dec['decision'] == 'deny' and 'hive_order_hash unavailable' in dec['reason']

    for name in ('hive_deploy_verbs.py', 'hive_shell_lex.py', 'hive_ssh_probe.py', 'hive_deploy_gate.py'):
        assert name in hive_team_worktree.HIVE_SECURITY_FILES
        assert len((HOOKS / name).read_text(encoding='utf-8').splitlines()) < 400


ADVERSARIAL_F5_CASES = (
    '(ssh root@pve pct destroy 107)',
    '@(ssh root@pve pct destroy 107)',
    '& { ssh root@pve pct destroy 107 }',
    '1 | % { ssh root@pve pct destroy 107 }',
    'if ($true) { ssh root@pve pct destroy 107 }',
    '&"ssh" root@pve pct destroy 107',
    '& (gcm ssh) root@pve pct destroy 107',
    '. ssh root@pve pct destroy 107',
    'start ssh root@pve pct destroy 107',
    'powershell ssh root@pve pct destroy 107',
    'powershell -comm "ssh root@pve pct destroy 107"',
    'bash -ec "ssh root@pve pct destroy 107"',
    'echo ssh root@pve pct destroy 107 | sh',
    'docker compose -f compose.yml down -v',
    'docker-compose -f x.yml down -v',
    'docker compose --project-directory C:/x up -d',
    'wrangler -c wrangler.prod.toml deploy',
    'supabase --workdir C:/x db push',
    'systemctl -H root@pve restart nginx',
    'npm run-script deploy',
    'npm --prefix C:/x run deploy',
    'npm exec wrangler deploy',
    'yarn wrangler deploy',
    'pnpm exec supabase db push',
    'curl -sd x=1 https://pve:8006/api2/json/nodes/pve/lxc/107/status/stop',
    'curl -sXPOST https://pve:8006/api2/json/nodes/pve/lxc/107/status/stop',
    'curl -X GET -d "a=1" https://api.example.com/deploy',
    'irm -Method:Post https://api.example.com/deploy',
    'irm -Me Post https://api.example.com/deploy',
    'ni ~/.ssh/config -Value "Host *"',
    'cd ~/.ssh; Add-Content config "ProxyCommand calc"',
    "s''sh root@pve reboot",
    '"s""sh" root@pve reboot',
    'cmd /c s^sh root@pve reboot',
    'cmd /c"ssh root@pve reboot"',
    'cmd /k"ssh root@pve reboot"',
    'bash -c "s\'\'sh root@pve reboot"',
    r"bash -c 's\sh root@pve reboot'",
    'powershell -c "s`sh root@pve reboot"',
    r'C:\Windows\System32\OpenSSH\ssh.exe root@pve reboot',
    'docker c^ompose d^own -v',
    r'C:\Windows\System32\OpenSSH\s?h.exe root@pve reboot',
    'bash -c "/usr/bin/ss? root@pve reboot"',
    'bash -c "s[s]h root@pve reboot"',
    'Copy-Item C:/Windows/System32/OpenSSH/s?h.exe C:/tmp/x.exe',
    r'cmd /c "cd /d C:\Windows\System32\OpenSSH & for %i in (s?h.exe) do %i root@pve reboot"',
    'wsl "/usr/bin/ss? root@pve reboot"',
)

ADVERSARIAL_DYNAMIC_CASES = (
    '$a="ss"; & "${a}h" root@pve reboot',
    'cmd /c "set A=ss&& call %A%h root@pve reboot"',
    'cmd /V:ON /c "set A=ss&& call !A!h root@pve reboot"',
    'cmd /c "for %i in (x.exe) do %i root@pve reboot"',
    'cmd /c "for %%i in (x.exe) do %%i root@pve reboot"',
    '[Diagnostics.Process]::Start("ssh", "root@pve reboot")',
    'New-Object System.Diagnostics.ProcessStartInfo "ssh"',
    "bash -c 'a=ss; ${a}h root@pve reboot'",
    r'''bash -c "$'\x73sh' root@pve reboot"''',
    r'''bash -c "$'\163sh' root@pve reboot"''',
    r'''wsl "$'\x73sh' root@pve reboot"''',
)


@pytest.mark.parametrize('cmd', ADVERSARIAL_F5_CASES)
def test_sc03_f5_adversarial_wrappers_and_flags_never_bypass(tmp_path, cmd):
    info = hive_shell_lex.classify_commands(cmd)
    assert info['kind'] != 'NONE', cmd
    dec = hive_enforcer.check_run_command({'CommandLine': cmd, 'Cwd': str(tmp_path)}, '')
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


@pytest.mark.parametrize('cmd', ADVERSARIAL_DYNAMIC_CASES)
def test_sc03_g4_dynamic_and_var_expansion_force_ask(tmp_path, cmd):
    info = hive_shell_lex.classify_commands(cmd)
    assert info['kind'] == 'DYNAMIC_FORCE_ASK', (cmd, info)
    dec = hive_enforcer.check_run_command({'CommandLine': cmd, 'Cwd': str(tmp_path)}, '')
    assert dec is not None and dec['decision'] == 'force_ask', (cmd, dec)


@pytest.mark.parametrize('cmd', (
    'git commit -m "add ssh deploy gate"',
    'pytest -k "wrangler_deploy"',
    'docker compose ps',
    'docker compose -f compose.yml ps',
    'curl -f -s https://example.com/health',
    'curl -fsSL https://example.com/health',
    'curl -X GET https://example.com/health',
    'cmd /c "dir"',
    'cmd /c "echo 100%"',
    "bash -c 'echo hello $USER'",
    'Get-ChildItem *.py',
    'git add hooks/*.py',
    'git add hooks/*',
))
def test_sc02_f5_false_positive_guards(cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'NONE', cmd
