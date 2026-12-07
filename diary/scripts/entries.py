"""Translate the diary's human-readable note names and Markdown format."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
from urllib.parse import quote

from asana_context import checked_asana_task_id
from repository import git

MONTHS = ("January February March April May June July August September October November December").split()
CLOCK = re.compile(r"(1[0-2]|[1-9])-([0-5][0-9])(AM|PM)-([0-9]{3,})\.md")
STATUSES = ("INFO", "WARNING", "ERROR", "CRITICAL")


def project_name(cwd):
    origin = git(cwd, "remote", "get-url", "origin", check=False)
    if not origin.returncode:
        name = re.split(r"[:/]", origin.stdout.strip().rstrip("/"))[-1].removesuffix(".git")
    else:
        root = git(cwd, "rev-parse", "--show-toplevel", check=False)
        name = Path(root.stdout.strip() if not root.returncode else cwd).name
    name = re.sub(r"[^\w. -]+", "-", name).strip(". ")
    return name or "workspace"


def day_name(day):
    n = day.day
    ending = "th" if 10 < n % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{MONTHS[day.month - 1]} {n}{ending}, {day.year:04}"


def checked_prefix(prefix):
    if prefix and any(p in ("", ".", "..", ".git") or "\\" in p or not p.isprintable() for p in prefix.split("/")):
        raise ValueError("expected a diary-relative path")
    return prefix


def note_time(path):
    parts = checked_prefix(path).split("/")
    if len(parts) != 3 or not (clock := CLOCK.fullmatch(parts[2])):
        raise ValueError("invalid diary entry path")
    h, m, period, number = clock.groups()
    date = re.fullmatch(r"([A-Z][a-z]+) ([0-9]{1,2})[a-z]{2}, ([0-9]{4})", parts[1])
    if not date or int(number) < 1 or number != f"{int(number):03}":
        raise ValueError("invalid diary date or suffix")
    month, day, year = date.groups()
    dt = datetime(int(year), MONTHS.index(month) + 1, int(day), int(h) % 12 + 12 * (period == "PM"), int(m))
    if day_name(dt) != parts[1]:
        raise ValueError("invalid diary date")
    return dt


def next_path(paths, project, now):
    clock = f"{now.hour % 12 or 12}-{now.minute:02}{'PM' if now.hour >= 12 else 'AM'}"
    base = f"{project}/{day_name(now)}/{clock}-"
    ids = [int(match[1]) for path in paths if path.startswith(base)
           and (match := re.fullmatch(r"(\d{3,})\.md", path[len(base):]))]
    return f"{base}{max(ids, default=0) + 1:03}.md"


def render(status, summary, details, thread, created, asana_task_id=None):
    if status not in STATUSES or not summary.strip() or len(summary.splitlines()) != 1 or not details.strip():
        raise ValueError("provide a valid status, one-line summary and nonempty details")
    if any(c in thread for c in "\r\n"):
        raise ValueError("invalid thread id")
    asana = f"- Asana Task ID: {checked_asana_task_id(asana_task_id)}\n" if asana_task_id is not None else ""
    return (f"# Summary\n\n{summary.strip()}\n\n# Metadata\n\n- Status: {status}\n"
            f"- Thread ID: {thread}\n- Created: {created}\n{asana}\n# Details\n\n{details}")


@dataclass(frozen=True)
class Entry:
    status: str
    summary: str
    details: str
    thread: str
    created: str | None
    asana_task_id: str | None = None

    @classmethod
    def parse(cls, content):
        summary, rest = content.removeprefix("# Summary\n\n").split("\n\n# Metadata\n", 1)
        meta, details = rest.split("\n# Details\n\n", 1)
        fields = dict(line[2:].split(": ", 1) for line in meta.splitlines() if line.startswith("- ") and ": " in line)
        raw_id = fields.get("Asana Task ID")
        try:
            task = checked_asana_task_id(raw_id)
        except ValueError:
            task = None
        return cls(fields["Status"], summary.strip(), details, fields.get("Thread ID", "unknown"), fields.get("Created"), task)


def entry_url(url, revision, path):
    slug = re.split(r"github\.com[:/]", url)[1].removesuffix(".git")
    return f"https://github.com/{slug}/blob/{quote(revision, safe='/')}/{quote(path)}"


def receipt(url, branch, path):
    project, date, filename = path.split("/")
    time, identifier = filename[:-3].rsplit("-", 1)
    return {"workspace": branch, "path": path, "project": project, "date": date, "time": time,
            "id": identifier, "url": entry_url(url, branch, path)}
