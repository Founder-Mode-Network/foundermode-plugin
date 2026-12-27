use regex::Regex;
use serde::Serialize;
use serde_json::Value;
use std::collections::HashSet;
use std::env;
use std::fs;
use std::io::{self, IsTerminal, Read, Write};
use std::path::PathBuf;

use crate::git::expand_tilde;

#[derive(Serialize, Clone)]
struct Finding {
    category: String,
    rule: String,
    preview: String,
    start: usize,
    end: usize,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RedactResult {
    ok: bool,
    blocked: bool,
    findings_count: usize,
    findings: Vec<Finding>,
    redacted_preview: String,
}

struct RuleSpec {
    category: &'static str,
    name: &'static str,
    pattern: &'static str,
    prefilter: fn(&str) -> bool,
}

fn has_ascii_icase(hay: &str, needle_lower: &str) -> bool {
    let h = hay.as_bytes();
    let n = needle_lower.as_bytes();
    if n.is_empty() || h.len() < n.len() {
        return false;
    }
    h.windows(n.len()).any(|w| {
        w.iter()
            .zip(n.iter())
            .all(|(&a, &b)| a.to_ascii_lowercase() == b)
    })
}

fn pf_fmc(s: &str) -> bool {
    s.contains("fmc_")
}
fn pf_sk_ant(s: &str) -> bool {
    s.contains("sk-ant-")
}
fn pf_sk_rk(s: &str) -> bool {
    s.contains("sk_") || s.contains("rk_")
}
fn pf_sk_dash(s: &str) -> bool {
    s.contains("sk-")
}
fn pf_gh_tok(s: &str) -> bool {
    s.contains("ghp_")
        || s.contains("gho_")
        || s.contains("ghu_")
        || s.contains("ghs_")
        || s.contains("ghr_")
}
fn pf_gh_pat(s: &str) -> bool {
    s.contains("github_pat_")
}
fn pf_aws(s: &str) -> bool {
    s.contains("AKIA") || s.contains("ASIA")
}
fn pf_slack(s: &str) -> bool {
    s.contains("xox")
}
fn pf_google(s: &str) -> bool {
    s.contains("AIza")
}
fn pf_jwt(s: &str) -> bool {
    s.contains("eyJ")
}
fn pf_priv_key(s: &str) -> bool {
    s.contains("PRIVATE KEY-----")
}
fn pf_url_creds(s: &str) -> bool {
    s.contains("://") && s.contains('@')
}
fn pf_env_secret(s: &str) -> bool {
    s.contains('=')
        && (s.contains("SECRET")
            || s.contains("API_KEY")
            || s.contains("ACCESS_KEY")
            || s.contains("PRIVATE_KEY")
            || s.contains("AUTH_TOKEN")
            || s.contains("ACCESS_TOKEN")
            || s.contains("PASSWORD")
            || s.contains("PASSWD")
            || s.contains("DATABASE_URL"))
}
fn pf_priv_ip(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    s.contains("10.")
        || s.contains("192.168.")
        || s.contains("172.")
        || s.contains("100.")
        || s.contains("127.0.0.1")
}
fn pf_localhost(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    has_ascii_icase(s, "localhost:")
}
fn pf_internal_host(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    has_ascii_icase(s, ".internal")
        || has_ascii_icase(s, ".local")
        || has_ascii_icase(s, ".corp")
        || has_ascii_icase(s, ".lan")
}
fn pf_staging(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    s.contains("://")
        && (has_ascii_icase(s, "://staging")
            || has_ascii_icase(s, "://stage")
            || has_ascii_icase(s, "://stg")
            || has_ascii_icase(s, "://dev")
            || has_ascii_icase(s, "://preview")
            || has_ascii_icase(s, "://canary")
            || has_ascii_icase(s, "://internal")
            || has_ascii_icase(s, "://admin")
            || has_ascii_icase(s, "://test")
            || has_ascii_icase(s, "://qa"))
}
fn pf_tunnel(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    s.contains("://")
        && (has_ascii_icase(s, "ngrok")
            || has_ascii_icase(s, "trycloudflare")
            || has_ascii_icase(s, "localtunnel"))
}
fn pf_email(s: &str) -> bool {
    s.contains('@')
}
fn pf_ssn(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    let b = s.as_bytes();
    if b.len() < 11 {
        return false;
    }
    for i in 0..=b.len() - 11 {
        if b[i + 3] == b'-'
            && b[i + 6] == b'-'
            && b[i].is_ascii_digit()
            && b[i + 1].is_ascii_digit()
            && b[i + 2].is_ascii_digit()
            && b[i + 4].is_ascii_digit()
            && b[i + 5].is_ascii_digit()
            && b[i + 7].is_ascii_digit()
            && b[i + 8].is_ascii_digit()
            && b[i + 9].is_ascii_digit()
            && b[i + 10].is_ascii_digit()
        {
            return true;
        }
    }
    false
}
fn pf_phone(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    let b = s.as_bytes();
    if b.len() < 8 {
        return false;
    }
    for i in 0..=b.len() - 8 {
        if matches!(
            b[i + 3],
            b' ' | b'\t' | b'\n' | b'\r' | b'\x0b' | b'\x0c' | b'.' | b'-'
        )
            && b[i].is_ascii_digit()
            && b[i + 1].is_ascii_digit()
            && b[i + 2].is_ascii_digit()
            && b[i + 4].is_ascii_digit()
            && b[i + 5].is_ascii_digit()
            && b[i + 6].is_ascii_digit()
            && b[i + 7].is_ascii_digit()
        {
            return true;
        }
    }
    false
}
fn pf_cc(s: &str) -> bool {
    if !s.is_ascii() {
        return true;
    }
    let mut digits = 0u32;
    for b in s.bytes() {
        if b.is_ascii_digit() {
            digits += 1;
            if digits >= 13 {
                return true;
            }
        } else if b != b' ' && b != b'-' {
            digits = 0;
        }
    }
    false
}

const RULES: &[RuleSpec] = &[
    RuleSpec {
        category: "secret",
        name: "foundermode_pat",
        pattern: r"\bfmc_[A-Za-z0-9_-]{16,}\b",
        prefilter: pf_fmc,
    },
    RuleSpec {
        category: "secret",
        name: "anthropic_key",
        pattern: r"\bsk-ant-[A-Za-z0-9_-]{20,}\b",
        prefilter: pf_sk_ant,
    },
    RuleSpec {
        category: "secret",
        name: "openai_or_stripe_secret",
        pattern: r"\b(?:sk|rk)_(?:live|test|proj)_[A-Za-z0-9_-]{16,}\b",
        prefilter: pf_sk_rk,
    },
    RuleSpec {
        category: "secret",
        name: "generic_sk_key",
        pattern: r"\bsk-[A-Za-z0-9_-]{20,}\b",
        prefilter: pf_sk_dash,
    },
    RuleSpec {
        category: "secret",
        name: "github_token",
        pattern: r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b",
        prefilter: pf_gh_tok,
    },
    RuleSpec {
        category: "secret",
        name: "github_pat",
        pattern: r"\bgithub_pat_[A-Za-z0-9_]{20,}\b",
        prefilter: pf_gh_pat,
    },
    RuleSpec {
        category: "secret",
        name: "aws_access_key",
        pattern: r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
        prefilter: pf_aws,
    },
    RuleSpec {
        category: "secret",
        name: "slack_token",
        pattern: r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",
        prefilter: pf_slack,
    },
    RuleSpec {
        category: "secret",
        name: "google_api_key",
        pattern: r"\bAIza[0-9A-Za-z_-]{35}\b",
        prefilter: pf_google,
    },
    RuleSpec {
        category: "secret",
        name: "jwt_token",
        pattern: r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
        prefilter: pf_jwt,
    },
    RuleSpec {
        category: "secret",
        name: "private_key_block",
        pattern: r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----",
        prefilter: pf_priv_key,
    },
    RuleSpec {
        category: "secret",
        name: "url_with_credentials",
        pattern: r"(?i)\b(?:https?|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?)://[^\s:/@]+:[^\s@]+@[^\s]+",
        prefilter: pf_url_creds,
    },
    RuleSpec {
        category: "secret",
        name: "env_secret_assignment",
        pattern: r#"\b[A-Z0-9_]*(?:SECRET|API_KEY|ACCESS_KEY|PRIVATE_KEY|AUTH_TOKEN|ACCESS_TOKEN|PASSWORD|PASSWD|DATABASE_URL)\s*=\s*['"]?[^\s'",;]{6,}['"]?"#,
        prefilter: pf_env_secret,
    },
    RuleSpec {
        category: "private_ip",
        name: "rfc1918_or_tailscale_ip",
        pattern: r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|127\.0\.0\.1)\b",
        prefilter: pf_priv_ip,
    },
    RuleSpec {
        category: "private_ip",
        name: "localhost_url",
        pattern: r"(?i)\b(?:https?://)?localhost(?::\d{2,5})\b",
        prefilter: pf_localhost,
    },
    RuleSpec {
        category: "private_ip",
        name: "internal_hostname",
        pattern: r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:internal|local|corp|lan)\b",
        prefilter: pf_internal_host,
    },
    RuleSpec {
        category: "staging_url",
        name: "staging_subdomain",
        pattern: r"(?i)\bhttps?://(?:staging|stage|stg|dev|preview|canary|internal|admin|test|qa)[.-][a-z0-9.-]+\.[a-z]{2,}(?:/[^\s]*)?",
        prefilter: pf_staging,
    },
    RuleSpec {
        category: "staging_url",
        name: "ephemeral_tunnel_or_preview",
        pattern: r"(?i)\bhttps?://[a-z0-9.-]+\.(?:ngrok(?:-free)?\.app|ngrok\.io|trycloudflare\.com|localtunnel\.me)(?:/[^\s]*)?",
        prefilter: pf_tunnel,
    },
    RuleSpec {
        category: "pii",
        name: "email_address",
        pattern: r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        prefilter: pf_email,
    },
    RuleSpec {
        category: "pii",
        name: "us_ssn",
        pattern: r"\b\d{3}-\d{2}-\d{4}\b",
        prefilter: pf_ssn,
    },
    RuleSpec {
        category: "pii",
        name: "phone_number",
        pattern: r"(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b",
        prefilter: pf_phone,
    },
    RuleSpec {
        category: "pii",
        name: "credit_card",
        pattern: r"\b(?:\d[ -]*?){13,19}\b",
        prefilter: pf_cc,
    },
];

fn luhn_valid(val: &str) -> bool {
    let digits: Vec<u8> = val
        .bytes()
        .filter(|b| b.is_ascii_digit())
        .map(|b| b - b'0')
        .collect();
    if !(13..=19).contains(&digits.len()) {
        return false;
    }
    let mut total: u32 = 0;
    for (idx, &d) in digits.iter().rev().enumerate() {
        let mut num = d as u32;
        if idx % 2 == 1 {
            num *= 2;
            if num > 9 {
                num -= 9;
            }
        }
        total += num;
    }
    total % 10 == 0
}

fn mask_value(val: &str) -> String {
    let chars: Vec<char> = val.chars().collect();
    if chars.len() <= 8 {
        return "***".to_string();
    }
    let head: String = chars[..4].iter().collect();
    let tail: String = chars[chars.len() - 3..].iter().collect();
    format!("{head}...{tail}")
}

fn is_safe_email(val: &str) -> bool {
    if let Some((_, domain)) = val.split_once('@') {
        let d = domain.to_ascii_lowercase();
        return matches!(
            d.as_str(),
            "example.com" | "example.org" | "users.noreply.github.com"
        );
    }
    false
}

fn is_allowlisted_url(val: &str, allowlisted: &[String]) -> bool {
    if allowlisted.is_empty() {
        return false;
    }
    let Some((_, rest)) = val.split_once("://") else {
        return false;
    };
    let auth_end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let authority = &rest[..auth_end];
    let host_port = authority.rsplit_once('@').map_or(authority, |(_, hp)| hp);
    let host = if let Some(stripped) = host_port.strip_prefix('[') {
        stripped.split(']').next().unwrap_or("")
    } else {
        host_port.split(':').next().unwrap_or("")
    }
    .to_ascii_lowercase();

    allowlisted
        .iter()
        .any(|d| host == *d || host.ends_with(&format!(".{d}")))
}

fn is_prev_word_char(text: &str, byte_pos: usize) -> bool {
    if byte_pos == 0 {
        return false;
    }
    if let Some(ch) = text[..byte_pos].chars().next_back() {
        return ch.is_alphanumeric() || ch == '_';
    }
    false
}

fn byte_to_char_index(text: &str, byte_idx: usize) -> usize {
    if text.is_ascii() {
        byte_idx
    } else {
        text[..byte_idx].chars().count()
    }
}

pub fn run(args: &[String]) -> u8 {
    let mut text_arg: Option<String> = None;
    let mut file_arg: Option<String> = None;
    let mut config_arg: Option<String> = None;
    let mut sanitize = false;

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--sanitize" => sanitize = true,
            "--text" if i + 1 < args.len() => {
                text_arg = Some(args[i + 1].clone());
                i += 1;
            }
            "--file" if i + 1 < args.len() => {
                file_arg = Some(args[i + 1].clone());
                i += 1;
            }
            "--config" if i + 1 < args.len() => {
                config_arg = Some(args[i + 1].clone());
                i += 1;
            }
            s if s.starts_with("--text=") => text_arg = Some(s["--text=".len()..].to_string()),
            s if s.starts_with("--file=") => file_arg = Some(s["--file=".len()..].to_string()),
            s if s.starts_with("--config=") => config_arg = Some(s["--config=".len()..].to_string()),
            _ => {}
        }
        i += 1;
    }

    let text = if let Some(t) = text_arg {
        t
    } else if let Some(fp) = file_arg {
        match fs::read_to_string(expand_tilde(&fp)) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("Failed to read file: {e}");
                return 1;
            }
        }
    } else if !io::stdin().is_terminal() {
        let mut buf = String::new();
        if io::stdin().read_to_string(&mut buf).is_err() {
            return 1;
        }
        buf
    } else {
        eprintln!("Provide --text, --file, or pipe text via stdin.");
        return 1;
    };

    let config_path: PathBuf = if let Some(cp) = config_arg {
        expand_tilde(&cp)
    } else if let Ok(ec) = env::var("FOUNDERMODE_CONFIG") {
        if ec.is_empty() {
            expand_tilde("~/.foundermode/config.json")
        } else {
            expand_tilde(&ec)
        }
    } else {
        expand_tilde("~/.foundermode/config.json")
    };

    let mut block_on_match = true;
    let mut allowlisted: Vec<String> = Vec::new();
    let mut extra_patterns: Vec<(String, String)> = Vec::new();

    if let Ok(raw_cfg) = fs::read_to_string(&config_path) {
        if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&raw_cfg) {
            if let Some(Value::Object(red)) = map.get("redaction") {
                if let Some(Value::Bool(b)) = red.get("blockOnMatch") {
                    block_on_match = *b;
                }
                if let Some(Value::Array(arr)) = red.get("allowlistedDomains") {
                    for v in arr {
                        if let Some(s) = v.as_str() {
                            allowlisted.push(s.to_ascii_lowercase());
                        }
                    }
                }
                if let Some(Value::Array(arr)) = red.get("extraPatterns") {
                    for (idx, v) in arr.iter().enumerate() {
                        if let Some(s) = v.as_str() {
                            if !s.trim().is_empty() {
                                extra_patterns.push((format!("custom_{idx}"), s.to_string()));
                            }
                        }
                    }
                }
            }
        }
    }

    let mut findings: Vec<Finding> = Vec::new();
    let mut spans: Vec<(usize, usize, String)> = Vec::new();

    for rule in RULES {
        if !(rule.prefilter)(&text) {
            continue;
        }
        let Ok(re) = Regex::new(rule.pattern) else {
            continue;
        };
        if rule.name == "phone_number" {
            // Advance one char on lookbehind rejection so embedded numbers like `phone+1 415-555-0199` are not skipped
            let mut pos = 0usize;
            while pos < text.len() {
                let Some(m) = re.find_at(&text, pos) else {
                    break;
                };
                if is_prev_word_char(&text, m.start()) {
                    let step = text[m.start()..]
                        .chars()
                        .next()
                        .map_or(1, char::len_utf8);
                    pos = m.start() + step;
                    continue;
                }
                let val = m.as_str();
                findings.push(Finding {
                    category: rule.category.to_string(),
                    rule: rule.name.to_string(),
                    preview: mask_value(val),
                    start: byte_to_char_index(&text, m.start()),
                    end: byte_to_char_index(&text, m.end()),
                });
                spans.push((m.start(), m.end(), format!("[REDACTED:{}]", rule.category)));
                pos = if m.end() > m.start() {
                    m.end()
                } else {
                    m.start() + 1
                };
            }
            continue;
        }
        for m in re.find_iter(&text) {
            let val = m.as_str();
            if rule.name == "credit_card" && !luhn_valid(val) {
                continue;
            }
            if rule.name == "email_address" && is_safe_email(val) {
                continue;
            }
            if rule.category == "staging_url" && is_allowlisted_url(val, &allowlisted) {
                continue;
            }
            findings.push(Finding {
                category: rule.category.to_string(),
                rule: rule.name.to_string(),
                preview: mask_value(val),
                start: byte_to_char_index(&text, m.start()),
                end: byte_to_char_index(&text, m.end()),
            });
            spans.push((m.start(), m.end(), format!("[REDACTED:{}]", rule.category)));
        }
    }

    for (rule_name, pat) in extra_patterns {
        let re = match Regex::new(&pat) {
            Ok(r) => r,
            Err(err) => {
                eprintln!("foundermode-gate: skipping unsupported extraPattern {rule_name}: {err}");
                continue;
            }
        };
        for m in re.find_iter(&text) {
            let val = m.as_str();
            findings.push(Finding {
                category: "custom".to_string(),
                rule: rule_name.clone(),
                preview: mask_value(val),
                start: byte_to_char_index(&text, m.start()),
                end: byte_to_char_index(&text, m.end()),
            });
            spans.push((m.start(), m.end(), "[REDACTED:custom]".to_string()));
        }
    }

    findings.sort_by(|a, b| {
        a.start
            .cmp(&b.start)
            .then_with(|| (b.end - b.start).cmp(&(a.end - a.start)))
    });
    let mut seen_spans: HashSet<(usize, usize)> = HashSet::new();
    let mut unique_findings: Vec<Finding> = Vec::with_capacity(findings.len());
    for f in findings {
        if seen_spans.insert((f.start, f.end)) {
            unique_findings.push(f);
        }
    }

    let sanitized = if spans.is_empty() {
        text.clone()
    } else {
        fn category_rank(repl: &str) -> u8 {
            match repl {
                "[REDACTED:secret]" => 1,
                "[REDACTED:private_ip]" => 2,
                "[REDACTED:staging_url]" => 3,
                "[REDACTED:pii]" => 4,
                _ => 5,
            }
        }
        spans.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| b.1.cmp(&a.1)));
        let mut merged: Vec<(usize, usize, String)> = Vec::with_capacity(spans.len());
        for (start, end, repl) in spans {
            if let Some(last) = merged.last_mut() {
                if start < last.1 {
                    if end > last.1 {
                        last.1 = end;
                    }
                    if category_rank(&repl) < category_rank(&last.2) {
                        last.2 = repl;
                    }
                    continue;
                }
            }
            merged.push((start, end, repl));
        }
        let mut out = String::with_capacity(text.len() + 64);
        let mut cursor = 0usize;
        for (start, end, repl) in merged {
            if start > cursor {
                out.push_str(&text[cursor..start]);
            }
            out.push_str(&repl);
            cursor = end;
        }
        if cursor < text.len() {
            out.push_str(&text[cursor..]);
        }
        out
    };

    if sanitize {
        let _ = io::stdout().write_all(sanitized.as_bytes());
        return 0;
    }

    let blocked = !unique_findings.is_empty() && block_on_match;
    let res = RedactResult {
        ok: !blocked,
        blocked,
        findings_count: unique_findings.len(),
        redacted_preview: if unique_findings.is_empty() {
            text
        } else {
            sanitized
        },
        findings: unique_findings,
    };

    if let Ok(out) = serde_json::to_string_pretty(&res) {
        let _ = writeln!(io::stdout(), "{out}");
    }
    if blocked { 2 } else { 0 }
}
