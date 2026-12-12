# Contributing and pull requests

Nobody pushes directly to `main`, including the repository owner. Every change goes through a
pull request, and the pull request can only be merged once CI passes. The
[Branch protection ruleset](Branch-Protection-Ruleset) enforces this.

## Making a change

```powershell
git switch main
git pull
git switch -c short-description-of-change     # e.g. fix-budget-rounding

# ...edit, then check locally:
cd backend
uv run ruff check .
uv run bandit -q -c pyproject.toml -r app
uv run pytest                                  # needs TEST_DATABASE_URL, see the README

git add <files>
git commit -m "Say what changed and why"
git push -u origin short-description-of-change
```

Then open a pull request into `main` on GitHub (GitHub shows a **Compare & pull request** button after the push).

## What has to pass before merging

| Check | What it runs |
| --- | --- |
| Backend (lint, security, tests) | Ruff, Bandit, pip-audit, Alembic migration check, the full pytest suite on PostgreSQL 17 |
| Frontend (syntax, unit tests) | Syntax check of every script and the calculator unit tests |
| Docker image builds and starts | Builds the image and checks that `/health` answers. Docker layers are cached in GitHub Actions (`type=gha`), so only the code layers rebuild; the step normally takes under a minute |

The branch must also be up to date with `main`. If it is behind, use **Update branch** on the pull
request, and CI runs again. Review comments must be resolved before merging.

No approving review is required, because GitHub does not let anyone approve their own pull request
and the project currently has one maintainer. Raise the approval count in the ruleset when more
people contribute.

## After merging

Merging into `main` deploys automatically: Render waits for CI to pass on `main`, then switches to the
new version with no downtime. See [Deployment on Render](Deployment-on-Render).

Delete the branch after merging (GitHub offers a button).

## Rules the code must follow

- Every API route that needs sign-in uses `guard(resource, action)`. A test fails if one is missing.
- Records are looked up within the user's household; members change only their own records.
- SQL goes through SQLAlchemy expressions with bound parameters. A test fails if SQL text is built from strings.
- Money is `Decimal` / `NUMERIC(14,2)`; dates use IST.
- Front end: no inline scripts or event handlers (strict CSP); build the DOM with `h()`.
- Never commit `.env`, keys or `storage/`.
