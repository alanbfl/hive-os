'''Shell lexical analyzer and remote-deploy command classifier for The Hive deploy gate.

Pure stdlib. Inspects both raw and comment-stripped command text to defeat comment-stripper smuggling,
de-escapes shell obfuscation (quotes, backticks, carets, bash backslash escapes), unwraps shell/env/
package-runner wrappers, denies encoded PowerShell and sensitive env/SSH mutations, flags dynamic
invocations and cmd/bash variable execution for Alan, and runs a fail-closed word scan.
'''
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence

from hive_deploy_verbs import (
    ALWAYS_REMOTE_HEADS, BASH_C_CLUSTER_RE, BASH_VAR_HEAD_RE, CMD_VAR_EXP_RE, CURL_LONG_DATA_FLAGS,
    DEPLOY_HEADS, DEPLOY_SCRIPTS, DEPLOY_SCRIPT_PREFIXES, DOCKER_COMPOSE_MUTATE, DOCKER_DIR_SUBS,
    DOCKER_MUTATE, DYNAMIC_HEADS, DYNAMIC_TEXT_PATTERNS, ENCODED_PS_FLAGS, ENV_ASSIGN_PATTERNS,
    F1_ALWAYS_DEPLOY_BINS, HTTP_MUTATE_RE, IWR_BINS, IWR_BODY_FLAGS, IWR_METHOD_FLAGS,
    KNOWN_COMMAND_HEADS, PKG_RUNNERS, POSIX_ASSIGN_RE, PS_CMD_FLAGS, PS_REMOTE_FLAGS, PS_VAL_FLAGS,
    RAW_DEPLOY_TOKEN_RE, REMOTE_RSYNC_RE, REMOTE_SHELL_BINS, SCRIPT_RUNNERS, SHELL_BINS, SHELL_META_RE,
    SHELL_PIPE_RE, SUB_VAL_FLAGS, SUPABASE_DIR, SUPABASE_TWO, SYSTEMCTL_MUTATE, TOKEN_RE,
    WGET_DATA_FLAGS, WIN_DRIVE_RE, WRANGLER_DIR, WRANGLER_MUTATE, WRANGLER_THREE, WRANGLER_TWO,
    WRAPPER_VAL_FLAGS)
from hive_sterilization import strip_shell_comments


def _is_whole_quoted(tok: str) -> bool:
    return len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'") and tok[0] not in tok[1:-1]


def _clean_head(text: str) -> str:
    s = re.sub(r'["\'`^]', '', text.strip()).lower()
    for suffix in ('.exe', '.cmd', '.bat', '.ps1'):
        s = s.removesuffix(suffix)
    return s


def base_cmd(token: str) -> str:
    '''Normalizes command heads across Windows paths and shell escapes (quotes, backticks, carets, backslash).'''
    raw = token.strip()
    path_cand = _clean_head(raw.replace('\\', '/').rsplit('/', 1)[-1])
    if path_cand in DEPLOY_HEADS:
        return path_cand
    esc_cand = _clean_head(re.sub(r'\\([A-Za-z])', r'\1', raw).rsplit('/', 1)[-1])
    return esc_cand if (esc_cand in DEPLOY_HEADS or esc_cand in KNOWN_COMMAND_HEADS) else path_cand


def unquote_token(token: str) -> str:
    t = token.strip()
    return t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t


def _deescape_arg(token: str) -> str:
    t = token.strip()
    if _is_whole_quoted(t):
        return t[1:-1]
    cleaned = re.sub(r'["\'`^]', '', t)
    return re.sub(r'\\([A-Za-z])', r'\1', cleaned) if (not WIN_DRIVE_RE.match(cleaned) and '/' not in cleaned) else cleaned


def has_ambiguous_quoting(raw: str) -> Optional[str]:
    '''Detects unbalanced quotes, escaped quotes, backtick escapes, PowerShell <# #> comments, and mid-word #.'''
    text, quote, n = str(raw or ''), None, len(str(raw or ''))
    for i, ch in enumerate(text):
        if quote is None:
            nxt = text[i + 1] if i + 1 < n else ''
            if (ch == '<' and nxt == '#') or (ch == '#' and nxt == '>'):
                return 'PowerShell block comment (<# ... #>) is ambiguous'
            if ch == '`' and (nxt in ('"', "'", '_') or nxt.isalnum()):
                return 'backtick escaping in command is ambiguous'
            if ch == '#' and i > 0 and not text[i - 1].isspace() and text[i - 1] not in (';', '|', '&'):
                return 'mid-word # outside quotes is ambiguous'
            quote = ch if ch in ('"', "'") else None
        elif quote == '"':
            if ch in ('`', '\\') and i + 1 < n and text[i + 1] == '"':
                return 'escaped quote inside double-quoted string is ambiguous'
            quote = None if ch == '"' else quote
        elif ch == "'":
            quote = None
    return 'unbalanced quote in command' if quote is not None else None


def raw_contains_deploy_token(raw: str) -> bool:
    return bool(RAW_DEPLOY_TOKEN_RE.search(re.sub(r'[`^]', '', str(raw or ''))))


def _shell_scan_words(text: str) -> List[str]:
    '''Extracts shell words preserving glued quotes (s''sh, "s""sh"); skips whole-quoted prose unless after & or .'''
    words, buf, quote, call_op = [], [], None, False
    for ch in text + ' ':
        if quote is not None:
            buf.append(ch)
            quote = None if ch == quote else quote
        elif ch in ('"', "'"):
            if ''.join(buf).strip() in ('&', '.'):
                buf, call_op = [], True
            quote = ch
            buf.append(ch)
        elif ch.isspace() or ch in ';|&(){}[],':
            if buf:
                w, buf = ''.join(buf), []
                if w in ('&', '.'):
                    call_op = True
                else:
                    words += [w] if (call_op or not _is_whole_quoted(w)) else []
                    call_op = False
            elif ch == '&':
                call_op = True
            elif ch in ';|(){}[],':
                call_op = False
        else:
            buf.append(ch)
    return words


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


def _cmd_payload_parts(tokens: Sequence[str]) -> Optional[List[str]]:
    '''Extracts payload after /c, /k, or /r (separate or attached like /c"ssh ...").'''
    for i, tok in enumerate(tokens[1:], 1):
        low = unquote_token(tok).lower()
        if low in ('/c', '/k', '/r'):
            return list(tokens[i + 1:])
        if len(low) > 2 and low[:2] in ('/c', '/k', '/r'):
            return [tok[2:]] + list(tokens[i + 1:])
    return None


def _expand_str(parts: Sequence[str], depth: int, dyn_notes: List[str]) -> List[List[str]]:
    return [t for sub in split_statements(' '.join(unquote_token(p) for p in parts))
            for t in _unwrap_tokens(tokenize(sub), depth + 1, dyn_notes)]


def _unwrap_tokens(tokens: List[str], depth: int = 0, dyn_notes: Optional[List[str]] = None) -> List[List[str]]:
    notes = dyn_notes if dyn_notes is not None else []
    if not tokens or depth > 6:
        return []
    out, t0 = [tokens], tokens[0]
    if t0 in ('&', '.', '@') and len(tokens) > 1:
        return out + _unwrap_tokens(tokens[1:], depth + 1, notes)
    if len(t0) > 1 and t0[0] in ('&', '.', '@') and t0[1] in ('"', "'"):
        return out + _unwrap_tokens([t0[1:]] + tokens[1:], depth + 1, notes)
    if POSIX_ASSIGN_RE.match(unquote_token(t0)):
        idx = next((i for i, t in enumerate(tokens) if not POSIX_ASSIGN_RE.match(unquote_token(t))), len(tokens))
        return out + _unwrap_tokens(tokens[idx:], depth + 1, notes)
    head = base_cmd(t0)
    if head in WRAPPER_VAL_FLAGS:
        idx, vflags = 1, WRAPPER_VAL_FLAGS[head]
        while idx < len(tokens) and (tokens[idx].startswith('-') or (head == 'env' and '=' in unquote_token(tokens[idx]))):
            if head == 'wsl' and tokens[idx] in ('--', '-e', '--exec'):
                idx += 1
                break
            idx += 2 if tokens[idx] in vflags else 1
        return out + _unwrap_tokens(tokens[idx + (1 if head == 'timeout' else 0):], depth + 1, notes)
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
        return out + (_unwrap_tokens([exe] + args_val, depth + 1, notes) if exe else [])
    if head in PKG_RUNNERS or (head in SCRIPT_RUNNERS and len(tokens) > 1):
        pkg_flags = ('-p', '--package', '-c', '--call')
        idx = _skip_flags(tokens, 1, SUB_VAL_FLAGS['npm'] if head in SCRIPT_RUNNERS else pkg_flags)
        if head in PKG_RUNNERS:
            return out + _unwrap_tokens(tokens[idx:], depth + 1, notes)
        if idx < len(tokens) and tokens[idx].lower() in ('exec', 'x', 'dlx'):
            return out + _unwrap_tokens(tokens[_skip_flags(tokens, idx + 1, pkg_flags, lower=False):], depth + 1, notes)
        if idx < len(tokens) and base_cmd(tokens[idx]) in F1_ALWAYS_DEPLOY_BINS:
            return out + _unwrap_tokens(tokens[idx:], depth + 1, notes)
    if head == 'cmd':
        parts = _cmd_payload_parts(tokens)
        if parts:
            joined = ' '.join(unquote_token(p) for p in parts)
            if CMD_VAR_EXP_RE.search(joined):
                notes.append('cmd variable expansion (%VAR% / !VAR!)')
            return out + _expand_str(parts, depth, notes)
        return out
    if head in ('bash', 'sh'):
        idx = next((i + 1 for i, t in enumerate(tokens[1:], 1) if BASH_C_CLUSTER_RE.match(t)), None)
        if idx and idx < len(tokens):
            joined = ' '.join(unquote_token(p) for p in tokens[idx:])
            if BASH_VAR_HEAD_RE.search(joined):
                notes.append('shell variable command expansion ($VAR)')
            return out + _expand_str(tokens[idx:], depth, notes)
        return out
    if head in ('powershell', 'pwsh'):
        idx = 1
        while idx < len(tokens):
            low = unquote_token(tokens[idx]).lower()
            if low in PS_CMD_FLAGS and idx + 1 < len(tokens):
                return out + _expand_str(tokens[idx + 1:], depth, notes)
            if not low.startswith('-'):
                return out + _expand_str(tokens[idx:], depth, notes)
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
    head, args = base_cmd(tokens[0]), [_deescape_arg(t) for t in tokens[1:]]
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
    '''Classifies raw_cmdline across raw and stripped views; fails closed on ambiguous quoting and de-escaped words.'''
    raw = str(raw_cmdline or '')
    amb = has_ambiguous_quoting(raw)
    if amb and raw_contains_deploy_token(raw):
        return _res('AMBIGUOUS', amb)
    views, all_tokens, seen, dyn_notes = [raw, strip_shell_comments(raw)], [], set(), []
    for view in views:
        for pat in ENV_ASSIGN_PATTERNS:
            m = pat.search(view)
            if m:
                return _res('DENY_ENV', 'mutating sensitive remote/SSH config or env (%s) is forbidden' % m.group(0).strip())
        for stmt in split_statements(view):
            for tok_list in _unwrap_tokens(tokenize(stmt), 0, dyn_notes):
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
        scan_words = [w for v in views for w in _shell_scan_words(v)]
        scan_words += [w for tl in all_tokens for idx, w in enumerate(tl) if idx == 0 or not _is_whole_quoted(w)]
        matched = [_hit(c, [w], dir_dep=(c in ('wrangler', 'supabase')), is_ssh=(c == 'ssh'))
                   for w in scan_words for c in (base_cmd(w.strip('(){}@& ')),) if c in F1_ALWAYS_DEPLOY_BINS]
    if matched:
        top = tokenize(raw.strip()) if (amb is None and not SHELL_META_RE.search(raw)) else []
        single_ssh = top if (top and base_cmd(top[0]) == 'ssh' and len(matched) == 1 and matched[0]['is_ssh']) else None
        return _res('DEPLOY', ', '.join(dict.fromkeys(m['verb'] for m in matched)), matched, single_ssh)
    dyn_txt = next((label for v in views for p, label in DYNAMIC_TEXT_PATTERNS if p.search(v)), None)
    if dyn_txt:
        return _res('DYNAMIC_FORCE_ASK', 'dynamic shell construct (%s) cannot be statically verified' % dyn_txt)
    if dyn_notes:
        return _res('DYNAMIC_FORCE_ASK', 'dynamic shell payload (%s) cannot be statically verified' % dyn_notes[0])
    dyn = next((t[0] for t in all_tokens if t and base_cmd(t[0]) in DYNAMIC_HEADS), None)
    if dyn:
        return _res('DYNAMIC_FORCE_ASK', 'dynamic shell command (%s) cannot be statically verified' % dyn)
    return _res('NONE')
