# Branch protection ruleset

The ruleset **Protect main** applies to the default branch (`main`). It is stored in the repository as
[.github/rulesets/protect-main.json](https://github.com/PriyojitComputerVision/HouseHold/blob/main/.github/rulesets/protect-main.json).

## What it enforces

| Rule | Effect |
| --- | --- |
| Require a pull request before merging | Direct pushes to `main` are refused, for everyone. |
| Required approvals: 0 | A pull request is still required; no second person is needed (see below). |
| Dismiss stale approvals on push | An approval no longer counts after new commits are pushed. |
| Require conversation resolution | All review comments must be resolved before merging. |
| Require status checks to pass | The three CI jobs must succeed: Backend, Frontend and Docker. |
| Require branches to be up to date | The pull request must include the latest `main` before merging. |
| Block force pushes | History on `main` cannot be rewritten. |
| Restrict deletions | `main` cannot be deleted. |
| Bypass list: empty | Nobody, including admins, can skip these rules. |

The status checks are tied to the GitHub Actions app, so another app cannot report a fake "passed" result.

**Why zero approvals:** GitHub does not allow approving your own pull request. With one maintainer,
requiring an approval would block every merge. When others join, set **Required approvals** to 1 or
more in the ruleset.

## Applying or updating it

Rulesets live in the repository settings; the JSON file is a copy you can import.

1. Open **Settings → Rules → Rulesets**.
2. Choose **New ruleset → Import a ruleset**, and pick `.github/rulesets/protect-main.json`.
3. Check that **Enforcement status** is **Active**, then **Create**.

To change it later, edit the ruleset in Settings, then export it (**⋯ → Export ruleset**) and replace
the JSON file through a pull request so the copy in the repository stays accurate.

With the GitHub CLI signed in, the same file can be applied from a terminal:

```powershell
gh api repos/PriyojitComputerVision/HouseHold/rulesets --method POST --input .github/rulesets/protect-main.json
```

## If a CI job is renamed

The required checks match the job `name:` values in
[.github/workflows/ci.yml](https://github.com/PriyojitComputerVision/HouseHold/blob/main/.github/workflows/ci.yml).
If a job is renamed, update the ruleset in the same change, or pull requests will wait forever for a
check that never reports.
