#!/usr/bin/env python3
"""Manage entries on the configured diary branch. Output is JSON."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys

from asana_context import checked_asana_task_id, resolve_task
from conversations import conversation_details, private_repository
from entries import (STATUSES, Entry, checked_prefix, day_name, entry_url, next_path, note_time,
                     project_name, receipt, render)
from repository import DiaryRepository, GitError
from settings import CONFIG_HINT, SKILL, configure, destination


def target(args, project):
    if args.path:
        if any((args.project, args.date, args.time, args.id)):
            raise ValueError("use --path or the date/time/id selector")
        path = args.path
    elif all((args.date, args.time, args.id)):
        if args.id < 1:
            raise ValueError("id must be positive")
        path = f"{args.project or project}/{args.date}/{args.time}-{args.id:03}.md"
    else:
        raise ValueError("provide --path or --date, --time and --id")
    note_time(path)
    return path


def instant(value):
    return datetime.fromisoformat(value).astimezone() if value else None


def directory_prefix(path):
    return checked_prefix(path.removesuffix("/") if path != "/" else path)


def list_children(repo, head, prefix) -> list[str]:
    base = directory_prefix(prefix)
    children = set()
    for path in repo.files(head, base):
        if path == base:
            children.add(path)
        else:
            parent = base + "/" if base else ""
            first, slash, _ = path.removeprefix(parent).partition("/")
            children.add(parent + first + slash)
    return sorted(children)


def list_entries(repo, head, prefix, start, end) -> list[dict]:
    if start and end and start > end:
        raise ValueError("from must precede to")
    # A note can be written in another timezone. Rule out distant dates before loading blobs.
    first_day = start.astimezone(timezone.utc).date() if start else None
    last_day = end.astimezone(timezone.utc).date() if end else None
    rows = []
    for path, oid in repo.files(head, directory_prefix(prefix)).items():
        try:
            wall_time = note_time(path)
        except ValueError:
            continue
        if first_day and (first_day - wall_time.date()) > timedelta(days=1):
            continue
        if last_day and (wall_time.date() - last_day) > timedelta(days=1):
            continue
        item = receipt(repo.url, repo.branch, path)
        if start or end:
            created = Entry.parse(repo.read(oid)).created
            stamp = instant(created) if created else wall_time.astimezone()
            if (start and stamp < start) or (end and stamp > end):
                continue
        rows.append((wall_time, int(item["id"]), path, item))
    return [row[-1] for row in sorted(rows)]


@contextmanager
def open_diary(configured_destination=None):
    branch, url = configured_destination or destination()
    repo = DiaryRepository(SKILL / "workspace", url, branch)
    with repo.locked():
        yield repo, repo.sync_remote_branch()


def published_receipt(repo, path, action, commit, previous_head=None) -> dict:
    result = dict(receipt(repo.url, repo.branch, path), action=action, commit=commit)
    try:
        if repo.sync_remote_branch() is None:
            raise ValueError("branch missing after push")
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        result["checkout_warning"] = str(exc)
    if action == "delete":
        result["url"] = entry_url(repo.url, previous_head, path)
    return result


def create_entry(cwd, thread, status, summary, details, *, configured_destination=None, occurred_at=None,
                 asana_task_id=None) -> dict:
    now = (occurred_at or datetime.now()).astimezone()
    project = project_name(cwd)
    content = render(status, summary, details, thread, now.isoformat(), asana_task_id)
    with open_diary(configured_destination) as (repo, head):
        for _ in range(4):
            path = next_path(repo.files(head, f"{project}/{day_name(now)}"), project, now)
            commit = repo.commit(head, path, content, "create")
            if repo.publish(head, commit, path):
                return dict(published_receipt(repo, path, "create", commit), asana_task_id=asana_task_id)
            head = repo.sync_remote_branch()
    raise RuntimeError("branch kept changing, retry creating the entry")


def entry_blob(repo, head, path) -> str:
    blob = repo.files(head, path).get(path)
    if not blob:
        raise ValueError("entry does not exist")
    return blob


def read_entry(repo, head, path) -> dict:
    content = repo.read(entry_blob(repo, head, path))
    try:
        task = Entry.parse(content).asana_task_id
    except (KeyError, ValueError):
        task = None
    return dict(receipt(repo.url, repo.branch, path), markdown=content, commit=head, asana_task_id=task)


def publish_revision(repo, head, path, original_blob, body, action) -> dict:
    for _ in range(4):
        commit = repo.commit(head, path, body, action)
        if repo.publish(head, commit, path):
            return published_receipt(repo, path, action, commit, head)
        head = repo.sync_remote_branch()
        if repo.files(head, path).get(path) != original_blob:
            raise ValueError("entry changed concurrently, read it before retrying")
    raise RuntimeError("branch kept changing, retry after reading the entry")


def edit_entry(repo, head, path, status, summary, details) -> dict:
    if status is None and summary is None and details is None:
        raise ValueError("provide at least one field to edit")
    blob = entry_blob(repo, head, path)
    old = repo.read(blob)
    entry = Entry.parse(old)
    updated = render(status or entry.status, entry.summary if summary is None else summary,
                     entry.details if details is None else details, entry.thread,
                     entry.created or note_time(path).astimezone().isoformat(), entry.asana_task_id)
    if updated == old:
        return dict(receipt(repo.url, repo.branch, path), changed=False, commit=head)
    return publish_revision(repo, head, path, blob, updated, "edit")


def delete_entry(repo, head, path) -> dict:
    return publish_revision(repo, head, path, entry_blob(repo, head, path), None, "delete")


def optional_task(configured, thread, turn=None, **kwargs):
    try:
        return resolve_task(SKILL / ".asana-bindings.sqlite3", configured, thread, turn, **kwargs)
    except (OSError, sqlite3.Error):
        # A local bookkeeping failure should not suppress the diary event itself.
        return None


def handle_hook(payload, *, occurred_at=None):
    event = payload["hook_event_name"]
    messages = {"SessionStart": ("INFO", "Codex session started"),
                "UserPromptSubmit": ("INFO", "Codex turn started"),
                "Stop": ("INFO", "Codex finished a reply"),
                "SubagentStart": ("INFO", "Codex subagent started"),
                "SubagentStop": ("INFO", "Codex subagent finished a reply"),
                "SessionEnd": ("INFO", "Codex session ended"),
                "Interrupt": ("WARNING", "Codex was interrupted")}
    if event == "PostModelRequest":
        error = str(payload.get("error") or "").lower().replace("_", " ")
        if payload.get("status") != "failed":
            return
        quota = any(
            phrase in error for phrase in ("hit your usage limit", "usage limit reached",
                                            "usage limit has been reached", "insufficient quota")
        )
        status = "ERROR"
        summary = ("Codex stopped because the account reached its usage limit" if quota
                   else "Codex model request failed")
    else:
        status, summary = messages[event]
    # Select only the user-visible message fields. Hook payloads can also include internal paths.
    details = [f"Codex reported {event}."]
    if event == "PostModelRequest" and quota:
        details.append("The model request failed with a usage-limit error before Codex could complete the turn.")
        retry = re.search(r"try again at ([a-z]{3,9} [0-9]{1,2}(?:st|nd|rd|th)?, [0-9]{4} "
                          r"[0-9]{1,2}:[0-9]{2} [ap]m)", str(payload.get("error")), re.IGNORECASE)
        if retry:
            details.append("Provider retry time: " + retry[1])
    for key in ("source", "reason", "turn_id", "model", "status", "agent_id", "agent_type"):
        value = payload.get(key)
        if isinstance(value, str) and value and all(c.isalnum() or c in " _-." for c in value):
            details.append(f"{key}: {value}")
    configured = destination()
    private = private_repository(configured[1])
    thread = payload["session_id"]
    if event == "UserPromptSubmit":
        details.append(conversation_details("User prompt", payload.get("prompt"), configured[1], verified_private=private))
    elif event == "Stop":
        details.append(conversation_details("Assistant reply", payload.get("last_assistant_message"), configured[1],
                                            verified_private=private))
    task = (optional_task(configured, thread, payload.get("turn_id"),
                          prompt=payload.get("prompt"), submit=(event == "UserPromptSubmit"))
            if private else None)
    return create_entry(Path(payload["cwd"]), thread, status, summary, "\n".join(details),
                        configured_destination=configured, occurred_at=occurred_at, asana_task_id=task)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    cfg = sub.add_parser("configure")
    cfg.add_argument("--workspace", required=True)
    cfg.add_argument("--repo-url", required=True)
    sub.add_parser("hook")
    for action in ("create", "read", "edit", "delete", "list", "ls"):
        cmd = sub.add_parser(action)
        if action in ("list", "ls"):
            cmd.add_argument("prefix", nargs="?", default="")
            if action == "list":
                cmd.add_argument("--from", dest="since")
                cmd.add_argument("--to", dest="until")
        if action in ("read", "edit", "delete"):
            for key in ("path", "date", "time", "project"):
                cmd.add_argument("--" + key)
            cmd.add_argument("--id", type=int)
        if action == "create":
            cmd.add_argument("--asana-task-id", type=checked_asana_task_id, help="numeric task ID or Asana task URL")
        if action in ("create", "edit"):
            cmd.add_argument("--status", choices=STATUSES, required=action == "create")
            cmd.add_argument("--summary", required=action == "create")
            cmd.add_argument("--details", required=action == "create", help="use - to read stdin")
    return p


def main():
    args = parser().parse_args()
    try:
        if args.action == "configure":
            result = configure(args.workspace, args.repo_url)
        elif args.action == "hook":
            handle_hook(json.load(sys.stdin))
            result = {}
        else:
            if getattr(args, "details", None) == "-":
                args.details = sys.stdin.read()
            if args.action == "create":
                configured = destination()
                thread = os.getenv("CODEX_THREAD_ID") or "unknown"
                task = None
                if (args.asana_task_id or thread != "unknown") and private_repository(configured[1]):
                    task = args.asana_task_id or optional_task(configured, thread)
                result = create_entry(Path.cwd(), thread, args.status, args.summary, args.details,
                                      configured_destination=configured, asana_task_id=task)
            else:
                with open_diary() as (repo, head):
                    if args.action == "ls":
                        result = {"workspace": repo.branch, "paths": list_children(repo, head, args.prefix)}
                    elif args.action == "list":
                        entries = list_entries(repo, head, args.prefix, instant(args.since), instant(args.until))
                        result = {"workspace": repo.branch, "entries": entries}
                    else:
                        path = target(args, project_name(Path.cwd()))
                        if args.action == "read":
                            result = read_entry(repo, head, path)
                        elif args.action == "edit":
                            result = edit_entry(repo, head, path, args.status, args.summary, args.details)
                        else:
                            result = delete_entry(repo, head, path)
        print(json.dumps(result))
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        msg = str(exc)
        if isinstance(exc, GitError) and "repository not found" in msg.lower():
            msg += " " + CONFIG_HINT
        if args.action == "hook":
            print(json.dumps({"systemMessage": "Diary hook failed: " + msg}))
        else:
            print(json.dumps({"error": msg}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
