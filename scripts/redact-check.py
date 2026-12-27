#!/usr/bin/env python3
"""Deterministic privacy, secret, private-IP, staging-URL, and PII scanner.

Runs before any agent update is posted to Founder Mode. Zero external deps
(also python3 -S compatible). Exit code 0 = clean; exit code 2 = blocked.
"""

from __future__ import annotations

import json
import os
import re
import sys

RULES = [
    ("secret", "foundermode_pat", re.compile(r"\bfmc_[A-Za-z0-9_-]{16,}\b")),
    ("secret", "anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("secret", "openai_or_stripe_secret", re.compile(r"\b(?:sk|rk)_(?:live|test|proj)_[A-Za-z0-9_-]{16,}\b")),
    ("secret", "generic_sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("secret", "github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("secret", "github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("secret", "aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("secret", "slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("secret", "google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("secret", "jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("secret", "private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("secret", "url_with_credentials", re.compile(r"\b(?:https?|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?)://[^\s:/@]+:[^\s@]+@[^\s]+", re.I)),
    ("secret", "env_secret_assignment", re.compile(r"\b[A-Z0-9_]*(?:SECRET|API_KEY|ACCESS_KEY|PRIVATE_KEY|AUTH_TOKEN|ACCESS_TOKEN|PASSWORD|PASSWD|DATABASE_URL)\s*=\s*['\"]?[^\s'\",;]{6,}['\"]?")),
    ("private_ip", "rfc1918_or_tailscale_ip", re.compile(
        r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|"
        r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
        r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|127\.0\.0\.1)\b"
    )),
    ("private_ip", "localhost_url", re.compile(r"\b(?:https?://)?localhost(?::\d{2,5})\b", re.I)),
    ("private_ip", "internal_hostname", re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:internal|local|corp|lan)\b", re.I)),
    ("staging_url", "staging_subdomain", re.compile(r"\bhttps?://(?:staging|stage|stg|dev|preview|canary|internal|admin|test|qa)[.-][a-z0-9.-]+\.[a-z]{2,}(?:/[^\s]*)?", re.I)),
    ("staging_url", "ephemeral_tunnel_or_preview", re.compile(r"\bhttps?://[a-z0-9.-]+\.(?:ngrok(?:-free)?\.app|ngrok\.io|trycloudflare\.com|localtunnel\.me)(?:/[^\s]*)?", re.I)),
    ("pii", "email_address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("pii", "us_ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("pii", "phone_number", re.compile(r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b")),
    ("pii", "credit_card", re.compile(r"\b(?:\d[ -]*?){13,19}\b")),
]

SAFE_EMAIL_DOMAINS = frozenset({"example.com", "example.org", "users.noreply.github.com"})
NON_DIGIT_RE = re.compile(r"\D")
URL_HOST_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^/?#@]*@)?(\[[^\]]+\]|[^/:?#]+)")
CATEGORY_RANK = {
    "[REDACTED:secret]": 1,
    "[REDACTED:private_ip]": 2,
    "[REDACTED:staging_url]": 3,
    "[REDACTED:pii]": 4,
    "[REDACTED:custom]": 5,
}


def parse_args(argv: list[str]) -> dict:
    opts = {"text": None, "file": None, "config": None, "sanitize": False}
    i = 0
    n = len(argv)
    while i < n:
        a = argv[i]
        if a == "--sanitize":
            opts["sanitize"] = True
        elif a in ("--text", "--file", "--config"):
            if i + 1 < n:
                opts[a[2:]] = argv[i + 1]
                i += 1
        elif a.startswith("--text="):
            opts["text"] = a.split("=", 1)[1]
        elif a.startswith("--file="):
            opts["file"] = a.split("=", 1)[1]
        elif a.startswith("--config="):
            opts["config"] = a.split("=", 1)[1]
        i += 1
    return opts


def luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not (digits.isascii() and digits.isdigit()):
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        num = ord(ch) - 48
        if idx & 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def mask_value(value: str) -> str:
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-3:]}"


def load_redaction_config(config_path: str) -> dict:
    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("redaction"), dict):
                return data["redaction"]
    except (OSError, ValueError):
        pass
    return {}


def is_allowlisted_url(value: str, allowlisted_domains: list[str]) -> bool:
    if not allowlisted_domains:
        return False
    m = URL_HOST_RE.match(value)
    if not m:
        return False
    host = m.group(1).strip("[]").lower()
    return any(host == d or host.endswith(f".{d}") for d in allowlisted_domains)


def scan_text(text: str, config: dict):
    allowlisted = [d.lower() for d in config.get("allowlistedDomains", []) if isinstance(d, str)]
    rules = list(RULES)
    for idx, raw in enumerate(config.get("extraPatterns", [])):
        if isinstance(raw, str) and raw.strip():
            try:
                rules.append(("custom", f"custom_{idx}", re.compile(raw)))
            except re.error:
                pass

    findings = []
    spans = []
    for category, rule_name, pattern in rules:
        for match in pattern.finditer(text):
            val = match.group(0)
            if rule_name == "credit_card":
                digits = NON_DIGIT_RE.sub("", val)
                if not luhn_valid(digits):
                    continue
            elif rule_name == "email_address":
                domain = val.split("@", 1)[-1].lower()
                if domain in SAFE_EMAIL_DOMAINS:
                    continue
            elif category == "staging_url" and is_allowlisted_url(val, allowlisted):
                continue
            start, end = match.start(), match.end()
            findings.append({
                "category": category,
                "rule": rule_name,
                "preview": mask_value(val),
                "start": start,
                "end": end,
            })
            spans.append((start, end, f"[REDACTED:{category}]"))

    unique_findings = []
    seen_spans = set()
    for finding in sorted(findings, key=lambda f: (f["start"], -(f["end"] - f["start"]))):
        key = (finding["start"], finding["end"])
        if key not in seen_spans:
            seen_spans.add(key)
            unique_findings.append(finding)

    sanitized = text
    if spans:
        merged_spans = []
        for start, end, repl in sorted(spans, key=lambda s: (s[0], -s[1])):
            if merged_spans and start < merged_spans[-1][1]:
                prev_start, prev_end, prev_repl = merged_spans[-1]
                new_end = end if end > prev_end else prev_end
                new_repl = repl if CATEGORY_RANK.get(repl, 99) < CATEGORY_RANK.get(prev_repl, 99) else prev_repl
                merged_spans[-1] = (prev_start, new_end, new_repl)
            else:
                merged_spans.append((start, end, repl))
        for start, end, repl in reversed(merged_spans):
            sanitized = sanitized[:start] + repl + sanitized[end:]

    return unique_findings, sanitized


def main() -> int:
    opts = parse_args(sys.argv[1:])
    if opts["text"] is not None:
        text = opts["text"]
    elif opts["file"]:
        with open(os.path.expanduser(opts["file"]), "r", encoding="utf-8") as fh:
            text = fh.read()
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        sys.stderr.write("Provide --text, --file, or pipe text via stdin.\n")
        return 1

    home = os.path.expanduser("~")
    config_path = os.path.expanduser(opts["config"] or os.environ.get("FOUNDERMODE_CONFIG") or os.path.join(home, ".foundermode", "config.json"))
    redaction_cfg = load_redaction_config(config_path)
    block_on_match = bool(redaction_cfg.get("blockOnMatch", True))

    findings, sanitized = scan_text(text, redaction_cfg)
    blocked = bool(findings) and block_on_match

    if opts["sanitize"]:
        sys.stdout.write(sanitized)
        return 0

    result = {
        "ok": not blocked,
        "blocked": blocked,
        "findingsCount": len(findings),
        "findings": findings,
        "redactedPreview": sanitized if findings else text,
    }
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 2 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(main())
