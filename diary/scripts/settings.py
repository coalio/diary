"""Resolve a complete diary destination and save user-supplied repairs."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

SKILL = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "skills" / "diary"
KEYS = ("DIARY_WORKSPACE", "DIARY_REPO_URL")
CONFIG_HINT = "Provide both DIARY_WORKSPACE and DIARY_REPO_URL and run configure."


def checked_destination(branch, url):
    if not isinstance(branch, str) or not branch or branch.startswith("-") or branch == "HEAD":
        raise ValueError(CONFIG_HINT)
    valid = subprocess.run(["git", "check-ref-format", "refs/heads/" + branch], capture_output=True)
    if valid.returncode or not isinstance(url, str):
        raise ValueError(CONFIG_HINT)
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                         r"([\w.-]+)/([\w.-]+)/?", url, re.ASCII)
    if not match or any(part in ("", ".", "..") for part in (match[1], match[2].removesuffix(".git"))):
        raise ValueError(CONFIG_HINT)
    return branch, url.rstrip("/")


def environment():
    return tuple(os.environ.get(key) for key in KEYS)


def stamp():
    return hashlib.sha256(json.dumps(environment()).encode()).hexdigest()


def destination():
    env = environment()
    config = SKILL / "config.toml"
    saved = {}
    if config.exists():
        try:
            saved = tomllib.loads(config.read_text())
        except tomllib.TOMLDecodeError:
            if not all(env):
                raise ValueError(CONFIG_HINT) from None
    if any(value is not None for value in env) and saved.get("replaced_environment") != stamp():
        return checked_destination(*env)
    return checked_destination(*(saved.get(key) for key in KEYS))


def configure(branch, url):
    branch, url = checked_destination(branch, url)
    from repository import git
    git(SKILL, "ls-remote", "--heads", url, "refs/heads/" + branch)
    record = dict(zip(KEYS, (branch, url)))
    if any(value is not None for value in environment()) and environment() != (branch, url):
        record["replaced_environment"] = stamp()
    with tempfile.NamedTemporaryFile(mode="w", dir=SKILL, delete=False) as f:
        for key, value in record.items():
            f.write(f"{key} = {json.dumps(value, ensure_ascii=False)}\n")
    os.replace(f.name, SKILL / "config.toml")
    return {"workspace": branch, "repo_url": url, "saved": True}
