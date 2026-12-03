'''Secret redaction brick for The Hive Debate Engine V2 (stdlib only).

Scrubs private keys, known API keys, JWTs, Bearer/URL credentials, .env assignments,
English/Spanish credential phrases, and high-entropy tokens without corrupting normal prose.
'''
from __future__ import annotations

import math
import re

PEM_RE = re.compile(
    r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----',
    re.DOTALL,
)
KNOWN_SECRET_RE = re.compile(
    r'(?:\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|\bAIza[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{20,}'
    r'|\bgithub_pat_[A-Za-z0-9_]{20,}|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}'
    r'|\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})'
)
BEARER_RE = re.compile(r'\b(Bearer\s+)[A-Za-z0-9._~+/=-]{16,}', re.IGNORECASE)
URL_AUTH_RE = re.compile(r'(https?://)[^/\s:@]+:[^/\s@]+@', re.IGNORECASE)
COLON_CRED_RE = re.compile(
    r'\b(\w*(?:password|passwd|secret|api[_-]?key|api[_-]?token|access[_-]?token|auth[_-]?token|'
    r'refresh[_-]?token|bot[_-]?token|contrase(?:n|\xf1)a|clave)\s*[:=]\s*)([\'"]?)([^\s\'",;]{4,})\2',
    re.IGNORECASE,
)
ES_CRED_RE = re.compile(
    r'\b(\w*(?:password|passwd|token|secret|api[_-]?key|contrase(?:n|\xf1)a|clave)'
    r'(?:\s+[A-Za-z0-9_-]+){0,3}\s+(?:es|is)\s+)([\'"]?)([^\s\'",;]{4,})\2',
    re.IGNORECASE,
)
ENV_ASSIGN_RE = re.compile(r'(?m)^([ \t]*(?:export[ \t]+)?[A-Z][A-Z0-9_]{2,}[ \t]*=[ \t]*)(\S.*)$')
SAFE_ENV_VAL_RE = re.compile(r'^(?:true|false|yes|no|on|off|none|null|\d{1,6})$', re.IGNORECASE)
TOKEN_CAND_RE = re.compile(r'(?<![A-Za-z0-9_/\\.-])[A-Za-z0-9+/=_-]{24,}(?![A-Za-z0-9_/\\.-])')
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.IGNORECASE)


def _shannon(token: str) -> float:
    if not token:
        return 0.0
    counts: dict = {}
    for ch in token:
        counts[ch] = counts.get(ch, 0) + 1
    size = len(token)
    return -sum((n / size) * math.log2(n / size) for n in counts.values())


def _looks_like_secret_val(val: str) -> bool:
    if SAFE_ENV_VAL_RE.match(val):
        return False
    has_digit = any('0' <= c <= '9' for c in val)
    has_sym = any(not c.isalnum() for c in val)
    mixed_case = any('a' <= c <= 'z' for c in val) and any('A' <= c <= 'Z' for c in val)
    return has_digit or has_sym or (mixed_case and len(val) >= 8) or _shannon(val) >= 3.8


def _scrub_high_entropy(match: re.Match) -> str:
    tok = match.group(0)
    if UUID_RE.match(tok) or tok.startswith('http'):
        return tok
    has_lo = any('a' <= c <= 'z' for c in tok)
    has_hi = any('A' <= c <= 'Z' for c in tok)
    has_dg = any('0' <= c <= '9' for c in tok)
    return '[REDACTED]' if (has_lo and has_hi and has_dg and _shannon(tok) >= 3.8) else tok


def redact_secrets(text: str) -> str:
    '''Scrubs secrets from text while preserving normal prose, file paths, UUIDs and safe config values.'''
    out = PEM_RE.sub('[REDACTED_PRIVATE_KEY]', text or '')
    out = URL_AUTH_RE.sub(r'\1[REDACTED]@', out)
    out = BEARER_RE.sub(r'\1[REDACTED]', out)
    out = KNOWN_SECRET_RE.sub('[REDACTED]', out)
    out = ENV_ASSIGN_RE.sub(
        lambda m: m.group(0) if SAFE_ENV_VAL_RE.match(m.group(2).strip().strip('"\'')) else m.group(1) + '[REDACTED]',
        out,
    )
    out = COLON_CRED_RE.sub(
        lambda m: m.group(0) if SAFE_ENV_VAL_RE.match(m.group(3)) else m.group(1) + '[REDACTED]',
        out,
    )
    out = ES_CRED_RE.sub(
        lambda m: (m.group(1) + '[REDACTED]') if _looks_like_secret_val(m.group(3)) else m.group(0),
        out,
    )
    return TOKEN_CAND_RE.sub(_scrub_high_entropy, out)
