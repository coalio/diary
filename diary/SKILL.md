---
name: diary
description: Record Codex progress, blockers and incidents in a GitHub-backed diary, or find, read, edit and delete existing diary entries.
---

Run `scripts/diary.py` with Python 3.11+ from the project being reported. For a new note supply only a status, a short one-line summary, and details. Use INFO for progress or completion, WARNING for attention while work continues, ERROR for a blocker, and CRITICAL for an urgent incident.

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/skills/diary/scripts/diary.py" create --status INFO --summary 'Integration testing has started' --details -
```

With `--details -`, supply the complete text on stdin. Include relevant evidence, repository-relative file paths, error codes, sanitized tracebacks, attempted fixes and outstanding work. Keep credentials, private machine paths and unrelated user data out of published entries. The tool derives the project from the current Git origin, repository root or working directory and records the current thread ID when available. Time comes from the computer's local timezone.

Keep the JSON receipt. Its branch-relative `path` addresses the same entry for `read`, `edit` or `delete` with `--path`. Alternatively use the receipt's `--date`, `--time` and `--id`, plus `--project` when outside the original project. Edit accepts any subset of the three content fields. Delete removes the entry on the configured branch. Git retains prior revisions.

- `ls [path]` returns immediate children beneath a diary-relative path.
- `list [path] [--from ISO_DATETIME] [--to ISO_DATETIME]` returns matching receipts, including both time boundaries. Datetimes without an offset use local time.
- `configure --workspace BRANCH --repo-url URL` checks GitHub access and saves both values in the skill's private `config.toml`. A valid environment pair takes precedence. When configuration is missing or invalid, ask the user for **both** DIARY_WORKSPACE and DIARY_REPO_URL and run configure with their answer. The saved repair also covers the same invalid environment on later calls.

The workspace selects the diary branch. Writes create missing branches and directories. The installed skill keeps a browsable Git checkout in `workspace/`, additional repositories use `workspaces/`. Runtime state belongs to the installed skill even when the command runs from the source checkout. Run from the project checkout, with GitHub credentials already available to Git. If a push has an uncertain outcome, check the returned commit or path on GitHub before retrying.

The default Codex hooks invoke `hook` on SessionStart, SessionEnd and Interrupt. The interrupt note records the reason when Codex supplies it. PostModelRequest records an ERROR for quota exhaustion, which Codex can report without firing Interrupt. A crash or usage failure that emits no lifecycle event cannot run a hook.

For a fresh installation, run the alerts repository's `python3 install.py`, then trust the diary commands in Codex using `/hooks`. Rerun the installer after pulling skill updates.
