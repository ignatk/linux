import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


spec = importlib.util.spec_from_file_location("sync", Path(__file__).with_name("sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class SyncTests(unittest.TestCase):
    def test_up_to_date_does_not_update_ref(self):
        sha = "a" * 40
        with mock.patch.object(sync, "upstream_sha", return_value=sha), \
             mock.patch.object(sync, "api", return_value={"object": {"sha": sha}}) as api:
            self.assertIn("already up to date", sync.sync("token"))
            self.assertEqual(api.call_count, 1)

    def test_known_commit_updates_without_force(self):
        old, new = "a" * 40, "b" * 40
        with mock.patch.object(sync, "upstream_sha", return_value=new), \
             mock.patch.object(sync, "api", side_effect=[{"object": {"sha": old}}, {}, {}]) as api:
            self.assertIn("Fast-forwarded", sync.sync("token"))
            api.assert_called_with("PATCH", "git/refs/heads/cryptodev", "token",
                                   {"sha": new, "force": False})

    def test_missing_commit_uses_git_fetch_and_push(self):
        old, new = "a" * 40, "b" * 40
        with mock.patch.object(sync, "upstream_sha", return_value=new), \
             mock.patch.object(sync, "api", side_effect=[{"object": {"sha": old}}, None]), \
             mock.patch.object(sync, "fetch_and_push") as fetch:
            sync.sync("token")
            fetch.assert_called_once_with(new, old, "token")

    def test_non_fast_forward_surfaces_error(self):
        old, new = "a" * 40, "b" * 40
        with mock.patch.object(sync, "upstream_sha", return_value=new), \
             mock.patch.object(sync, "api", side_effect=[
                 {"object": {"sha": old}}, {}, sync.SyncError("not a fast forward")]):
            with self.assertRaisesRegex(sync.SyncError, "fast forward"):
                sync.sync("token")

    def test_changed_upstream_never_pushes(self):
        old, new, changed = "a" * 40, "b" * 40, "c" * 40
        with mock.patch.object(sync, "git", side_effect=["", "", old, "", changed]) as git:
            with self.assertRaisesRegex(sync.SyncError, "Upstream changed"):
                sync.fetch_and_push(new, old, "token")
            self.assertFalse(any(call.args[0] == "push" for call in git.call_args_list))

    def test_changed_target_never_fetches_upstream(self):
        with mock.patch.object(sync, "git", side_effect=["", "", "c" * 40]) as git:
            with self.assertRaisesRegex(sync.SyncError, "changed during sync"):
                sync.fetch_and_push("b" * 40, "a" * 40, "token")
            self.assertEqual(git.call_count, 3)


class GitTests(unittest.TestCase):
    def test_fetch_and_push_and_divergence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, origin, upstream = root / "work", root / "origin.git", root / "upstream.git"

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root,
                                               stderr=subprocess.STDOUT, text=True).strip()

            git("init", "-q", "--initial-branch=master", str(work))
            git("-C", str(work), "config", "user.name", "Test")
            git("-C", str(work), "config", "user.email", "test@example.com")
            (work / "file").write_text("one\n")
            git("-C", str(work), "add", "file")
            git("-C", str(work), "commit", "-qm", "base")
            base = git("-C", str(work), "rev-parse", "HEAD")
            git("clone", "-q", "--bare", str(work), str(origin))
            git("--git-dir", str(origin), "branch", "cryptodev", base)
            (work / "file").write_text("two\n")
            git("-C", str(work), "commit", "-qam", "upstream")
            new = git("-C", str(work), "rev-parse", "HEAD")
            git("clone", "-q", "--bare", str(work), str(upstream))
            with mock.patch.object(sync, "UPSTREAM", upstream.as_uri()), \
                 mock.patch.object(sync, "DESTINATION", origin.as_uri()):
                sync.fetch_and_push(new, base, "token")
                self.assertEqual(git("--git-dir", str(origin), "rev-parse", "cryptodev"), new)
                git("-C", str(work), "checkout", "-qb", "diverged", base)
                (work / "file").write_text("other\n")
                git("-C", str(work), "commit", "-qam", "diverged")
                other = git("-C", str(work), "rev-parse", "HEAD")
                git("-C", str(work), "push", "-q", str(upstream), "diverged:master", "--force")
                with self.assertRaises(sync.SyncError):
                    sync.fetch_and_push(other, new, "token")
                self.assertEqual(git("--git-dir", str(origin), "rev-parse", "cryptodev"), new)


if __name__ == "__main__":
    unittest.main()
