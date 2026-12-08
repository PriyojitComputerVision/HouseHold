# Security Policy

## Supported versions

Household Expenses is released from the `main` branch; the live site always runs the latest commit
that passed CI. Security fixes go to `main` only.

| Version                 | Supported          |
| ----------------------- | ------------------ |
| 1.0.x (latest `main`)   | :white_check_mark: |
| Older commits and forks | :x:                |

## Reporting a vulnerability

Please **do not open a public issue** for security problems. A running installation also publishes
these details at `/.well-known/security.txt` (RFC 9116).

Report them privately through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability**. Include:

- what is affected (page, API endpoint or file) and the impact you see,
- steps to reproduce, and any proof-of-concept,
- the version or commit you tested.

What to expect:

- an acknowledgement within **7 days**,
- an assessment and, if the report is accepted, a plan and expected fix date within **14 days**,
- a fix released on `main` (and deployed) as soon as it is ready; you will be credited in the fix
  unless you prefer not to be,
- if the report is declined, an explanation of why.

Please test only against your own installation (for example `uv run household` or the Docker image),
not the live site, and never access or change other people's data.

## How the app is protected

- Role- and attribute-based access checks on every API route, with per-household isolation.
- Argon2id passwords, HttpOnly cookie sessions with CSRF protection, and sign-in lockouts.
- E-mail addresses (with a blind index for look-ups) and phone numbers encrypted at rest (AES-256-GCM).
- Strict Content-Security-Policy (no inline scripts or styles); API docs disabled in production.
- Cross-origin isolation headers (COOP, COEP `credentialless`, CORP `same-origin`); CORS closed unless
  explicit origins are configured, and state-changing API calls from other sites are refused (Origin check).
- Household-scoped look-ups on every record ID (no IDOR), tested across households.
- SQL only through SQLAlchemy bound parameters; a test rejects SQL text built from strings.
- No `Server` banner; the API is marked `noindex`, and robots.txt keeps crawlers to the public pages.
- Every change is checked in CI with ruff, bandit, pip-audit, the test suite and a Docker build;
  Dependabot keeps dependencies up to date.
