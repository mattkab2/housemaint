"""Copy on GitHub (push.py) and export/status.json (export.py), with no network:
a local bare repository stands in for GitHub."""

import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from housemaint import addon, export
from housemaint.engine import replay
from housemaint.migrate import DATA_VERSION
from housemaint.model import Item
from housemaint.push import GITHUB_KNOWN_HOSTS, Pusher, explain, next_run, ssh_host
from housemaint.store import Store

try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None

FIXTURE = Path(__file__).parent / "fixtures" / "data-v5"
TOOLS = shutil.which("git") and shutil.which("ssh-keygen")


def git(*args, cwd=None):
    """Run git (with an identity, for commits made outside the store)."""
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          capture_output=True, text=True, check=True).stdout.strip()


class Clock:
    """A clock the push thread can't tell from the real one: sleeping moves it on."""

    def __init__(self, start: datetime):
        self.t = start

    def __call__(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


@unittest.skipUnless(TOOLS, "needs git and ssh-keygen")
class PushTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.remote = self.tmp / "house-data.git"
        git("init", "-q", "--bare", str(self.remote))
        self.store = Store(self.tmp / "config")
        self.store.init(git=True)
        with self.store.change("R001 added"):
            self.store.save(Item("R001", "Deck", origin=date(2026, 10, 10)))
        self.private = self.tmp / "data"
        self.logged = []
        self.clock = Clock(datetime(2026, 12, 10, 10, 0))
        self.pusher = Pusher(self.store, str(self.remote), self.private, self.logged.append, now=self.clock)
        self.pusher.setup()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def remote_main(self):
        return git("--git-dir", str(self.remote), "rev-parse", "main")

    def head(self):
        return self.store._git("rev-parse", "HEAD").stdout.strip()

    def test_pushes_the_whole_history_to_main_then_only_what_is_new(self):
        self.assertTrue(self.pusher.push(scheduled=True))
        self.assertEqual(self.remote_main(), self.head())
        subjects = git("--git-dir", str(self.remote), "log", "--format=%s", "main").splitlines()
        self.assertEqual(subjects, ["Status export updated", "R001 added", "Start maintenance records"])
        files = git("--git-dir", str(self.remote), "ls-tree", "-r", "--name-only", "main").splitlines()
        self.assertIn("items/R001.json", files)
        self.assertIn("export/status.json", files)
        status = self.pusher.status()
        self.assertEqual(status["pushed_commit"], self.head())
        self.assertIsNone(status["last_error"])

        self.logged.clear()
        self.assertTrue(self.pusher.push(scheduled=True))                 # nothing new: skipped
        self.assertIn("nothing new", self.logged[-1])

        with self.store.change("R002 added"):
            self.store.save(Item("R002", "Gate", origin=date(2026, 12, 1)))
        self.assertTrue(self.pusher.push(scheduled=True))
        self.assertEqual(self.remote_main(), self.head())
        self.assertEqual(git("--git-dir", str(self.remote), "log", "-1", "--format=%s", "main"),
                         "Status export updated")                         # R002 shows in the export

    def test_local_branch_name_does_not_matter(self):
        self.store._git("branch", "-m", "something-else")
        self.assertTrue(self.pusher.push())
        self.assertEqual(self.remote_main(), self.head())

    def test_a_remote_with_commits_we_lack_is_rejected_not_forced(self):
        clone = self.tmp / "elsewhere"
        git("clone", "-q", str(self.remote), str(clone))
        (clone / "README.md").write_text("made on GitHub\n")
        git("add", "README.md", cwd=clone)
        git("commit", "-q", "-m", "Initial commit", cwd=clone)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=clone)
        theirs = self.remote_main()
        self.assertFalse(self.pusher.push())
        self.assertEqual(self.remote_main(), theirs)                      # untouched
        error = self.pusher.status()["last_error"]
        self.assertTrue(error.startswith("Rejected"), error)
        self.assertIn("create it again empty", error)
        self.assertIsNone(self.pusher.status().get("last_success"))
        self.assertTrue(any("Trying again at the next daily push" in line for line in self.logged))

    def test_origin_points_at_the_repository(self):
        self.assertEqual(self.store._git("remote", "get-url", "origin").stdout.strip(), str(self.remote))
        moved = Pusher(self.store, str(self.tmp / "other.git"), self.private, self.logged.append)
        moved.setup()                                                     # option changed: set-url
        self.assertEqual(self.store._git("remote", "get-url", "origin").stdout.strip(),
                         str(self.tmp / "other.git"))

    def test_key_kept_private_and_never_shown(self):
        key = self.private / "ssh" / "id_ed25519"
        self.assertTrue(key.exists())
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        secret = key.read_text()
        public = self.pusher.public_key()
        self.assertTrue(public.startswith("ssh-ed25519 ") and public.endswith("housemaint@homeassistant"))
        self.assertTrue(any(public in line for line in self.logged))      # the public half is logged
        self.pusher.push()
        body = secret.split("-----")[2].strip().splitlines()[0]           # a line of the key itself
        self.assertFalse(any(body in line for line in self.logged))
        for path in self.store.root.rglob("*"):                           # nothing key-like in the data folder
            if path.is_file() and ".git" not in path.parts:
                self.assertNotIn("PRIVATE KEY", path.read_text(errors="replace"), path)
        self.assertNotIn("id_ed25519", git("--git-dir", str(self.remote), "ls-tree", "-r", "--name-only", "main"))
        before = key.read_bytes()
        self.pusher.setup()                                               # a restart keeps the key
        self.assertEqual(key.read_bytes(), before)
        if create_app:
            client = create_app(self.store.root, pusher=self.pusher).test_client()
            with client.get("/reports") as r:
                self.assertIn(public.encode(), r.data)
                self.assertNotIn(body.encode(), r.data)
                self.assertNotIn(b"PRIVATE KEY", r.data)

    def test_git_ssh_command_uses_the_key_and_pins_github(self):
        env = Pusher(self.store, "git@github.com:me/house-data.git", self.private, self.logged.append).env()
        cmd = env["GIT_SSH_COMMAND"]
        self.assertIn(str(self.private / "ssh" / "id_ed25519"), cmd)
        self.assertIn("IdentitiesOnly=yes", cmd)
        self.assertIn("StrictHostKeyChecking=yes", cmd)
        self.assertIn("StrictHostKeyChecking=accept-new",
                      Pusher(self.store, "git@nas.local:house.git", self.private, print).env()["GIT_SSH_COMMAND"])
        self.assertNotIn("sshCommand", self.store._git("config", "--list").stdout)   # not stored in the folder

        gh = Pusher(self.store, "git@github.com:me/house-data.git", self.private, self.logged.append)
        known = self.private / "ssh" / "known_hosts"
        known.write_text("nas.local ssh-ed25519 AAAA\ngithub.com ssh-rsa STALE\n")
        gh.setup()
        text = known.read_text()
        self.assertIn("nas.local ssh-ed25519 AAAA", text)                 # other hosts kept
        self.assertNotIn("STALE", text)
        self.assertTrue(text.endswith(GITHUB_KNOWN_HOSTS))

    def test_schedule_daily_at_three_with_catch_up_at_start(self):
        pushes = []
        stop_at = self.clock.t + timedelta(days=3)
        with mock.patch.object(self.pusher, "push", side_effect=lambda scheduled: pushes.append(self.clock.t)):
            self.pusher.run_forever(stop=lambda: self.clock.t >= stop_at, sleep=self.clock.sleep)
        # never pushed before: once at start-up, then at 03:00 on each of the next three days
        self.assertEqual(pushes, [datetime(2026, 12, 10, 10, 0), datetime(2026, 12, 11, 3, 0),
                                  datetime(2026, 12, 12, 3, 0), datetime(2026, 12, 13, 3, 0)])

    def test_no_catch_up_when_the_last_push_is_recent(self):
        self.pusher.push()
        self.clock.sleep(5 * 3600)
        self.assertFalse(self.pusher.catch_up_due())
        self.clock.sleep(20 * 3600)                                       # 25 h since the last success
        self.assertTrue(self.pusher.catch_up_due())
        self.assertEqual(next_run(datetime(2026, 12, 10, 2, 59)), datetime(2026, 12, 10, 3, 0))
        self.assertEqual(next_run(datetime(2026, 12, 10, 3, 0)), datetime(2026, 12, 11, 3, 0))

    def test_push_now_runs_in_the_background_one_at_a_time(self):
        with self.pusher._busy:                                           # a push is running
            self.assertFalse(self.pusher.push_soon())
            self.assertIsNone(self.pusher.push())
            self.assertTrue(self.pusher.panel()["busy"])
        with mock.patch("housemaint.push.threading.Thread") as thread:
            self.assertTrue(self.pusher.push_soon())
        thread.return_value.start.assert_called_once()


class ExplainTests(unittest.TestCase):
    REPO = "git@github.com:me/house-data.git"

    def test_reasons(self):
        cases = {
            "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.":
                "Permission denied: add the add-on's public key",
            "ERROR: The key you are authenticating with has been marked as read only.": "Permission denied",
            "ERROR: Repository not found.\nfatal: Could not read from remote repository.": "Repository not found",
            " ! [rejected]        abc -> main (fetch first)\nerror: failed to push some refs": "Rejected",
            "remote: error: File enclosures/R004/walkthrough.mov is 142.37 MB; this exceeds GitHub's file "
            "size limit of 100.00 MB\nremote: error: GH001: Large files detected.":
                "enclosures/R004/walkthrough.mov is 142.37 MB",
            "ssh: Could not resolve hostname github.com: Try again": "Couldn't reach github.com",
            "Host key verification failed.": "host key check failed",
            "something else entirely": "git push failed: something else entirely",
        }
        for output, expected in cases.items():
            self.assertIn(expected, explain(output, self.REPO), output)

    def test_ssh_host(self):
        self.assertEqual(ssh_host("git@github.com:me/house-data.git"), "github.com")
        self.assertEqual(ssh_host("ssh://git@nas.local:2222/house.git"), "nas.local")
        for url in ("/tmp/house.git", "https://github.com/me/house-data.git", "file:///srv/house.git"):
            self.assertIsNone(ssh_host(url), url)


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "config")
        quiet = mock.patch.object(addon, "log")
        self.log = quiet.start()
        self.addCleanup(quiet.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_nothing_runs_without_a_repository_or_history(self):
        self.store.init(git=bool(shutil.which("git")))
        self.assertIsNone(addon.setup_push(self.store, {"git_history": True}))
        self.assertIsNone(addon.setup_push(self.store, {"git_history": True, "backup_repo": "  "}))
        self.log.assert_not_called()
        with mock.patch.object(addon, "Pusher") as pusher:
            self.assertIsNone(addon.setup_push(self.store, {"git_history": False,
                                                            "backup_repo": "git@github.com:me/h.git"}))
        pusher.assert_not_called()
        self.assertIn("git_history is off", self.log.call_args.args[0])
        self.assertFalse((self.tmp / "data" / "ssh").exists())

    @unittest.skipUnless(TOOLS, "needs git and ssh-keygen")
    def test_set_up_with_a_repository(self):
        self.store.init(git=True)
        with mock.patch.object(addon, "PRIVATE", self.tmp / "data"):
            pusher = addon.setup_push(self.store, {"git_history": True, "backup_repo": "git@github.com:me/h.git"})
        self.assertIsNotNone(pusher)
        self.assertTrue((self.tmp / "data" / "ssh" / "id_ed25519").exists())
        self.assertFalse(list(self.store.root.rglob("id_ed25519*")))
        self.assertTrue(any("as a deploy key with write access" in c.args[0] for c in self.log.call_args_list))


@unittest.skipIf(create_app is None, "Flask not installed")
class PanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        store = Store(self.tmp / "config")
        store.init()
        self.pusher = mock.Mock()
        self.pusher.panel.return_value = {
            "repo": "git@github.com:me/house-data.git", "public_key": "ssh-ed25519 AAAAPUBLIC housemaint@homeassistant",
            "busy": False, "last_success": "2026-12-09T03:00:04", "last_attempt": "2026-12-10T03:00:02",
            "last_error": "Permission denied: add the add-on's public key to git@github.com:me/house-data.git"}
        self.client = create_app(store.root, pusher=self.pusher).test_client()
        self.plain = create_app(store.root).test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_panel_shows_repository_status_and_key(self):
        with self.client.get("/reports") as r:
            page = r.get_data(as_text=True)
        for text in ("Copy on GitHub", "git@github.com:me/house-data.git", "12/09/2026 at 03:00",
                     "Permission denied", "ssh-ed25519 AAAAPUBLIC", "Allow write access", "Push now"):
            self.assertIn(text, page)
        with self.plain.get("/reports") as r:
            self.assertNotIn("Copy on GitHub", r.get_data(as_text=True))  # no backup_repo: no panel
        with self.plain.post("/copy/push") as r:
            self.assertEqual(r.status_code, 404)

    def test_push_now_returns_at_once_and_stays_under_ingress(self):
        self.pusher.push_soon.return_value = True
        prefix = {"X-Ingress-Path": "/api/hassio_ingress/abc123"}
        with self.client.post("/copy/push", data={"next": "/reports"}, headers=prefix) as r:
            self.assertEqual(r.status_code, 302)
            self.assertEqual(r.headers["Location"], "/api/hassio_ingress/abc123/reports")
        self.pusher.push_soon.assert_called_once_with()
        self.pusher.push.assert_not_called()                              # nothing ran in the request
        with self.client.get("/reports", headers=prefix) as r:
            self.assertIn("Pushing", r.get_data(as_text=True))
            self.assertIn('action="/api/hassio_ingress/abc123/copy/push"', r.get_data(as_text=True))
        self.pusher.push_soon.return_value = False
        with self.client.post("/copy/push", data={"next": "/reports"}):
            pass
        with self.client.get("/reports") as r:
            self.assertIn("already running", r.get_data(as_text=True))


class ExportTests(unittest.TestCase):
    TODAY = date(2026, 11, 1)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copytree(FIXTURE, self.tmp / "data")
        self.store = Store(self.tmp / "data")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_matches_replay_for_the_fixture_house(self):
        doc = json.loads(export.status_json(self.store, self.TODAY))
        self.assertEqual((doc["export_version"], doc["data_version"]), (1, DATA_VERSION))
        entries = {e["id"]: e for e in doc["items"]}
        self.assertEqual(list(entries), [i.id for i in self.store.items()])
        for item in self.store.items():
            s, e = replay(item, self.TODAY, self.store.lead), entries[item.id]
            expected = s.closed[0] if s.closed else s.pause.kind if s.pause else "open"
            self.assertEqual(e["status"], expected, item.id)
            if s.round and expected == "open" and not s.round.open_ended:
                self.assertEqual(e["next_due"], s.round.deadline.isoformat(), item.id)
                self.assertEqual(e["round"], s.round.label, item.id)
        self.assertEqual(entries["R003"]["status"], "deferred")
        self.assertEqual(entries["R002"]["last_done"], "2026-10-04")
        self.assertEqual(entries["R006"]["related"], ["Q003"])
        hvac = entries["P-HVAC01"]
        self.assertEqual((hvac["former_ids"], hvac["type"], hvac["schedule"], hvac["round"],
                          hvac["round_status"], hvac["next_due"]),
                         (["P002"], "HVAC", "Fall, Spring", "Fall 2026", "scheduling", "2026-12-20"))
        self.assertEqual(entries["P-APPL01"]["last_done"], "2026-10-04")
        for e in doc["items"]:                     # nothing that changes from day to day
            self.assertFalse({"days_remaining", "percent_remaining", "overdue"} & set(e))

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_written_and_committed_only_when_it_changes(self):
        self.store.init(git=True)
        self.assertTrue(export.refresh(self.store, self.TODAY))
        path = self.store.root / export.PATH
        mtime, commits = path.stat().st_mtime_ns, self.store._git("rev-list", "--count", "HEAD").stdout
        self.assertEqual(self.store._git("log", "-1", "--format=%s").stdout.strip(), "Status export updated")
        self.assertFalse(export.refresh(self.store, self.TODAY + timedelta(days=1)))
        self.assertEqual(path.stat().st_mtime_ns, mtime)
        self.assertEqual(self.store._git("rev-list", "--count", "HEAD").stdout, commits)
        from housemaint.check import run_checks
        self.assertEqual([p for p in run_checks(self.store) if "export" in p.where + p.message], [])


if __name__ == "__main__":
    unittest.main()
