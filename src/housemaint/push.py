"""Copy on GitHub: the add-on pushes the data folder's git history, once a day,
to a private repository (the `backup_repo` option), where other programs (the
home wiki) can read it. Data only flows out: nothing is ever pulled, merged or
forced.

  * Authentication is an SSH deploy key the add-on makes on first start, kept
    in its private storage (/data/ssh), never in the data folder, since that
    folder is what gets pushed. The owner adds the public half to the
    repository with write access. GitHub's published host keys are pinned;
    another host is trusted on first use.
  * The data folder's `origin` remote points at the repository. The key is
    passed to git through GIT_SSH_COMMAND, not stored in the folder's git config.
  * `HEAD` is pushed to the remote's `main`, whatever the local branch is called.
  * A push runs at about PUSH_HOUR (Home Assistant's time zone), and at start-up
    if the last successful one was more than a day ago. A scheduled push is
    skipped when nothing has been committed since the last one. Before it,
    export/status.json is refreshed (export.py).
  * The data folder's lock is held only for that refresh, not while pushing:
    the first push carries every attachment and edits mustn't wait for it.
  * A failure is logged with a plain reason and tried again at the next
    scheduled time. Status (last attempt, last success, last error, commit
    pushed) is kept in /data/backup_status.json, outside the data folder.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from . import export
from .store import Store, _write_atomic

PUSH_HOUR = 3             # the daily push, local time
PUSH_TIMEOUT = 3600       # seconds; the first push sends every enclosure
BRANCH = "refs/heads/main"
KEY_COMMENT = "housemaint@homeassistant"

# GitHub's SSH host keys, as published under "GitHub's SSH key fingerprints"
# (docs.github.com); checked against ssh-keyscan and the published SHA256
# fingerprints when added.
GITHUB_KNOWN_HOSTS = """\
github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
github.com ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBEmKSENjQEezOmxkZMy7opKgwFB9nkt5YRrYMjNuG5N87uRgg6CLrbo5wAdT/y6v0mKV0U2w0WZ2YB/++Tpockg=
github.com ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQCj7ndNxQowgcQnjshcLrqPEiiphnt+VTTvDP6mHBL9j1aNUkY4Ue1gvwnGLVlOhGeYrnZaMgRK6+PKCUXaDbC7qtbW8gIkhL7aGCsOr/C56SJMy/BCZfxd1nWzAOxSDPgVsmerOBYfNqltV9/hWCqBywINIR+5dIg6JTJ72pcEpEjcYgXkE2YEFXV1JHnsKgbLWNlhScqb2UmyRkQyytRLtL+38TGxkxCflmO+5Z8CSSNY7GidjMIZ7Q4zMjA2n1nGrlTDkzwDCsw+wqFPGQA179cnfGWOWRVruj16z6XyvxvjJwbz0wQZ75XK5tKSb7FNyeIEs4TT4jk+S4dhPeAUC5y+bDYirYgM4GC7uEnztnZyaVWQ7B381AK4Qdrwt51ZqExKbQpTUNn+EjqoTwvqNj4kqx5QUCI0ThS/YkOxJCXmPUWZbhjpCg56i+2aB6CmK2JGhn57K5mj0MNdBXA4/WnwH6XoPWJzK5Nyu2zB3nAZp+S5hpQs+p1vN1/wsjk=
"""


def ssh_host(url: str) -> str | None:
    """The host of an SSH repository address (git@github.com:me/x.git or
    ssh://git@host/x.git); None for a local path or an https address."""
    m = re.match(r"ssh://(?:[^@/]+@)?([^:/]+)", url) or re.match(r"(?:[^@/:]+@)?([^:/\\]{2,}):(?!//)", url)
    return m[1] if m else None


def next_run(now: datetime) -> datetime:
    """The next scheduled push after `now`: PUSH_HOUR today, or tomorrow if that has passed."""
    at = now.replace(hour=PUSH_HOUR, minute=0, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


def explain(output: str, repo: str) -> str:
    """A plain-language reason for a failed push, from git's messages."""
    host = ssh_host(repo) or "the repository"
    if m := re.search(r"File (.+?) is ([\d.]+ MB); this exceeds", output):
        return (f"GitHub doesn't accept files over 100 MB, and {m[1]} is {m[2]}. Pushes will fail "
                "while it's in the history, even after it's removed from its item.")
    if "Host key verification failed" in output:
        return (f"{host} didn't prove it is the server expected (host key check failed), so nothing "
                "was sent.")
    if re.search(r"Permission denied \(publickey|Permission to .* denied|read only|read-only", output):
        return (f"Permission denied: add the add-on's public key to {repo} as a deploy key, with "
                "\"Allow write access\" ticked.")
    if re.search(r"Repository not found|does not appear to be a git repository", output):
        return (f"Repository not found: check the backup_repo option ({repo}), and that the "
                "deploy key was added to that repository.")
    if re.search(r"\[rejected\]|non-fast-forward|fetch first", output):
        return ("Rejected: the repository has commits this copy doesn't have (a README GitHub "
                "created, say). Nothing is merged or overwritten here: delete the repository and "
                "create it again empty (no README, .gitignore or licence), then add the deploy key again.")
    if re.search(r"Could not resolve hostname|Network is unreachable|Connection timed out|"
                 r"Connection refused", output):
        return f"Couldn't reach {host}. Is the network up?"
    if "could not read Username" in output:
        return ("backup_repo needs the SSH address (git@github.com:<you>/house-data.git); "
                "an https address asks for a password.")
    lines = [line for line in output.splitlines() if line.strip()]
    return "git push failed: " + (lines[-1].strip() if lines else "no reason given")


class Pusher:
    """Pushes the data folder to `repo` with the deploy key kept in `private`."""

    def __init__(self, store: Store, repo: str, private: Path, log: Callable[[str], None],
                 now: Callable[[], datetime] = datetime.now) -> None:
        """`private` is the add-on's own storage (/data); `now` is the clock (tests replace it)."""
        self.store, self.repo, self.log, self.now = store, repo.strip(), log, now
        self.ssh_dir = private / "ssh"
        self.key = self.ssh_dir / "id_ed25519"
        self.status_path = private / "backup_status.json"
        self._busy = threading.Lock()

    # -- setting up --------------------------------------------------------
    def setup(self) -> None:
        """Make the key if there is none, pin GitHub's host keys, point `origin`
        at the repository, and log the public key with the next step."""
        self.ssh_dir.mkdir(parents=True, exist_ok=True)
        self.ssh_dir.chmod(0o700)
        if not self.key.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", KEY_COMMENT,
                            "-f", str(self.key)], check=True, capture_output=True, timeout=60)
            self.log("Copy on GitHub: made a new deploy key")
        self.key.chmod(0o600)
        if ssh_host(self.repo) == "github.com":
            known = self.ssh_dir / "known_hosts"
            others = [line for line in (known.read_text().splitlines() if known.exists() else [])
                      if not line.startswith("github.com ")]
            _write_atomic(known, "".join(f"{line}\n" for line in others) + GITHUB_KNOWN_HOSTS)
        has_origin = self.store._git("remote", "get-url", "origin", check=False)
        if has_origin.returncode != 0:
            self.store._git("remote", "add", "origin", self.repo)
        elif has_origin.stdout.strip() != self.repo:
            self.store._git("remote", "set-url", "origin", self.repo)
        self.log(f"Copy on GitHub: pushing to {self.repo} daily at {PUSH_HOUR:02d}:00. Its deploy key "
                 f"(public half): {self.public_key()}")
        self.log(f"Copy on GitHub: if that isn't done yet, add it to {self.repo} on GitHub as a deploy "
                 "key with write access (repository Settings, Deploy keys)")

    def public_key(self) -> str:
        """The public half of the deploy key ("" before setup)."""
        pub = self.key.with_suffix(".pub")
        return pub.read_text().strip() if pub.exists() else ""

    def env(self) -> dict[str, str]:
        """What git needs to push with the deploy key, and never to ask anything."""
        checking = "yes" if ssh_host(self.repo) == "github.com" else "accept-new"
        ssh = ["ssh", "-i", str(self.key), "-o", "IdentitiesOnly=yes", "-o",
               f"UserKnownHostsFile={self.ssh_dir / 'known_hosts'}", "-o", f"StrictHostKeyChecking={checking}",
               "-o", "BatchMode=yes", "-o", "ConnectTimeout=30"]
        return {"GIT_SSH_COMMAND": shlex.join(ssh), "GIT_TERMINAL_PROMPT": "0"}

    # -- status --------------------------------------------------------------
    def status(self) -> dict:
        """What happened last: last_attempt, last_success, last_error, pushed_commit."""
        try:
            return json.loads(self.status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @property
    def busy(self) -> bool:
        """Is a push running?"""
        return self._busy.locked()

    # -- pushing -------------------------------------------------------------
    def push(self, scheduled: bool = False) -> bool | None:
        """Refresh the status export and push. True if it worked (or, when
        `scheduled`, there was nothing new), False if it failed, None if a push
        was already running."""
        if not self._busy.acquire(blocking=False):
            return None
        try:
            return self._push(scheduled)
        finally:
            self._busy.release()

    def _push(self, scheduled: bool) -> bool:
        """push(), holding the busy lock."""
        now, st = self.now(), self.status()
        st["last_attempt"] = now.isoformat(timespec="seconds")
        output, reason = "", None
        try:
            export.refresh(self.store, now.date())
            head = self.store._git("rev-parse", "HEAD").stdout.strip()
            if scheduled and head == st.get("pushed_commit") and not st.get("last_error"):
                self.log("Copy on GitHub: nothing new since the last push")
                return True
            proc = self.store._git("push", "--porcelain", "origin", f"{head}:{BRANCH}", check=False,
                                   env=self.env(), timeout=PUSH_TIMEOUT)
            output, ok = proc.stdout + proc.stderr, proc.returncode == 0
        except subprocess.TimeoutExpired:
            ok, reason = False, f"The push took longer than {PUSH_TIMEOUT // 60} minutes and was stopped."
        except Exception as exc:  # noqa: BLE001  the lock, git missing, a bad export: say so and retry later
            ok, reason = False, f"Couldn't prepare the push: {exc}"
        if ok:
            st.update(last_success=st["last_attempt"], pushed_commit=head, last_error=None)
            self.log(f"Copy on GitHub: pushed {head[:8]} to {self.repo}")
        else:
            reason = reason or explain(output, self.repo)
            st["last_error"] = reason
            self.log(f"Copy on GitHub: push failed. {reason} Trying again at the next daily push.")
            if output.strip():
                self.log("Copy on GitHub: git said: " + " | ".join(output.strip().splitlines()[-6:]))
        _write_atomic(self.status_path, json.dumps(st, indent=2) + "\n")
        return ok

    def push_soon(self) -> bool:
        """Start a push in the background (the "Push now" button); False if one is running."""
        if self.busy:
            return False
        threading.Thread(target=self.push, daemon=True, name="push-now").start()
        return True

    def catch_up_due(self) -> bool:
        """Should start-up push? Yes if the last success is more than a day old (or there was none)."""
        last = self.status().get("last_success")
        return last is None or self.now() - datetime.fromisoformat(last) > timedelta(days=1)

    def run_forever(self, stop: Callable[[], bool] = lambda: False,
                    sleep: Callable[[float], None] = time.sleep) -> None:
        """The push thread: catch up at start-up if needed, then push daily at PUSH_HOUR.
        It wakes every minute, so a clock set late at boot or a change of time
        zone can't make it miss a day."""
        if self.catch_up_due():
            self.push(scheduled=True)
        while not stop():
            target = next_run(self.now())
            while not stop() and (left := (target - self.now()).total_seconds()) > 0:
                sleep(min(left, 60))
            if not stop():
                self.push(scheduled=True)

    def panel(self) -> dict:
        """What the Reports page's "Copy on GitHub" panel shows."""
        return {"repo": self.repo, "public_key": self.public_key(), "busy": self.busy, **self.status()}
