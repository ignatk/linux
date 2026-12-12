# Lore patch review workflow

This manually dispatched workflow applies a public lore series to a branch of
this fork, opens a **public, review-only** PR against that branch and requests
GitHub Copilot code review. It does not merge, sign off, or send mail. Review
the results yourself and reply to the mailing list manually.

## Setup

- The workflow file must exist on the repository's default `master` branch.
  Run it from `master`; the independently selected base is the branch against
  which the patches are applied and the PR is opened.
- Enable Actions and allow GitHub Actions to create pull requests in repository
  settings. The workflow token needs contents and pull-request write access
  for publication. Branch protection and repository policy may restrict it.
- Enable and license Copilot code review for the requesting actor and this
  repository. The workflow first uses `GITHUB_TOKEN` to request review. If
  that actor/token is not eligible or authorized, set the Actions secret
  `COPILOT_REVIEW_TOKEN` to a supported, appropriately scoped token belonging
  to an eligible actor. Verify the actual token type and permissions against
  [GitHub's API documentation](https://docs.github.com/en/rest/pulls/copilot-code-review);
  repository write permissions alone do not guarantee Copilot eligibility.
- Disable automatic Copilot review for these PRs when using the explicit
  request in this workflow. GitHub rejects a second request while one is
  pending, but an automatic review that completes first could be requested
  again. This workflow cannot atomically coordinate with automatic reviews.
- This public repository exposes PR content and AI comments. Copilot may send
  patches and surrounding repository context to its AI service. Check your
  organization's policy and Copilot usage and billing before running it.
- The hosted runner needs network access to GitHub, lore.kernel.org and PyPI.
  The workflow pins b4 0.16.0; pip resolves its transitive dependencies.

## Run

Select **Actions → Lore patchset review → Run workflow**, using `master` as
the workflow branch. Enter a lore URL such as
`https://lore.kernel.org/all/20200313231252.64999-1-keescook@chromium.org/`
or a Message-ID, and an existing branch in this fork as the base. The base is
resolved once, then checked for movement before and after PR creation. A later
base movement can still change GitHub's displayed diff; recheck it before
relying on a review.

The separate **Sync cryptodev** workflow updates this fork's `cryptodev`
branch from the `master` branch of Herbert's cryptodev tree every six hours
and can also be run manually from `master`. It only permits fast-forward
updates. If upstream rewinds, the branches diverge, a branch is protected, or
the upstream cannot be reached, the sync fails visibly rather than overwriting
history; inspect the run and resolve the situation manually. The workflow
uses the built-in Actions token and does not use `COPILOT_REVIEW_TOKEN`.
When GitHub does not already have the upstream commit, the workflow fetches
the kernel.org history, which may take substantial network and runner resources.

Optionally enter a numeric series version. Otherwise b4 chooses the highest
version it finds in the retrieved thread. b4 may reconstruct a partial reroll
and add valid follow-up review trailers; its warnings, attestation information
and exact choice are in the `b4.log` artifact. The cover letter, if present,
is included in the artifact. The workflow fails
on an incomplete series or a patch application conflict. It uses a shallow
base checkout and does not attempt three-way application or fetch dependencies;
choose a suitable base if the series does not apply.

Each dispatch or retry creates a separate `lore-review/<run>-<attempt>` branch
and PR. No existing branch is overwritten. The Actions summary links the PR
and reports whether a Copilot request was accepted or already pending; that is
not a completed review. Check the PR timeline for the eventual review or a
service failure. The PR contains the original lore link, selected version and
base and head SHAs. No email is sent.

## Failures and security

Failures are visible in the Actions run. The b4 diagnostic artifact is kept
for seven days when available. A failure before publication creates no branch;
a failure after push reports the branch name, and a failure after PR creation
also reports the PR URL. Close unwanted PRs and delete their corresponding
review branches manually. If Copilot is unavailable or ineligible, the PR
remains available for a manual review request after fixing the configuration.
GitHub may require approval for other workflows triggered by a PR created with
`GITHUB_TOKEN`; this workflow does not rely on those workflows.

Patch content is untrusted. Application runs with read-only permissions on a
separate runner from publication; Git hooks are disabled and no code from the
patched tree is run. A patch modifying workflow or Copilot/agent instruction
files is not published, because repository-level automatic review could start
as soon as a PR is created and Copilot reads instructions from the PR head.
Review such changes manually.
PR creation and review use separate credentials only when the optional review
token is configured. Do not put credentials in the workflow inputs.

## Sashiko follow-up

[Sashiko](https://github.com/sashiko-dev/sashiko) supports local Linux kernel
commit-range reviews (`sashiko review BASE..HEAD`) and documents a
[Copilot CLI backend](https://github.com/sashiko-dev/sashiko/blob/main/docs/llm-providers.md).
This is not the same service as native Copilot PR review. A future opt-in
integration should first validate headless authentication and subscription
limits, pin a release, control resource usage and costs, and define a safe
mapping of findings to public PR comments. Its
[GitHub forge integration](https://github.com/sashiko-dev/sashiko/blob/main/docs/GITHUB_SETUP.md)
is experimental and requires a separately operated service; it is not used by
this workflow.
