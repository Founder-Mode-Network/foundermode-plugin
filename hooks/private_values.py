"""Finds values that must never be in a post. Reports what kind it is, never the value itself."""

import re
from pathlib import Path

KEYS = (
    r"\b(?:sk|rk|pk)[-_](?:ant|live|test|proj)[-_][\w-]{16,}|\bsk-[\w-]{20,}",
    r"\b(?:gh[pousr]_|github_pat_)\w{20,}",
    r"\bfmc_[\w-]{16,}",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    r"\bxox[a-z]-[\w-]{10,}",
    r"\bAIza[\w-]{35}",
    r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\b[a-z][a-z0-9+]*://[^\s:/@]+:[^\s@]+@",
)
EVERYWHERE = {
    "a key or password": re.compile("|".join(KEYS), re.IGNORECASE),
    "an email address": re.compile(r"\b[\w.+-]+@(?!users\.noreply\.|example\.)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.IGNORECASE),
    "a phone number": re.compile(r"(?<![\w.#/-])\+\d[\d\s().-]{7,14}\d\b"),
    "a private network address": re.compile(
        r"\b(?:10\.\d{1,3}|127\.0|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b"
        r"|\blocalhost:\d+|\b[\w-]+\.(?:internal|local|lan|ts\.net)\b"
    ),
    "a folder on this computer": re.compile(r"(?:/Users|/home)/\w+|[A-Z]:\\Users\\\w+"),
}
IN_PUBLIC = {
    "a link to a test site": re.compile(
        r"https?://(?:[\w-]+[.-])*(?:staging|stage|preview|canary|dev|test|qa|admin)[.-][\w.-]+"
        r"|https?://[\w.-]+\.(?:ngrok(?:-free)?\.app|ngrok\.io|trycloudflare\.com)", re.IGNORECASE),
}


def find_private_values(post, folder, is_team_post):
    everything = "\n".join(texts(post))
    public = post.get("publicText") or "" if is_team_post else everything
    found = [kind for kind, pattern in EVERYWHERE.items() if pattern.search(everything)]
    found += [kind for kind, pattern in IN_PUBLIC.items() if pattern.search(public)]
    return found + [f"the value of {name}" for name, value in env_values(folder) if value in everything]


def texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from texts(item)


def env_values(folder):
    """Secrets from the project's own .env files. A short or simple value such as `production` is no secret."""
    files = (file for depth in ("", "*/", "*/*/") for file in Path(folder).glob(f"{depth}.env*"))
    for file in files:
        if not file.is_file() or file.name.endswith((".example", ".sample", ".template")):
            continue
        for line in file.read_text(encoding="utf-8", errors="ignore").splitlines():
            name, separator, value = line.removeprefix("export ").partition("=")
            value = value.strip().strip("\"'")
            if separator and is_secret(value):
                yield name.strip(), value


def is_secret(value):
    is_plain_link = re.fullmatch(r"https?://[^@]*", value)
    return len(value) >= 12 and not is_plain_link and re.search(r"\d", value) and re.search(r"[A-Za-z]", value)
