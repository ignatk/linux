#!/usr/bin/env python3
"""Prepare and publish a review-only PR from a lore patch series."""

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


ROOT = Path.cwd()
KERNEL = ROOT / "kernel"
OUTPUT = ROOT / "review-output"
MSGID = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+")
SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class ReviewError(Exception):
    pass


def run(args, *, cwd=None, env=None, capture=True):
    result = subprocess.run(args, cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.STDOUT if capture else None)
    if result.returncode:
        raise ReviewError(f"{args[0]} failed ({result.returncode}):\n{result.stdout or ''}")
    return (result.stdout or "").strip()


def git(*args, env=None):
    return run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=KERNEL, env=env)


def message_id(value):
    value = value.strip()
    if "://" in value:
        url = urllib.parse.urlsplit(value)
        if (url.scheme != "https" or url.netloc != "lore.kernel.org"
                or url.query or url.fragment):
            raise ReviewError("Only HTTPS lore.kernel.org URLs without query or fragment are supported")
        parts = url.path.strip("/").split("/")
        if len(parts) == 3 and parts[-1] in ("T", "t"):
            parts.pop()
        if len(parts) != 2 or not re.fullmatch(r"[A-Za-z0-9._+-]+", parts[0]):
            raise ReviewError("Expected a lore URL containing an archive and Message-ID")
        value = urllib.parse.unquote(parts[1])
    value = value.removeprefix("<").removesuffix(">")
    if len(value) > 998 or not MSGID.fullmatch(value):
        raise ReviewError("Invalid Message-ID")
    return value


def valid_version(value):
    if value and (not re.fullmatch(r"[1-9][0-9]{0,3}", value)):
        raise ReviewError("Version must be a positive integer")
    return value


def repository():
    repo = os.environ["REPOSITORY"]
    if not REPO.fullmatch(repo):
        raise ReviewError("Invalid repository name")
    return repo


def branch_sha(repo, branch):
    result = run(["git", "ls-remote", "--exit-code", "--heads",
                  f"https://github.com/{repo}.git", f"refs/heads/{branch}"])
    lines = result.splitlines()
    if len(lines) != 1:
        raise ReviewError("Base branch could not be resolved uniquely")
    sha, ref = lines[0].split("\t", 1)
    if not SHA.fullmatch(sha) or ref != f"refs/heads/{branch}":
        raise ReviewError("Unexpected base branch response")
    return sha


def output(name, value):
    if "\n" in value or "\r" in value:
        raise ReviewError("Invalid workflow output")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        file.write(f"{name}={value}\n")


def summary(text):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
        file.write(text + "\n")
    print(text, flush=True)


def validate():
    mid = message_id(os.environ["INPUT_PATCHSET"])
    base = os.environ["INPUT_BASE"]
    valid_version(os.environ.get("INPUT_VERSION", ""))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", base):
        raise ReviewError("Invalid base branch")
    run(["git", "check-ref-format", "--branch", base])
    sha = branch_sha(repository(), base)
    output("base", base)
    output("base_sha", sha)
    output("message_id", mid)


def unsafe_path(path):
    parts = path.split("/")
    return (path == ".github/copilot-instructions.md"
            or path.startswith((".github/instructions/", ".github/skills/",
                                ".github/workflows/"))
            or parts[-1] in {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "REVIEW.md"})


def prepare():
    mid = message_id(os.environ["MESSAGE_ID"])
    version = valid_version(os.environ.get("INPUT_VERSION", ""))
    base = os.environ["BASE_SHA"]
    if not SHA.fullmatch(base) or git("rev-parse", "HEAD") != base:
        raise ReviewError("Checked-out base does not match the selected base SHA")
    OUTPUT.mkdir(exist_ok=True)
    git("config", "user.name", "Lore review automation")
    git("config", "user.email", "lore-review@users.noreply.github.com")
    args = ["b4", "am", "-o", str(OUTPUT)]
    if version:
        args += ["-v", version]
    args += ["--", mid]
    proc = subprocess.run(args, cwd=KERNEL, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT)
    log = proc.stdout
    (OUTPUT / "b4.log").write_text(log, encoding="utf-8")
    print("b4 diagnostics were saved to the workflow artifact.", flush=True)
    if proc.returncode or "WARNING: Thread incomplete!" in log:
        raise ReviewError("b4 failed or reported an incomplete series")
    total = re.search(r"^Total patches: ([0-9]+)$", log, re.MULTILINE)
    if not total or int(total.group(1)) < 1:
        raise ReviewError("b4 did not report a nonempty patch series")
    mailboxes = list(OUTPUT.glob("*.mbx"))
    if len(mailboxes) != 1 or mailboxes[0].stat().st_size == 0:
        raise ReviewError("b4 did not produce exactly one nonempty mailbox")
    match = re.match(r"v([1-9][0-9]*)_", mailboxes[0].name)
    selected_version = match.group(1) if match else "1"
    if version and selected_version != version:
        raise ReviewError("b4 selected a different version than requested")
    git("am", str(mailboxes[0]))
    head = git("rev-parse", "HEAD")
    count = int(git("rev-list", "--count", f"{base}..{head}"))
    if count != int(total.group(1)):
        raise ReviewError("Applied commit count does not match b4's patch count")
    changed = git("diff", "--no-renames", "--name-only", "-z", base, head).split("\0")
    unsafe = any(unsafe_path(path) for path in changed if path)
    if unsafe:
        raise ReviewError("Patch changes review-control files; refusing publication because automatic reviews may be enabled")
    git("bundle", "create", str(OUTPUT / "series.bundle"), f"{base}..HEAD")
    output("head_sha", head)
    output("version", selected_version)
    output("cover", str(bool(list(OUTPUT.glob("*.cover")))).lower())
    output("unsafe", str(unsafe).lower())


class APIError(ReviewError):
    def __init__(self, status, body):
        self.status = status
        self.body = body
        super().__init__(f"GitHub API returned {status}: {body[:1000]}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api(method, path, token, data=None):
    payload = json.dumps(data).encode() if data is not None else None
    request = urllib.request.Request(
        "https://api.github.com" + path, data=payload, method=method,
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": f"Bearer {token}",
                 "X-GitHub-Api-Version": "2026-03-10",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise APIError(error.code, error.read().decode("utf-8", "replace")) from error
    except urllib.error.URLError as error:
        raise ReviewError(f"GitHub API connection failed: {error.reason}") from error


def publish():
    repo = repository()
    base = os.environ["BASE"]
    base_sha = os.environ["BASE_SHA"]
    head_sha = os.environ["HEAD_SHA"]
    mid = message_id(os.environ["MESSAGE_ID"])
    version = valid_version(os.environ["SERIES_VERSION"])
    cover = os.environ["COVER_AVAILABLE"]
    run_id, attempt = os.environ["RUN_ID"], os.environ["RUN_ATTEMPT"]
    if not (SHA.fullmatch(base_sha) and SHA.fullmatch(head_sha)
            and run_id.isdecimal() and attempt.isdecimal()
            and cover in {"true", "false"}):
        raise ReviewError("Invalid prepared series metadata")
    token = os.environ["GH_TOKEN"]
    if branch_sha(repo, base) != base_sha:
        raise ReviewError("Base moved during preparation; rerun the workflow")
    git("fetch", str(OUTPUT / "series.bundle"), "HEAD:refs/heads/prepared-review")
    if git("rev-parse", "refs/heads/prepared-review") != head_sha:
        raise ReviewError("Prepared bundle does not match the expected head")
    branch = f"lore-review/{run_id}-{attempt}"
    auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = os.environ.copy()
    env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {auth}", "GIT_TERMINAL_PROMPT": "0"})
    git("push", f"https://github.com/{repo}.git",
        f"refs/heads/prepared-review:refs/heads/{branch}", env=env)
    summary(f"Published branch `{branch}`. If PR creation fails, remove it manually.")
    if branch_sha(repo, base) != base_sha:
        raise ReviewError("Base moved after branch push; no PR created. Rerun and clean up the branch.")
    url = "https://lore.kernel.org/r/" + urllib.parse.quote(mid, safe="@._+-")
    body = (f"**Review only:** do not merge this PR. Reply to lore manually.\n\n"
            f"- Lore: {url}\n- Selected b4 version: v{version}\n"
            f"- Base: `{base}` at `{base_sha}`\n- Prepared head: `{head_sha}`\n\n"
            f"Cover letter: {'available in the Actions artifact' if cover == 'true' else 'not present'}.\n"
            "b4 diagnostics are available in the Actions artifact. Patch content is untrusted.")
    pr = api("POST", f"/repos/{repo}/pulls", token,
             {"title": f"Lore patch review v{version} ({run_id}-{attempt})",
              "head": branch, "base": base, "body": body})
    number, pr_url = pr["number"], pr["html_url"]
    summary(f"Review PR: {pr_url}")
    if branch_sha(repo, base) != base_sha:
        raise ReviewError("Base moved while creating the PR; no review requested. Close the PR and rerun.")
    if os.environ["UNSAFE_REVIEW_FILES"] != "false":
        raise ReviewError("Patch changes review-control files; automatic Copilot review was not requested.")
    review_token = os.environ.get("COPILOT_REVIEW_TOKEN") or token
    try:
        api("POST", f"/repos/{repo}/pulls/{number}/copilot-code-review", review_token, {})
    except APIError as error:
        if error.status == 409:
            summary("Copilot review is already pending; no duplicate request was created.")
            return
        raise ReviewError(f"Copilot request failed; PR remains available. {error}") from error
    summary("Copilot review requested; acceptance does not mean the review has completed.")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"validate", "prepare", "publish"}:
        raise ReviewError("Expected validate, prepare, or publish")
    {"validate": validate, "prepare": prepare, "publish": publish}[sys.argv[1]]()


if __name__ == "__main__":
    try:
        main()
    except (ReviewError, KeyError, OSError, ValueError) as error:
        print("ERROR: " + str(error).replace("\n", "\nERROR: "), file=sys.stderr)
        sys.exit(1)
