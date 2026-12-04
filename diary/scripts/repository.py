"""Read Git snapshots and publish single-file changes without a shared index."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


class GitError(RuntimeError):
    def __init__(self, proc):
        super().__init__(proc.stderr.strip() or f"git exited {proc.returncode}")


def git(cwd, *args, data=None, index=None, check=True):
    env = os.environ.copy()
    # Hooks may inherit Git's own repository-selection variables from the caller.
    for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        env.pop(key, None)
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd,
                          input=data, text=True, encoding="utf-8", errors="surrogateescape",
                          capture_output=True, env=env, timeout=25)
    if check and proc.returncode:
        raise GitError(proc)
    return proc


class DiaryRepository:
    def __init__(self, root, url, branch):
        self.root = root
        self.url = url
        self.branch = branch
        self.ref = "refs/heads/" + branch

    @contextmanager
    def locked(self):
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with (self.root.parent / ".diary.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.cache = self.root
            if (self.cache / ".git").exists():
                # Read the stored URL directly. Git may rewrite transport URLs for authentication.
                configured = git(self.cache, "config", "remote.origin.url").stdout.strip()
                if self.url != configured:
                    owner, name = self.url.replace("git@github.com:", "/").split("/")[-2:]
                    self.cache = self.root.parent / "workspaces" / owner / name.removesuffix(".git")
            if not (self.cache / ".git").exists():
                if self.cache.exists() and any(self.cache.iterdir()):
                    raise ValueError("workspace directory contains files outside a diary clone")
                self.cache.parent.mkdir(parents=True, exist_ok=True)
                git(self.cache.parent, "init", "--initial-branch", self.branch, str(self.cache))
                git(self.cache, "remote", "add", "origin", self.url)
            yield self

    def checkout(self, head):
        # Protect any local changes made while inspecting the clone.
        if git(self.cache, "status", "--porcelain").stdout:
            raise ValueError("diary clone has local changes; preserve them before syncing")
        exists = git(self.cache, "show-ref", "--verify", "--quiet", self.ref, check=False)
        if exists.returncode:
            git(self.cache, "switch", "-c", self.branch, head)
        else:
            if git(self.cache, "merge-base", "--is-ancestor", self.ref, head, check=False).returncode:
                raise ValueError("local diary branch has unpublished changes")
            git(self.cache, "switch", self.branch)
            git(self.cache, "merge", "--ff-only", head)
        git(self.cache, "update-ref", "refs/remotes/origin/" + self.branch, head)
        git(self.cache, "branch", "--set-upstream-to=origin/" + self.branch, self.branch)

    def sync_remote_branch(self) -> str | None:
        remote = git(self.cache, "ls-remote", "--heads", self.url, self.ref).stdout.strip()
        if not remote:
            return None
        git(self.cache, "fetch", "--no-tags", self.url, self.ref)
        head = git(self.cache, "rev-parse", "FETCH_HEAD").stdout.strip()
        self.checkout(head)
        return head

    def files(self, head, prefix=""):
        if not head:
            return {}
        paths = ["--", prefix] if prefix else []
        result = git(self.cache, "--literal-pathspecs", "ls-tree", "-rz", head, *paths)
        blobs = {}
        for record in result.stdout.split("\0"):
            if record:
                meta, path = record.split("\t", 1)
                mode, _, oid = meta.split()
                if mode in ("100644", "100755"):
                    blobs[path] = oid
        return blobs

    def read(self, blob):
        return git(self.cache, "cat-file", "blob", blob).stdout

    def commit(self, head, path, content, action):
        with TemporaryDirectory(dir=self.cache / ".git") as tmp:
            index = Path(tmp) / "index"
            if head:
                git(self.cache, "read-tree", head, index=index)
            if content is None:
                git(self.cache, "update-index", "-z", "--index-info", index=index,
                    data=f"0 {'0' * len(head)}\t{path}\0")
            else:
                oid = git(self.cache, "hash-object", "-w", "--stdin", data=content).stdout.strip()
                git(self.cache, "update-index", "--add", "--cacheinfo", "100644", oid, path, index=index)
            tree = git(self.cache, "write-tree", index=index).stdout.strip()
        parent = ["-p", head] if head else []
        return git(self.cache, "-c", "user.name=Diary", "-c", "user.email=diary@users.noreply.github.com",
                   "commit-tree", tree, *parent, "-m", f"{action} {path}").stdout.strip()

    def publish(self, head, commit, path):
        # Compare the remote tip with the exact snapshot used to allocate or edit the note.
        lease = f"--force-with-lease={self.ref}:{head or ''}"
        try:
            proc = git(self.cache, "push", "--porcelain", lease, self.url,
                       f"{commit}:{self.ref}", check=False)
        except subprocess.TimeoutExpired:
            proc = None
        if proc and not proc.returncode:
            return True
        try:
            current = self.sync_remote_branch()
        except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"push unconfirmed, verify {path} at commit {commit} before retrying: {exc}") from exc
        if current and not git(self.cache, "merge-base", "--is-ancestor", commit, current, check=False).returncode:
            return True
        if current != head and proc and ("[rejected]" in proc.stdout or "cannot lock ref" in proc.stderr):
            return False
        if proc is None:
            raise RuntimeError(f"push timed out, verify commit {commit} before retrying")
        raise GitError(proc)
