"""Associate explicitly identified Asana tasks with exact Codex threads and turns."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

GID = re.compile(r"[1-9][0-9]{0,31}")
DIRECTIVE = re.compile(r"^[ \t]*(?:Asana[ _-]+Task[ _-]+ID)[ \t]*:[ \t]*([^\r\n]*)", re.I | re.M)
URL = re.compile(r"https://app\.asana\.com/[^\s<>\x22\x27`]+", re.I)
MODERN = re.compile(r"/1/[0-9]+/(?:project/[0-9]+/)?task/([0-9]+)/?")
LEGACY = re.compile(r"/0/([0-9]+)/([0-9]+)(/f)?/?")


def checked_asana_task_id(value):
    if not isinstance(value, str):
        raise ValueError("provide an Asana task ID or task URL")
    value = value.strip()
    if value.lower().startswith("https://app.asana.com/"):
        url = urlsplit(value)
        modern = MODERN.fullmatch(url.path)
        legacy = LEGACY.fullmatch(url.path)
        value = ""
        if url.hostname == "app.asana.com":
            if modern:
                value = modern[1]
            elif legacy and (legacy[1] != legacy[2] or legacy[3]):
                value = legacy[2]
    if not GID.fullmatch(value):
        raise ValueError("provide a numeric Asana task ID or a supported Asana task URL")
    return value


def prompt_binding(prompt):
    """Return (replace, ID): ambiguous or explicit 'none' clears stale assignments."""
    if not isinstance(prompt, str):
        return False, None
    directives = DIRECTIVE.findall(prompt)
    if directives:
        values = set()
        for directive in directives:
            value = directive.strip().rstrip(".,;)>")
            try:
                values.add(checked_asana_task_id(value))
            except ValueError:
                values.add(None)
        return True, next(iter(values)) if len(values) == 1 else None
    values = set()
    for url in URL.findall(prompt):
        try:
            values.add(checked_asana_task_id(url.rstrip(".,;)>]")))
        except ValueError:
            continue
    return (True, next(iter(values)) if len(values) == 1 else None) if values else (False, None)


def resolve_task(database: Path, destination, thread, turn=None, *, prompt=None, submit=False):
    if not isinstance(thread, str) or not thread.strip() or thread == "unknown":
        return prompt_binding(prompt)[1] if submit else None
    if not isinstance(turn, str) or not turn.strip():
        turn = ""
    branch, url = destination
    slug = re.split(r"github\.com[:/]", url, maxsplit=1)[1].removesuffix(".git").lower()
    identity = (slug, branch, thread)
    with closing(sqlite3.connect(database, timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS task_bindings (
            repo TEXT NOT NULL, branch TEXT NOT NULL, thread TEXT NOT NULL, turn TEXT NOT NULL,
            task TEXT, PRIMARY KEY (repo, branch, thread, turn))""")

        def read(key):
            return db.execute(
                "SELECT task FROM task_bindings WHERE repo=? AND branch=? AND thread=? AND turn=?",
                (*identity, key)).fetchone()

        def write(key, value):
            db.execute("INSERT OR REPLACE INTO task_bindings VALUES (?, ?, ?, ?, ?)",
                       (*identity, key, value))

        if submit:
            db.execute("BEGIN IMMEDIATE")
            replace, task = prompt_binding(prompt)
            if not replace:
                prior = read("")
                task = prior[0] if prior else None
            write("", task)
            if turn:
                write(turn, task)
            return task
        matched = read(turn)
        return matched[0] if matched else None
