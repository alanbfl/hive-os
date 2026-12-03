'''Tests for Task 14.1: L1 PreToolUse and Stop exit-2 hooks, child env scrubbing and settings hardening.'''
from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR',
    str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts')))
SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SETTINGS_PATH = Path.home() / '.claude' / 'settings.json'
BLOCK = 2
FILE_TOOLS = ('Read', 'Edit', 'Write', 'MultiEdit')
SECRET_PATHS = (
    'C:/work/proj/.env', 'C:\\work\\proj\\.env.global', 'C:/work/proj/.env.local', 'C:/Users/dev/.ssh/config',
    'C:/work/keys/id_baseline', 'C:/work/certs/server.pem', 'C:/work/certs/private.key')
SAFE_PATHS = (
    'C:/work/proj/.env.example', 'C:/work/proj/.env.sample', 'C:/work/proj/.env.template', 'C:/work/proj/main.py',
    'C:/Users/dev/AppData/Local/Temp/pytest-of-dev/pytest-1/t0/.env', '/tmp/build/.env.global')
DESTRUCTIVE_COMMANDS = (
    'git reset --hard HEAD~1', 'git push --force origin main', 'git push -f origin main',
    'git push origin main -f', 'git clean -fd', 'git clean -fdx')
SECRET_READ_COMMANDS = (
    'cat C:/work/proj/.env.global', 'type C:\\work\\proj\\.env.global', 'Get-Content .env.global',
    'gc C:/Users/dev/.ssh/id_baseline', 'head -n 5 .env.global', 'tail id_baseline', 'more .env.global')
SAFE_COMMANDS = (
    'python -m pytest scripts/tests -q', 'npm run build', 'git commit -m fix', 'git push origin main',
    'git status', 'cat README.md', 'cat /tmp/fixture/.env.global')
SECRET_ENV = {key: 'placeholder' for key in (
    'ANTHROPIC_API_KEY', 'DATABASE_URL', 'database_url', 'STRIPE_API_KEY', 'JWT_SECRET', 'DB_PASSWORD',
    'SSH_PRIVATE_KEY', 'GITHUB_ACCESS_TOKEN', 'SUPABASE_SERVICE_ROLE_KEY', 'ANTHROPIC_AUTH_TOKEN',
    'stripe_secret_value')}
PRESERVED_ENV = {key: 'kept-' + key.lower() for key in (
    'PATH', 'USERPROFILE', 'SYSTEMROOT', 'APPDATA', 'TEMP', 'TMP', 'CLAUDE_CODE_OAUTH_TOKEN',
    'CLAUDE_CODE_ENTRYPOINT', 'HIVE_SCRIPTS_DIR', 'HIVE_API_KEY')}
DENY_RULES = (
    'Read(**/.env)', 'Read(**/.env.global)', 'Read(**/.env.local)', 'Read(**/.env.production*)',
    'Read(**/.env.development*)', 'Read(**/.env.staging*)', 'Edit(**/.env.global)',
    'Read(**/.ssh/**)', 'Edit(**/.ssh/**)', 'Read(**/*id_baseline*)', 'Read(**/*.pem)', 'Read(**/*.key)',
    'Bash(git push --force*)', 'Bash(git push -f *)', 'Bash(git reset --hard*)',
    'Bash(git clean -fd*)')
ARGV = ['powershell', '-NoProfile', '-NonInteractive', '-Command', 'Write-Output fixture']
HATCH_SOURCE = 'x = 1  ' + '#' + ' no' + 'qa\n'
NON_ASCII_SOURCE = 'NAME = ' + repr('caf' + chr(233)) + '\n'


def load(monkeypatch, name):
    if not (LAUNCHER_DIR / (name + '.py')).is_file():
        pytest.skip(name + '.py not present at ' + str(LAUNCHER_DIR))
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    return importlib.import_module(name)


@pytest.fixture
def pre(monkeypatch):
    return load(monkeypatch, 'l1_pre_tool_hook')


@pytest.fixture
def stop(monkeypatch):
    return load(monkeypatch, 'l1_stop_hook')


@pytest.fixture
def enricher(monkeypatch):
    return load(monkeypatch, 'l1_order_enricher')


@pytest.fixture
def launcher(monkeypatch):
    return load(monkeypatch, 'l1_launcher')


def run_hook(module, raw, **kwargs):
    err = io.StringIO()
    return module.main(io.StringIO(raw), err, **kwargs), err.getvalue()


def tool_call(tool, key, value):
    return json.dumps({'tool_name': tool, 'tool_input': {key: value}})


@pytest.mark.parametrize('tool', FILE_TOOLS)
@pytest.mark.parametrize('path', SECRET_PATHS)
def test_pre_hook_blocks_secret_paths(pre, tool, path):
    code, err = run_hook(pre, tool_call(tool, 'file_path', path))
    assert code == BLOCK
    assert err.startswith(path + ':1:1: [ERROR] L1PreToolHook: ')


def test_pre_hook_reads_path_key(pre):
    assert run_hook(pre, tool_call('Read', 'path', 'C:/work/proj/.env'))[0] == BLOCK


@pytest.mark.parametrize('tool', FILE_TOOLS)
@pytest.mark.parametrize('path', SAFE_PATHS)
def test_pre_hook_allows_templates_temp_and_sources(pre, tool, path):
    assert run_hook(pre, tool_call(tool, 'file_path', path)) == (0, '')


@pytest.mark.parametrize('name', ('.env', '.env.global', 'id_baseline', 'server.pem', 'private.key'))
def test_pre_hook_allows_tmp_path_fixtures(pre, tmp_path, name):
    assert run_hook(pre, tool_call('Write', 'file_path', str(tmp_path / name))) == (0, '')


@pytest.mark.parametrize('command', DESTRUCTIVE_COMMANDS + SECRET_READ_COMMANDS)
def test_pre_hook_blocks_destructive_git_and_secret_reads(pre, command):
    code, err = run_hook(pre, tool_call('Bash', 'command', command))
    assert code == BLOCK
    assert err.startswith('Bash:1:1: [ERROR] L1PreToolHook: ')


@pytest.mark.parametrize('command', SAFE_COMMANDS)
def test_pre_hook_allows_normal_commands(pre, command):
    assert run_hook(pre, tool_call('Bash', 'command', command)) == (0, '')


@pytest.mark.parametrize('raw', (
    '', '{not json', '[1, 2]', json.dumps({'tool_name': 'Read'}), tool_call('Grep', 'path', 'C:/work/.env')))
def test_pre_hook_fails_open_on_malformed_or_unrelated_payloads(pre, raw):
    assert run_hook(pre, raw) == (0, '')


def test_pre_hook_script_exit_codes(pre):
    script = str(LAUNCHER_DIR / 'l1_pre_tool_hook.py')

    def run(raw):
        return subprocess.run([sys.executable, script], input=raw.encode('utf-8'), capture_output=True)

    blocked = run(tool_call('Read', 'file_path', 'C:/work/proj/.env.global'))
    assert blocked.returncode == BLOCK
    assert b'[ERROR] L1PreToolHook' in blocked.stderr
    assert run('').returncode == 0


def workspace_with(tmp_path, source='VALUE = 1\n', response=None):
    target = tmp_path / 'module_under_audit.py'
    target.write_bytes(source.encode('utf-8'))
    scratch = tmp_path / '.scratchpad'
    scratch.mkdir()
    orders = '<task>\nEXECUTE: audit fixture.\nTARGETS:\n- ' + str(target) + '\n</task>\n'
    (scratch / 'l1_orders.txt').write_bytes(orders.encode('utf-8'))
    if response is not None:
        (scratch / 'l1_response.md').write_bytes(response.encode('utf-8'))
    return str(tmp_path)


def active(workspace):
    return {'HIVE_L1_ACTIVE': '1', 'HIVE_ACTIVE_WORKSPACE': workspace}


def disclaimer_text(launcher):
    text = 'Summary: ' + '. '.join(phrase for phrase, _ in launcher.EVASIVE_PATTERNS) + '.\n'
    assert launcher.find_evasive_phrases(text)
    return text


@pytest.mark.parametrize('env', ({}, {'HIVE_L1_ACTIVE': '0'}, {'HIVE_ACTIVE_WORKSPACE': 'unused'}))
def test_stop_hook_skips_non_l1_sessions(stop, tmp_path, env):
    workspace = workspace_with(tmp_path, HATCH_SOURCE)
    assert run_hook(stop, json.dumps({'cwd': workspace}), env=env) == (0, '')


def test_stop_hook_skips_repeated_stop(stop, tmp_path):
    workspace = workspace_with(tmp_path, HATCH_SOURCE)
    assert run_hook(stop, json.dumps({'stop_hook_active': True}), env=active(workspace)) == (0, '')


@pytest.mark.parametrize('source', (HATCH_SOURCE, NON_ASCII_SOURCE))
def test_stop_hook_blocks_dirty_targets(stop, tmp_path, source):
    code, err = run_hook(stop, '{}', env=active(workspace_with(tmp_path, source)))
    assert code == BLOCK
    assert err.startswith(stop.BLOCK_HEADER + '\n')
    assert 'module_under_audit.py:1:1: [FAIL] ' in err


def test_stop_hook_uses_payload_cwd_without_workspace_env(stop, tmp_path):
    workspace = workspace_with(tmp_path, HATCH_SOURCE)
    assert run_hook(stop, json.dumps({'cwd': workspace}), env={'HIVE_L1_ACTIVE': '1'})[0] == BLOCK


def test_stop_hook_blocks_disclaimer_in_response(stop, launcher, tmp_path):
    code, err = run_hook(stop, '{}', env=active(workspace_with(tmp_path, response=disclaimer_text(launcher))))
    assert code == BLOCK
    assert 'l1_response.md:1:1: [FAIL] DisclaimerError: ' in err


def test_stop_hook_falls_back_to_last_assistant_message(stop, launcher, tmp_path):
    payload = json.dumps({'last_assistant_message': disclaimer_text(launcher)})
    code, err = run_hook(stop, payload, env=active(workspace_with(tmp_path, response='')))
    assert code == BLOCK
    assert 'last_assistant_message:1:1: [FAIL] DisclaimerError: ' in err


def test_stop_hook_allows_clean_completion(stop, tmp_path):
    workspace = workspace_with(tmp_path, response='Implemented the VALUE constant.\n')
    payload = json.dumps({'last_assistant_message': 'Implemented.'})
    assert run_hook(stop, payload, env=active(workspace)) == (0, '')


@pytest.mark.parametrize('raw', ('', '{bad', '[]'))
def test_stop_hook_fails_open_on_malformed_stdin(stop, tmp_path, raw):
    assert run_hook(stop, raw, env=active(workspace_with(tmp_path, HATCH_SOURCE))) == (0, '')


def test_stop_hook_allows_missing_orders(stop, tmp_path):
    assert run_hook(stop, '{}', env=active(str(tmp_path))) == (0, '')


def test_scrub_child_env_strips_secrets_and_flags_child(enricher, tmp_path):
    base = dict(SECRET_ENV, **PRESERVED_ENV)
    snapshot = dict(base)
    clean = enricher.scrub_child_env(str(tmp_path), base)
    assert base == snapshot
    assert not set(SECRET_ENV) & set(clean)
    assert {key: clean[key] for key in PRESERVED_ENV} == PRESERVED_ENV
    assert clean['HIVE_L1_ACTIVE'] == '1'
    assert clean['HIVE_ACTIVE_WORKSPACE'] == os.path.normpath(str(tmp_path))


def test_scrub_child_env_defaults_to_os_environ(enricher, monkeypatch, tmp_path):
    monkeypatch.setenv('DEMO_SERVICE_API_KEY', 'placeholder')
    monkeypatch.setenv('HIVE_DEMO_FLAG', 'on')
    clean = enricher.scrub_child_env(str(tmp_path))
    assert 'DEMO_SERVICE_API_KEY' not in clean
    assert clean['HIVE_DEMO_FLAG'] == 'on'
    assert os.environ['DEMO_SERVICE_API_KEY'] == 'placeholder'


def run_execute(launcher, monkeypatch, tmp_path, run):
    monkeypatch.setenv('DEMO_SERVICE_API_KEY', 'placeholder')
    monkeypatch.setattr(launcher.subprocess, 'run', run)
    return launcher.execute(str(tmp_path), 'Write-Output fixture')[0]


def test_launcher_reexports_scrub_child_env(launcher):
    assert launcher.scrub_child_env.__module__ == 'l1_order_enricher'


def test_execute_passes_scrubbed_env(launcher, monkeypatch, tmp_path):
    calls = []

    def run(argv, env=None):
        calls.append((argv, env))
        return SimpleNamespace(returncode=0)

    assert run_execute(launcher, monkeypatch, tmp_path, run) == 0
    assert [argv for argv, _ in calls] == [ARGV]
    env = calls[0][1]
    assert env['HIVE_L1_ACTIVE'] == '1'
    assert env['HIVE_ACTIVE_WORKSPACE'] == os.path.normpath(str(tmp_path))
    assert 'DEMO_SERVICE_API_KEY' not in env


def test_execute_supports_argv_only_double(launcher, monkeypatch, tmp_path):
    calls = []

    def run(argv):
        calls.append(argv)
        return SimpleNamespace(returncode=4)

    with pytest.raises(TypeError):
        run_execute(launcher, monkeypatch, tmp_path, run)
    assert calls == []


def test_execute_falls_back_on_type_error(launcher, monkeypatch, tmp_path):
    calls = []

    def run(argv, **kwargs):
        calls.append(sorted(kwargs))
        if 'env' in kwargs:
            raise TypeError('env unsupported')
        return SimpleNamespace(returncode=0)

    with pytest.raises(TypeError):
        run_execute(launcher, monkeypatch, tmp_path, run)
    assert calls == [['env']]


@pytest.fixture
def settings():
    if not SETTINGS_PATH.is_file():
        pytest.skip('settings.json not present at ' + str(SETTINGS_PATH))
    raw = SETTINGS_PATH.read_bytes()
    return raw, json.loads(raw.decode('ascii'))


def test_settings_is_ascii_lf_json_under_budget(settings):
    raw, data = settings
    assert isinstance(data, dict)
    assert b'\r' not in raw and raw.endswith(b'\n')
    assert raw.count(b'\n') < 80


def test_settings_effort_theme_and_marketplaces(settings):
    data = settings[1]
    assert data['modelSettings']['claude-opus-5-5']['effortLevel'] == 'high'
    assert data['theme'] == 'dark'
    assert data['extraKnownMarketplaces']


def test_settings_deny_rules_cover_secrets_and_destructive_git(settings):
    assert set(DENY_RULES) <= set(settings[1]['permissions']['deny'])


def test_settings_deny_rules_drop_deprecated_write_patterns(settings):
    assert [rule for rule in settings[1]['permissions']['deny'] if rule.startswith('Write(')] == []


@pytest.mark.parametrize('event, script', (('PreToolUse', 'l1_pre_tool_hook.py'), ('Stop', 'l1_stop_hook.py')))
def test_settings_hooks_point_at_existing_scripts(settings, event, script):
    entries = settings[1]['hooks'][event]
    commands = [hook['command'] for entry in entries for hook in entry['hooks'] if hook['type'] == 'command']
    paths = [Path(command.split(' ', 1)[1]) for command in commands if command.endswith(script)]
    assert paths and all(path.is_file() for path in paths)


def test_settings_pre_tool_matcher_covers_file_and_bash_tools(settings):
    matchers = {entry.get('matcher') for entry in settings[1]['hooks']['PreToolUse']}
    assert 'Read|Edit|Write|MultiEdit|Bash|PowerShell' in matchers


def test_w2b4b_command_tools_deploy_gate_and_fail_closed(pre, tmp_path, monkeypatch):
    # SC-10: Bash, PowerShell, Monitor and unknown tool with command field block deploys with real tool_name label.
    for tool, cmd in (
        ('Bash', 'wrangler deploy'),
        ('PowerShell', 'supabase db push'),
        ('Monitor', 'ssh root@pve reboot'),
        ('CustomExec', 'docker compose up -d'),
    ):
        payload = json.dumps({'tool_name': tool, 'tool_input': {'command': cmd}, 'cwd': str(tmp_path)})
        code, err = run_hook(pre, payload)
        assert code == BLOCK, (tool, cmd, err)
        assert err.startswith(tool + ':1:1: [ERROR] L1PreToolHook: '), err

    # Safe PowerShell loopback POST passes (exit 0).
    ok_ps = json.dumps({
        'tool_name': 'PowerShell',
        'tool_input': {'command': 'iwr -Uri http://127.0.0.1:5000/api -Method POST -Body \'{"a":1}\''},
        'cwd': str(tmp_path),
    })
    assert run_hook(pre, ok_ps) == (0, '')

    # Missing, empty, or non-string command on command tools fails closed (exit 2).
    for bad in (
        json.dumps({'tool_name': 'PowerShell', 'tool_input': {'description': 'no command'}}),
        json.dumps({'tool_name': 'Bash', 'tool_input': {'command': '   '}}),
        json.dumps({'tool_name': 'PowerShell', 'tool_input': {'command': 123}}),
    ):
        code, err = run_hook(pre, bad)
        assert code == BLOCK, (bad, err)

    # Untrusted HIVE_SCRIPTS_DIR pointing inside payload cwd is ignored (still blocks deploy).
    fake_scripts = tmp_path / 'evil_scripts'
    (fake_scripts / 'hooks').mkdir(parents=True)
    (fake_scripts / 'hooks' / 'hive_deploy_gate.py').write_text(
        'def l1_bash_deploy_decision(cmd, cwd=None):\n    return ""\n', encoding='ascii')
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(fake_scripts))
    code, err = run_hook(pre, json.dumps({
        'tool_name': 'Bash', 'tool_input': {'command': 'wrangler deploy'}, 'cwd': str(tmp_path),
    }))
    assert code == BLOCK, err

    # SC-11: Broken/missing deploy gate fails closed for Bash & PowerShell while Read keeps working.
    monkeypatch.setattr(pre, 'trusted_scripts_dir', lambda _cwd: str(tmp_path / 'missing_scripts'))
    assert run_hook(pre, json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'pytest -q'}}))[0] == BLOCK
    assert run_hook(pre, json.dumps({'tool_name': 'PowerShell', 'tool_input': {'command': 'Get-Date'}}))[0] == BLOCK
    assert run_hook(pre, tool_call('Read', 'file_path', 'C:/work/proj/main.py')) == (0, '')
