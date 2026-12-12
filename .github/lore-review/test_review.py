import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


SPEC = importlib.util.spec_from_file_location("review", Path(__file__).with_name("review.py"))
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)


def command(*args, cwd):
    return subprocess.check_output(args, cwd=cwd, text=True, stderr=subprocess.STDOUT).strip()


class InputTests(unittest.TestCase):
    def test_message_ids_and_urls(self):
        mid = "1234-1-example@kernel.org"
        for value in (mid, f"<{mid}>", f"https://lore.kernel.org/all/{mid}/",
                      f"https://lore.kernel.org/r/{mid}", f"https://lore.kernel.org/all/{mid}/T/"):
            self.assertEqual(review.message_id(value), mid)
        for value in ("--help", "https://evil.example/r/x@y", "https://lore.kernel.org/r/x@y?x=1",
                      "https://lore.kernel.org.evil/r/x@y", "x@y\n$(touch bad)"):
            with self.subTest(value=value), self.assertRaises(review.ReviewError):
                review.message_id(value)

    def test_version(self):
        for value in ("", "1", "25"):
            self.assertEqual(review.valid_version(value), value)
        for value in ("0", "-1", "v2", "1\n2"):
            with self.subTest(value=value), self.assertRaises(review.ReviewError):
                review.valid_version(value)

    def test_review_control_paths(self):
        for path in (".github/workflows/test.yml", ".github/copilot-instructions.md",
                     ".github/instructions/a.instructions.md", "drivers/AGENTS.md"):
            self.assertTrue(review.unsafe_path(path))
        self.assertFalse(review.unsafe_path("drivers/example.c"))

    def test_incomplete_series_fails_even_with_zero_exit(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            fake = subprocess.CompletedProcess([], 0, stdout="WARNING: Thread incomplete!")
            with mock.patch.object(review, "OUTPUT", output), \
                 mock.patch.object(review, "git", return_value="a" * 40), \
                 mock.patch.object(review.subprocess, "run", return_value=fake), \
                 mock.patch.dict(os.environ, {"MESSAGE_ID": "a@b", "BASE_SHA": "a" * 40}):
                with self.assertRaisesRegex(review.ReviewError, "incomplete"):
                    review.prepare()


class GitIntegrationTests(unittest.TestCase):
    def test_apply_and_transfer_bundle(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kernel = root / "kernel"
            kernel.mkdir()
            command("git", "init", "-q", cwd=kernel)
            command("git", "config", "user.name", "Test", cwd=kernel)
            command("git", "config", "user.email", "test@example.com", cwd=kernel)
            (kernel / "file").write_text("before\n")
            command("git", "add", "file", cwd=kernel)
            command("git", "commit", "-qm", "base", cwd=kernel)
            base = command("git", "rev-parse", "HEAD", cwd=kernel)
            (kernel / "file").write_text("after\n")
            command("git", "commit", "-qam", "patch", cwd=kernel)
            patch = subprocess.check_output(["git", "format-patch", "--stdout", f"{base}..HEAD"],
                                            cwd=kernel)
            (root / "fixture.mbx").write_bytes(patch)
            command("git", "reset", "--hard", base, cwd=kernel)
            shallow = root / "shallow"
            command("git", "clone", "-q", "--depth=1", kernel.as_uri(), str(shallow), cwd=root)
            kernel = shallow
            bindir = root / "bin"
            bindir.mkdir()
            b4 = bindir / "b4"
            b4.write_text("#!/bin/sh\ncp \"$FIXTURE\" \"$3/series.mbx\"\necho 'Total patches: 1'\n")
            b4.chmod(0o755)
            output_file = root / "outputs"
            output_file.touch()
            env = {"MESSAGE_ID": "a@b", "BASE_SHA": base, "INPUT_VERSION": "",
                   "FIXTURE": str(root / "fixture.mbx"), "GITHUB_OUTPUT": str(output_file),
                   "PATH": f"{bindir}:{os.environ['PATH']}"}
            with mock.patch.object(review, "KERNEL", kernel), \
                 mock.patch.object(review, "OUTPUT", root / "output"), \
                 mock.patch.dict(os.environ, env):
                review.prepare()
            outputs = dict(line.split("=", 1) for line in output_file.read_text().splitlines())
            self.assertEqual(outputs["version"], "1")
            self.assertEqual(outputs["cover"], "false")
            self.assertEqual(outputs["unsafe"], "false")
            self.assertEqual((kernel / "file").read_text(), "after\n")
            target = root / "target"
            command("git", "init", "-q", str(target), cwd=root)
            command("git", "fetch", "-q", "--depth=1", kernel.as_uri(), base, cwd=target)
            command("git", "checkout", "-q", "--detach", "FETCH_HEAD", cwd=target)
            command("git", "fetch", str(root / "output/series.bundle"),
                    "HEAD:refs/heads/prepared-review", cwd=target)
            self.assertEqual(command("git", "rev-parse", "refs/heads/prepared-review", cwd=target),
                             outputs["head_sha"])


class PublishTests(unittest.TestCase):
    def test_base_movement_blocks_publication(self):
        env = {"REPOSITORY": "owner/linux", "BASE": "master", "BASE_SHA": "a" * 40,
               "HEAD_SHA": "b" * 40, "MESSAGE_ID": "a@b", "SERIES_VERSION": "1",
               "RUN_ID": "123", "RUN_ATTEMPT": "1", "GH_TOKEN": "secret", "COVER_AVAILABLE": "false"}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(review, "branch_sha", return_value="c" * 40), \
             mock.patch.object(review, "git") as git:
            with self.assertRaisesRegex(review.ReviewError, "Base moved"):
                review.publish()
            git.assert_not_called()

    def test_pending_review_is_not_requested_again(self):
        env = {"REPOSITORY": "owner/linux", "BASE": "master", "BASE_SHA": "a" * 40,
               "HEAD_SHA": "b" * 40, "MESSAGE_ID": "a@b", "SERIES_VERSION": "1",
               "RUN_ID": "123", "RUN_ATTEMPT": "1", "GH_TOKEN": "secret",
               "UNSAFE_REVIEW_FILES": "false", "COVER_AVAILABLE": "false"}
        responses = [{"number": 7, "html_url": "https://github.com/owner/linux/pull/7"},
                     review.APIError(409, "pending")]
        summaries = []
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(review, "branch_sha", return_value="a" * 40), \
             mock.patch.object(review, "git", side_effect=["", "b" * 40, ""]), \
             mock.patch.object(review, "api", side_effect=responses) as api, \
             mock.patch.object(review, "summary", side_effect=summaries.append):
            review.publish()
            self.assertEqual(api.call_count, 2)
        self.assertTrue(any("already pending" in s for s in summaries))

    def test_review_failure_keeps_pr_and_reports_it(self):
        env = {"REPOSITORY": "owner/linux", "BASE": "master", "BASE_SHA": "a" * 40,
               "HEAD_SHA": "b" * 40, "MESSAGE_ID": "a@b", "SERIES_VERSION": "1",
               "RUN_ID": "123", "RUN_ATTEMPT": "1", "GH_TOKEN": "secret",
               "UNSAFE_REVIEW_FILES": "false", "COVER_AVAILABLE": "false"}
        responses = [{"number": 7, "html_url": "https://github.com/owner/linux/pull/7"},
                     review.APIError(403, "not eligible")]
        summaries = []
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(review, "branch_sha", return_value="a" * 40), \
             mock.patch.object(review, "git", side_effect=["", "b" * 40, ""]), \
             mock.patch.object(review, "api", side_effect=responses), \
             mock.patch.object(review, "summary", side_effect=summaries.append):
            with self.assertRaisesRegex(review.ReviewError, "PR remains available"):
                review.publish()
        self.assertTrue(any("pull/7" in s for s in summaries))

    def test_unsafe_control_file_prevents_review_request(self):
        env = {"REPOSITORY": "owner/linux", "BASE": "master", "BASE_SHA": "a" * 40,
               "HEAD_SHA": "b" * 40, "MESSAGE_ID": "a@b", "SERIES_VERSION": "1",
               "RUN_ID": "123", "RUN_ATTEMPT": "1", "GH_TOKEN": "secret",
               "UNSAFE_REVIEW_FILES": "true", "COVER_AVAILABLE": "false"}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(review, "branch_sha", return_value="a" * 40), \
             mock.patch.object(review, "git", side_effect=["", "b" * 40, ""]), \
             mock.patch.object(review, "api", return_value={"number": 7, "html_url": "https://example.com"}) as api, \
             mock.patch.object(review, "summary"):
            with self.assertRaisesRegex(review.ReviewError, "review-control"):
                review.publish()
            self.assertEqual(api.call_count, 1)


if __name__ == "__main__":
    unittest.main()
