#!/usr/bin/env python3
"""Install the diary skill and merge its hooks into the user's Codex configuration."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

SOURCE = Path(__file__).resolve().parent


def replace(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == data:
        return
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def install(home):
    skill = home / "skills/diary"
    if skill.is_symlink() or skill.resolve() == (SOURCE / "diary").resolve():
        raise ValueError("the installed diary must be a separate directory")
    path = home / "hooks.json"
    doc = json.loads(path.read_text()) if path.exists() else {}
    hooks = doc.setdefault("hooks", {})
    for event, groups in json.loads((SOURCE / "hooks/diary.json").read_text())["hooks"].items():
        existing = hooks.setdefault(event, [])
        for group in groups:
            if group not in existing:
                existing.append(group)
    for name in ("SKILL.md", ".gitignore"):
        replace(skill / name, (SOURCE / "diary" / name).read_bytes())
    for script in sorted((SOURCE / "diary/scripts").glob("*.py")):
        replace(skill / "scripts" / script.name, script.read_bytes())
    replace(path, (json.dumps(doc, indent=2) + "\n").encode())
    print("Installed diary and its hooks. Check hook trust in /hooks.")


if __name__ == "__main__":
    install(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
