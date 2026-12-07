"""Prepare user-visible conversation text for publication in a private diary."""

import re
import subprocess

PRIVATE_KEY = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)", re.S)
CREDENTIAL = re.compile(
    r"""(?ix)
    (?:\b(?:authorization|proxy-authorization)\s*:\s*(?:bearer|basic)\s+\S+)
    |(?:["']?\b[\w.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|accountkey|sharedaccesssignature|signature)\b
       ["']?\s*[=:]\s*(?:"[^"\n]*"|'[^'\n]*'|[^\s,;&]+))
    |(?:\b(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-|AKIA|ASIA)[\w-]{10,})
    |(?:\beyJ[\w-]+\.[\w-]+\.[\w-]+)
    |(?:[?&](?:sig|code|key)=[^&\s]+)
    |(?:(?<=://)[^/\s@]+@)
    """)
# Consume web URLs first so their URL paths survive the local path filter.
PATH_OR_URL = re.compile(
    r"https?://[^\s<>\"']+|(?<![\w:/])(?:file://|[A-Za-z]:[\\/]|\\\\|(?:~|\$HOME)?/)[^\s<>\"'`]*")


def private_repository(url):
    slug = re.split(r"github\.com[:/]", url, maxsplit=1)[1].removesuffix(".git")
    try:
        result = subprocess.run(["gh", "api", "--hostname", "github.com", f"repos/{slug}", "--jq", ".private"],
                                capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def conversation_text(text):
    text = CREDENTIAL.sub("[credential redacted]", PRIVATE_KEY.sub("[private key redacted]", text))
    return PATH_OR_URL.sub(lambda m: m[0] if m[0].startswith(("https://", "http://")) else "[local path]", text)


def conversation_details(label, text, url, *, verified_private=None):
    if not isinstance(text, str) or not text.strip():
        return f"{label}: Codex supplied no text."
    private = private_repository(url) if verified_private is None else verified_private
    if not private:
        return f"{label}: text withheld because the destination could not be verified as private."
    return f"{label}:\n\n{conversation_text(text)}"
