#!/usr/bin/env python3
"""Deterministic privacy, secret, private-IP, staging-URL, and PII scanner.

Runs before any agent update is posted to Founder Mode. Zero external deps.
Exit code 0 = clean; exit code 2 = blocked due to redaction findings.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Pattern, Tuple
from urllib.parse import urlparse


RULES: List[Tuple[str, str, Pattern[str]]] = [
    # Secrets & API keys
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
    (
        "secret",
        "url_with_credentials",
        re.compile(r"\b(?:https?|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?)://[^\s:/@]+:[^\s@]+@[^\s]+", re.I),
    ),
    (
        "secret",
        "env_secret_assignment",
        re.compile(
            r"\b[A-Z0-9_]*(?:SECRET|API_KEY|ACCESS_KEY|PRIVATE_KEY|AUTH_TOKEN|ACCESS_TOKEN|PASSWORD|PASSWD|DATABASE_URL)\s*=\s*['\"]?[^\s'\",;]{6,}['\"]?"
        ),
    ),
    # Private IPs & internal hosts
    (
        "private_ip",
        "rfc1918_or_tailscale_ip",
        re.compile(
            r"\b(?:"
            r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
            r"192\.168\.\d{1,3}\.\d{1,3}|"
            r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
            r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|"
            r"127\.0\.0\.1"
            r")\b"
        ),
    ),
    ("private_ip", "localhost_url", re.compile(r"\b(?:https?://)?localhost(?::\d{2,5})\b", re.I)),
    ("private_ip", "internal_hostname", re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:internal|local|corp|lan)\b", re.I)),
    # Staging / preview URLs
    (
        "staging_url",
        "staging_subdomain",
        re.compile(
            r"\bhttps?://(?:staging|stage|stg|dev|preview|canary|internal|admin|test|qa)[.-][a-z0-9.-]+\.[a-z]{2,}(?:/[^\s]*)?",
            re.I,
        ),
    ),
    (
        "staging_url",
        "ephemeral_tunnel_or_preview",
        re.compile(
            r"\bhttps?://[a-z0-9.-]+\.(?:ngrok(?:-free)?\.app|ngrok\.io|trycloudflare\.com|localtunnel\.me)(?:/[^\s]*)?",
            re.I,
        ),
    ),
    # PII
    ("pii", "email_address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("pii", "us_ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("pii", "phone_number", re.compile(r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b")),
    ("pii", "credit_card", re.compile(r"\b(?:\d[ -]*?){13,19}\b")),
]

SAFE_EMAIL_DOMAINS = {"example.com", "example.org", "users.noreply.github.com"}


def luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        num = int(ch)
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def mask_value(value: str) -> str:
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-3:]}"


def load_redaction_config(config_path: Path) -> Dict[str, Any]:
    try:
        if config_path.is_file():
            data = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("redaction"), dict):
                return data["redaction"]
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def is_allowlisted_url(value: str, allowlisted_domains: List[str]) -> bool:
    if not allowlisted_domains:
        return False
    try:
        host = (urlparse(value).hostname or "").lower()
    except ValueError:
        return False
    return any(host == d.lower() or host.endswith(f".{d.lower()}") for d in allowlisted_domains)


def scan_text(text: str, config: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
    allowlisted = [str(d) for d in config.get("allowlistedDomains", []) if isinstance(d, str)]
    extra_patterns: List[Tuple[str, str, Pattern[str]]] = []
    for idx, raw in enumerate(config.get("extraPatterns", [])):
        if isinstance(raw, str) and raw.strip():
            try:
                extra_patterns.append(("custom", f"custom_{idx}", re.compile(raw)))
            except re.error:
                pass

    findings: List[Dict[str, Any]] = []
    spans: List[Tuple[int, int, str]] = []

    for category, rule_name, pattern in RULES + extra_patterns:
        for match in pattern.finditer(text):
            val = match.group(0)
            if rule_name == "credit_card":
                digits = re.sub(r"\D", "", val)
                if not luhn_valid(digits):
                    continue
            if rule_name == "email_address":
                domain = val.split("@", 1)[-1].lower()
                if domain in SAFE_EMAIL_DOMAINS:
                    continue
            if category == "staging_url" and is_allowlisted_url(val, allowlisted):
                continue
            findings.append(
                {
                    "category": category,
                    "rule": rule_name,
                    "preview": mask_value(val),
                    "start": match.start(),
                    "end": match.end(),
                }
            )
            spans.append((match.start(), match.end(), f"[REDACTED:{category}]"))

    # Deduplicate overlapping findings by span start/end
    unique_findings: List[Dict[str, Any]] = []
    seen_spans = set()
    for finding in sorted(findings, key=lambda f: (f["start"], -(f["end"] - f["start"]))):
        key = (finding["start"], finding["end"])
        if key not in seen_spans:
            seen_spans.add(key)
            unique_findings.append(finding)

    # Build sanitized text from non-overlapping spans
    sanitized = text
    merged_spans: List[Tuple[int, int, str]] = []
    for start, end, repl in sorted(spans, key=lambda s: (s[0], -s[1])):
        if not merged_spans or start >= merged_spans[-1][1]:
            merged_spans.append((start, end, repl))
    for start, end, repl in reversed(merged_spans):
        sanitized = sanitized[:start] + repl + sanitized[end:]

    return unique_findings, sanitized


def main() -> int:
    parser = argparse.ArgumentParser(description="Check agent update text for secrets, private IPs, staging URLs, and PII.")
    parser.add_argument("--text", default=None, help="Text string to scan.")
    parser.add_argument("--file", default=None, help="File path to scan.")
    parser.add_argument("--config", default=None, help="Path to ~/.foundermode/config.json.")
    parser.add_argument("--sanitize", action="store_true", help="Print only the sanitized text to stdout.")
    args = parser.parse_args()

    if args.text is not None:
        text = args.text
    elif args.file:
        text = Path(args.file).expanduser().read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        parser.error("Provide --text, --file, or pipe text via stdin.")
        return 1

    config_path = Path(
        args.config or os.environ.get("FOUNDERMODE_CONFIG") or (Path.home() / ".foundermode" / "config.json")
    ).expanduser()
    redaction_cfg = load_redaction_config(config_path)
    block_on_match = bool(redaction_cfg.get("blockOnMatch", True))

    findings, sanitized = scan_text(text, redaction_cfg)
    blocked = bool(findings) and block_on_match

    if args.sanitize:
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
