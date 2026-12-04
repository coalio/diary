#!/usr/bin/env python3
"""Manage entries on the configured diary branch. Output is JSON."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
from pathlib import Path
import subprocess
import sys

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


def listing(repo, head, args, url, branch):
    base = checked_prefix(args.prefix.removesuffix("/") if args.prefix != "/" else args.prefix)
    files = repo.files(head, base)
    if args.action == "ls":
        children = set()
        for path in files:
            if path == base:
                children.add(path)
            else:
                first, slash, _ = path.removeprefix(base + "/" if base else "").partition("/")
                children.add((base + "/" if base else "") + first + slash)
        return {"workspace": branch, "paths": sorted(children)}
    start, end = instant(args.since), instant(args.until)
    if start and end and start > end:
        raise ValueError("from must precede to")
    # A note can be written in another timezone. Rule out distant dates before loading blobs.
    first_day = start.astimezone(timezone.utc).date() if start else None
    last_day = end.astimezone(timezone.utc).date() if end else None
    rows = []
    for path, oid in files.items():
        try:
            wall_time = note_time(path)
        except ValueError:
            continue
        if first_day and (first_day - wall_time.date()) > timedelta(days=1):
            continue
        if last_day and (wall_time.date() - last_day) > timedelta(days=1):
            continue
        item = receipt(url, branch, path)
        if start or end:
            created = Entry.parse(repo.read(oid)).created
            stamp = instant(created) if created else wall_time.astimezone()
            if (start and stamp < start) or (end and stamp > end):
                continue
        rows.append((wall_time, int(item["id"]), path, item))
    return {"workspace": branch, "entries": [r[-1] for r in sorted(rows)]}


def operate(args, cwd, thread):
    branch, url = destination()
    repo = DiaryRepository(SKILL / "workspace", url, branch)
    now = datetime.now().astimezone()
    project = project_name(cwd)
    action = args.action
    with repo.locked():
        head = repo.snapshot()
        if action in ("list", "ls"):
            return listing(repo, head, args, url, branch)
        original = None
        for attempt in range(4):
            if action == "create":
                path = next_path(repo.files(head, f"{project}/{day_name(now)}"), project, now)
                body = render(args.status, args.summary, args.details, thread, now.isoformat())
            else:
                path = target(args, project)
                oid = repo.files(head, path).get(path)
                if not oid:
                    raise ValueError("entry does not exist")
                if attempt and oid != original:
                    raise ValueError("entry changed concurrently, read it before retrying")
                original = oid
                body = None
                if action != "delete":
                    content = repo.read(oid)
                    if action == "read":
                        return dict(receipt(url, branch, path), markdown=content, commit=head)
                    entry = Entry.parse(content)
                    body = render(args.status or entry.status, entry.summary if args.summary is None else args.summary,
                                  entry.details if args.details is None else args.details, entry.thread,
                                  entry.created or note_time(path).astimezone().isoformat())
                    if body == content:
                        return dict(receipt(url, branch, path), changed=False, commit=head)
            commit = repo.commit(head, path, body, action)
            if repo.publish(head, commit, path):
                result = dict(receipt(url, branch, path), action=action, commit=commit)
                try:
                    synced = repo.snapshot()
                    if synced is None:
                        raise ValueError("branch missing after push")
                except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    result["checkout_warning"] = str(exc)
                if action == "delete":
                    result["url"] = entry_url(url, head, path)
                return result
            head = repo.snapshot()
        raise RuntimeError("branch kept changing, retry after reading the entry")


def handle_hook(payload):
    event = payload["hook_event_name"]
    messages = {"SessionStart": ("INFO", "Codex session started"),
                "SessionEnd": ("INFO", "Codex session ended"),
                "Interrupt": ("WARNING", "Codex was interrupted")}
    if event == "PostModelRequest":
        error = str(payload.get("error") or "").lower().replace("_", " ")
        if payload.get("status") != "failed" or not any(
            phrase in error for phrase in ("hit your usage limit", "usage limit reached",
                                            "usage limit has been reached", "insufficient quota")
        ):
            return
        status, summary = "ERROR", "Codex stopped because the account reached its usage limit"
    else:
        status, summary = messages[event]
    # Hook payloads can contain prompts, absolute paths and transcripts. Publish only event metadata.
    details = [f"Codex reported {event}."]
    if event == "PostModelRequest":
        details.append("The model request failed with a usage-limit error before Codex could complete the turn.")
        retry = re.search(r"try again at ([a-z]{3,9} [0-9]{1,2}(?:st|nd|rd|th)?, [0-9]{4} "
                          r"[0-9]{1,2}:[0-9]{2} [ap]m)", str(payload.get("error")), re.IGNORECASE)
        if retry:
            details.append("Provider retry time: " + retry[1])
    for key in ("source", "reason", "turn_id", "model", "status"):
        value = payload.get(key)
        if isinstance(value, str) and value and all(c.isalnum() or c in " _-." for c in value):
            details.append(f"{key}: {value}")
    return operate(argparse.Namespace(action="create", status=status, summary=summary, details="\n".join(details)),
                   Path(payload["cwd"]), payload["session_id"])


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
            if args.action == "edit" and all(getattr(args, k) is None for k in ("status", "summary", "details")):
                raise ValueError("provide at least one field to edit")
            result = operate(args, Path.cwd(), os.getenv("CODEX_THREAD_ID") or "unknown")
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
