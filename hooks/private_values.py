"""Finds values that must never be in a post. Reports what kind it is, never the value itself."""

import os
import re
from pathlib import Path

KEYS = (
    r"\b[srp]k[-_](?:ant|live|test|proj)[-_][\w-]{16,}|\bsk-(?=[\w-]*\d)[\w-]{20,}",
    r"\b(?:gh[pousr]_|github_pat_)\w{20,}",
    r"\b(?:fmc_|whsec_)[\w-]{16,}",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    r"\bxox[a-z]-[\w-]{10,}",
    r"\bAIza[\w-]{35}",
    r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}",
    r"\bbearer\s+(?=[\w.~+/-]*\d)[\w.~+/-]{12,}|\bauthorization:\s*basic\s+[\w+/=]{12,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY",
    r"\b[a-z][a-z0-9+]*://[^\s:/@]*:[^\s/@]+@",
    r"[?&](?:api_?key|key|token|access_token|secret|signature|password)=[\w%.-]{6,}",
    r"hooks\.slack\.com/services/\w|discord(?:app)?\.com/api/webhooks/\d",
)
HOME = Path(os.path.expanduser("~"))
HOME_FOLDER = rf"|(?<![\w.]){re.escape(str(HOME))}\b" if len(HOME.parts) > 2 else ""
EVERYWHERE = {
    "a key or password": re.compile("|".join(KEYS), re.IGNORECASE),
    "an email address": re.compile(
        r"\b(?!git@)[\w.+-]+@(?!users\.noreply\.|example\.|\d)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.IGNORECASE),
    "a phone number": re.compile(r"(?<![\w.#/+-])\+(?=(?:[ ().-]{0,2}\d){10,15}(?!\d))\d"),
    "a private network address": re.compile(
        r"\b(?:10\.\d{1,3}|127\.0|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b"
        r"|://localhost\b|\blocalhost[:/]|\b0\.0\.0\.0\b|\[::1\]|\b[\w-]+\.(?:internal|lan|ts\.net)\b|://[\w.-]+\.local\b", re.IGNORECASE),
    "a folder on this computer": re.compile(rf"(?<![\w.])/Users/\w+|\b[A-Z]:\\Users\\\w+{HOME_FOLDER}"),
}
IN_PUBLIC = {
    "a link to a test site": re.compile(
        r"https?://(?:[a-z0-9]+[.-])*(?:staging|stage|preview|canary|qa)[.-]"
        r"|\.(?:ngrok(?:-free)?\.app|ngrok\.io|trycloudflare\.com)\b", re.IGNORECASE),
}
SECRET_NAME = re.compile(r"KEY|SECRET|TOKEN|PASS|PWD|CREDENTIAL|WEBHOOK|DSN|SALT|AUTH", re.IGNORECASE)
ORDINARY_NAME = re.compile(r"(?<!WEBHOOK)(?<!DSN)_(?:UR[LI]|ORIGINS?|HOST|DOMAIN|PREFIX|NAME|PATH|MODE|PROVIDER|ENABLED)$|PUBLIC", re.IGNORECASE)
ENV_LINE = re.compile(
    r"""^[ \t]*(?:export[ \t]+)?(\w+)[ \t]*=[ \t]*(?:"((?:[^"\\]|\\.)*)"|'([^']*)'|(.*?))[ \t]*(?:[ \t]#.*)?$""", re.MULTILINE)
SKIPPED_FOLDERS = {"node_modules", "vendor", "venv", "dist", "build", "target", "Pods"}
DEPTH = 3
MAX_CHARACTERS = 200_000


def find_private_values(post, folders, is_team_post):
    everything = "\n".join(texts(post))
    public = "\n".join(texts(post.get("publicText"))) if is_team_post else everything
    found = [kind for kind, pattern in EVERYWHERE.items() if pattern.search(everything)]
    found += [kind for kind, pattern in IN_PUBLIC.items() if pattern.search(public)]
    names = {name for folder in folders for name, value in env_secrets(folder) if value in everything}
    return found + [f"the value of {name}" for name in sorted(names)]


def texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from texts(item)


def env_secrets(folder):
    for file in env_files(folder):
        try:
            with file.open(encoding="utf-8", errors="ignore") as lines:
                content = lines.read(MAX_CHARACTERS)
        except OSError:
            continue
        for name, *values in ENV_LINE.findall(content):
            if SECRET_NAME.search(name) and not ORDINARY_NAME.search(name):
                yield from ((name, line) for line in "".join(values).splitlines() if len(line) >= 8)


def env_files(folder):
    deepest = 0 if Path(folder).resolve() in (HOME.resolve(), Path("/")) else DEPTH
    for path, folders, files in os.walk(folder):
        depth = len(Path(path).relative_to(folder).parts)
        folders[:] = [name for name in folders if depth < deepest and name not in SKIPPED_FOLDERS and not name.startswith(".")]
        found = [Path(path) / name for name in files if name.startswith(".env")]
        yield from (file for file in found if file.is_file() and file.suffix not in {".example", ".sample", ".template"})
