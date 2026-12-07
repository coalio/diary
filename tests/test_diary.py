"""Exercise the installed CLI protocol against an isolated Git transport."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
URL = "https://github.com/example/test-diary"


class DiaryTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remote = self.root / "remote.git"
        self.project = self.root / "project"
        self.project.mkdir()
        self.skill = self.root / "codex/skills/diary"
        shutil.copytree(ROOT / "diary/scripts", self.skill / "scripts")
        subprocess.run(["git", "init", "--bare", "-q", self.remote], check=True)
        self.env = {**os.environ, "CODEX_HOME": str(self.root / "codex"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
                    "GIT_CONFIG_VALUE_0": URL, "CODEX_THREAD_ID": "test-thread",
                    "DIARY_WORKSPACE": "team", "DIARY_REPO_URL": URL}
        self.script = self.skill / "scripts/diary.py"

    def run_cli(self, *args, stdin=None, ok=True, script=None):
        proc = subprocess.run([sys.executable, script or self.script, *args], cwd=self.project,
                              env=({**self.env, "CODEX_HOME": str(self.root / "other-codex")} if script and script != self.script
                                   else self.env), input=stdin, text=True, capture_output=True)
        self.assertEqual(ok, proc.returncode == 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout if ok else proc.stderr)

    def test_lifecycle_and_lookup(self):
        payload = {"cwd": str(self.project), "session_id": "hook-thread", "source": "startup"}
        for event in ("SessionStart", "Interrupt", "SessionEnd"):
            self.run_cli("hook", stdin=json.dumps(dict(payload, hook_event_name=event)))
        folder, = self.run_cli("ls")["paths"]
        date_folder, = self.run_cli("ls", folder)["paths"]
        notes = self.run_cli("list", date_folder)["entries"]
        self.assertEqual(len(notes), 3)
        entries = [self.run_cli("read", "--path", n["path"])["markdown"] for n in notes]
        for status, entry in zip(["INFO", "WARNING", "INFO"], entries):
            self.assertIn(f"- Status: {status}", entry)
            self.assertIn("hook-thread", entry)
            self.assertNotIn(str(self.project), entry)
        stamp = entries[1].split("- Created: ")[1].splitlines()[0]
        selected = self.run_cli("list", "--from", stamp, "--to", stamp)["entries"]
        self.assertEqual(selected, notes[1:2])

    def test_conversation_boundaries(self):
        tools = self.root / "bin"
        tools.mkdir()
        gh = tools / "gh"
        gh.write_text("#!/bin/sh\nprintf '%s\\n' \"$FIXTURE_PRIVATE\"\n")
        gh.chmod(0o755)
        self.env.update(PATH=str(tools) + os.pathsep + self.env["PATH"], FIXTURE_PRIVATE="true")
        payload = {"cwd": str(self.project), "session_id": "terra", "turn_id": "greeting"}
        for event, key, message in (("UserPromptSubmit", "prompt", "hello terra, token=example-credential in /home/example/notes"),
                                    ("Stop", "last_assistant_message", "hello back")):
            self.run_cli("hook", stdin=json.dumps(dict(payload, hook_event_name=event, **{key:message})))
        rows = self.run_cli("list")["entries"]
        self.assertEqual(len(rows), 2)
        for row, phrase in zip(rows, ("hello terra", "hello back")):
            markdown = self.run_cli("read", "--path", row["path"])["markdown"]
            self.assertIn(phrase, markdown)
            self.assertIn("greeting", markdown)
            self.assertNotIn("example-credential", markdown)
            self.assertNotIn("/home/example", markdown)
        self.env["FIXTURE_PRIVATE"] = "false"
        self.run_cli("hook", stdin=json.dumps(dict(payload, hook_event_name="Stop",
                                                   last_assistant_message="unpublished text")))
        latest = self.run_cli("list")["entries"][-1]
        public = self.run_cli("read", "--path", latest["path"])["markdown"]
        self.assertNotIn("unpublished text", public)
        self.assertIn("private", public)
        registered = json.loads((ROOT / "hooks/diary.json").read_text())["hooks"]
        self.assertTrue({"UserPromptSubmit", "Stop", "SessionStart", "SessionEnd", "Interrupt"} <= registered.keys())

    def test_asana_task_context_and_privacy(self):
        tools = self.root / "bin"
        tools.mkdir()
        gh = tools / "gh"
        gh.write_text("#!/bin/sh\nprintf '%s\\n' \"$FIXTURE_PRIVATE\"\n")
        gh.chmod(0o755)
        self.env.update(PATH=str(tools) + os.pathsep + self.env["PATH"], FIXTURE_PRIVATE="true")
        first, second = "1200000000000001", "1200000000000002"
        link = f"https://app.asana.com/1/42/project/71/task/{first}?focus=true"

        def hook(event, thread, turn=None, **extra):
            self.run_cli("hook", stdin=json.dumps({"cwd": str(self.project), "session_id": thread,
                         "turn_id": turn, "hook_event_name": event, **extra}))
            row = self.run_cli("list")["entries"][-1]
            return self.run_cli("read", "--path", row["path"])

        def tagged(entry, expected):
            self.assertEqual(entry["asana_task_id"], expected)
            metadata = entry["markdown"].split("# Metadata", 1)[1].split("# Details", 1)[0]
            if expected:
                self.assertIn(f"- Asana Task ID: {expected}", metadata)
            else:
                self.assertNotIn("Asana Task ID:", metadata)

        tagged(hook("SessionStart", "test-thread"), None)
        tagged(hook("UserPromptSubmit", "test-thread", "a", prompt=f"Review [{first}]({link})"), first)
        tagged(hook("Stop", "test-thread", "a", last_assistant_message=f"also mentioned {second}"), first)
        tagged(hook("UserPromptSubmit", "test-thread", "a2", prompt="continue the review"), first)
        tagged(hook("Stop", "test-thread", "missing", last_assistant_message="unmatched"), None)
        tagged(hook("Stop", "other-thread", "a", last_assistant_message="unrelated"), None)
        tagged(hook("UserPromptSubmit", "test-thread", "b",
                    prompt=f"Asana Task ID: {second}\nPrior context: {link}"), second)
        tagged(hook("Stop", "test-thread", "a", last_assistant_message="late reply"), first)
        tagged(hook("Stop", "test-thread", "b", last_assistant_message="second reply"), second)
        note = self.run_cli("create", "--status", "INFO", "--summary", "Checkpoint", "--details", "ready")
        self.assertEqual(note["asana_task_id"], second)
        self.run_cli("edit", "--path", note["path"], "--summary", "Updated checkpoint")
        tagged(self.run_cli("read", "--path", note["path"]), second)
        note = self.run_cli("create", "--status", "INFO", "--summary", "Explicit", "--details", "ready",
                            "--asana-task-id", link)
        self.assertEqual(note["asana_task_id"], first)
        tagged(hook("UserPromptSubmit", "test-thread", "c",
                    prompt=f"{link} and https://app.asana.com/0/0/{second}/f"), None)
        tagged(hook("Stop", "test-thread", "c", last_assistant_message="ambiguous"), None)
        tagged(hook("UserPromptSubmit", "test-thread", "d", prompt=f"Asana Task ID: {first}"), first)
        tagged(hook("UserPromptSubmit", "test-thread", "e", prompt="Asana Task ID: none"), None)
        tagged(hook("Stop", "test-thread", "e", last_assistant_message="cleared"), None)

        self.env["DIARY_WORKSPACE"] = "other-branch"
        tagged(hook("SessionStart", "test-thread"), None)
        self.env["DIARY_WORKSPACE"] = "team"
        self.env["FIXTURE_PRIVATE"] = "false"
        public = hook("Stop", "test-thread", "d", last_assistant_message=f"hidden {first}")
        tagged(public, None)
        self.assertNotIn(first, public["markdown"])

    def test_child_agent_lifecycle(self):
        for event in ("SubagentStart", "SubagentStop"):
            self.run_cli("hook", stdin=json.dumps({"cwd": str(self.project), "session_id": "parent",
                         "hook_event_name": event, "agent_id": "child", "agent_type": "worker",
                         "agent_transcript_path": "/home/example/private-rollout"}))
        entries = self.run_cli("list")["entries"]
        self.assertEqual(len(entries), 2)
        for entry in entries:
            content = self.run_cli("read", "--path", entry["path"])["markdown"]
            self.assertIn("agent_id: child", content)
            self.assertNotIn("private-rollout", content)

    def test_quota_hook(self):
        payload = {"cwd": str(self.project), "hook_event_name": "PostModelRequest",
                   "session_id": "quota-thread", "turn_id": "quota-turn"}
        for status, error in (("completed", None), ("failed", "temporary provider error"),
                              ("failed", "You have hit your usage limit.")):
            self.run_cli("hook", stdin=json.dumps(dict(payload, status=status, error=error)))
        failed, entry = self.run_cli("list")["entries"]
        self.assertIn("Codex model request failed", self.run_cli("read", "--path", failed["path"])["markdown"])
        text = self.run_cli("read", "--path", entry["path"])["markdown"]
        self.assertIn("- Status: ERROR", text)
        self.assertIn("quota-turn", text)

    def test_concurrent_creates_edit_delete(self):
        # Independent caches exercise remote contention as well as local serialization.
        other = self.root / "other/scripts"
        shutil.copytree(self.script.parent, other)
        def create(i):
            return self.run_cli("create", "--status", "INFO", "--summary", f"Receipt {i}",
                                "--details", "-", stdin="line one\nline two\n",
                                script=self.script if i % 2 else other / "diary.py")
        with ThreadPoolExecutor(4) as pool:
            notes = list(pool.map(create, range(4)))
        self.assertEqual(len({n["path"] for n in notes}), 4)
        self.assertTrue(all("checkout_warning" not in n for n in notes), notes)
        self.assertTrue((self.skill / "workspace/.git").is_dir())
        note = notes[0]
        selector = ["--date", note["date"], "--time", note["time"], "--id", note["id"]]
        self.run_cli("edit", *selector, "--status", "ERROR")
        content = self.run_cli("read", *selector)["markdown"]
        self.assertIn("- Status: ERROR", content)
        self.assertIn("line one\nline two\n", content)
        self.run_cli("delete", "--path", note["path"])
        self.run_cli("read", *selector, ok=False)
        self.assertEqual(len(self.run_cli("list")["entries"]), 3)

    def test_configuration_repair(self):
        self.env.pop("DIARY_REPO_URL")
        self.assertIn("both", self.run_cli("ls", ok=False)["error"])
        self.run_cli("configure", "--workspace", "saved", "--repo-url", URL)
        self.assertEqual(self.run_cli("ls")["workspace"], "saved")
        self.env.pop("DIARY_WORKSPACE")
        self.assertEqual(self.run_cli("ls")["workspace"], "saved")
        self.env.update(DIARY_WORKSPACE="new", DIARY_REPO_URL=URL)
        self.assertEqual(self.run_cli("ls")["workspace"], "new")
        self.env["DIARY_WORKSPACE"] = "../invalid"
        self.assertIn("both", self.run_cli("ls", ok=False)["error"])


if __name__ == "__main__":
    unittest.main()
