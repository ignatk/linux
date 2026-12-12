#!/usr/bin/env python3
"""Fast-forward the GitHub cryptodev branch to Herbert's kernel tree."""

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request


UPSTREAM = "https://git.kernel.org/pub/scm/linux/kernel/git/herbert/cryptodev-2.6.git"
SOURCE = "refs/heads/master"
TARGET = "refs/heads/cryptodev"
REPO = "ignatk/linux"
DESTINATION = f"https://github.com/{REPO}.git"
SHA = re.compile(r"[0-9a-f]{40}")


class SyncError(Exception):
    pass


def git(*args, git_dir=None, env=None):
    cmd = ["git", "-c", "core.hooksPath=/dev/null"]
    if git_dir is not None:
        cmd += [f"--git-dir={git_dir}"]
    result = subprocess.run(cmd + list(args), capture_output=True, text=True, env=env)
    if result.returncode:
        raise SyncError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def upstream_sha():
    lines = git("ls-remote", "--exit-code", "--heads", UPSTREAM, SOURCE).splitlines()
    if len(lines) != 1:
        raise SyncError("Could not resolve upstream master uniquely")
    sha, ref = lines[0].split("\t", 1)
    if not SHA.fullmatch(sha) or ref != SOURCE:
        raise SyncError("Unexpected upstream ref response")
    return sha


def api(method, path, token, body=None, allow_missing=False):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": f"Bearer {token}",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404 and allow_missing:
            return None
        details = error.read().decode("utf-8", "replace")
        raise SyncError(f"GitHub API returned {error.code}: {details[:1000]}") from error
    except urllib.error.URLError as error:
        raise SyncError(f"GitHub API connection failed: {error.reason}") from error


def fetch_and_push(upstream, expected_target, token):
    with tempfile.TemporaryDirectory(prefix="cryptodev-sync-") as directory:
        git_dir = str(Path(directory) / "repo.git")
        git("init", "--bare", git_dir)
        git("fetch", "--filter=blob:none", "--depth=1", DESTINATION,
            f"+{TARGET}:refs/heads/current", git_dir=git_dir)
        current = git("rev-parse", "refs/heads/current", git_dir=git_dir)
        if current != expected_target:
            raise SyncError("cryptodev changed during sync; retry")
        git("fetch", UPSTREAM, f"+{SOURCE}:refs/heads/upstream", git_dir=git_dir)
        fetched = git("rev-parse", "refs/heads/upstream", git_dir=git_dir)
        if fetched != upstream:
            raise SyncError("Upstream changed during fetch; retry")
        git("merge-base", "--is-ancestor", "refs/heads/current", "refs/heads/upstream",
            git_dir=git_dir)
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env = os.environ.copy()
        env.update({"GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                    "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {auth}",
                    "GIT_TERMINAL_PROMPT": "0"})
        git("push", DESTINATION,
            f"refs/heads/upstream:{TARGET}", git_dir=git_dir, env=env)


def sync(token):
    source = upstream_sha()
    ref = api("GET", "git/ref/heads/cryptodev", token)
    target = ref["object"]["sha"]
    if not SHA.fullmatch(target):
        raise SyncError("Unexpected cryptodev ref response")
    if source == target:
        return f"cryptodev is already up to date at `{source}`."
    commit = api("GET", f"git/commits/{source}", token, allow_missing=True)
    if commit is None:
        fetch_and_push(source, target, token)
    else:
        api("PATCH", "git/refs/heads/cryptodev", token,
            {"sha": source, "force": False})
    return f"Fast-forwarded cryptodev from `{target}` to `{source}`."


def main():
    if os.environ.get("REPOSITORY") != REPO:
        raise SyncError(f"Refusing to run outside {REPO}")
    result = sync(os.environ["GH_TOKEN"])
    print(result)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(result + "\n")


if __name__ == "__main__":
    try:
        main()
    except (SyncError, KeyError, OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)
