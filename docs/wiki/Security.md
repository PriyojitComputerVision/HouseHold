# Security

How the app protects family data. To report a problem, use **Security → Report a vulnerability** on
GitHub (details in [SECURITY.md](https://github.com/PriyojitComputerVision/HouseHold/blob/main/SECURITY.md));
please do not open a public issue.

## Who can see and change what

- **RBAC (roles):** Super Admin, Admin and Member, plus fine-grained permissions. Every API route that
  needs sign-in is wrapped in `guard(resource, action)`; a test fails if any route lacks it.
- **ABAC (attributes):** each request is also checked against the record's household and owner.
  Policies deny by default.
- **No IDOR:** records are always looked up within the user's household. Guessing another household's
  record ID returns "not found", so IDs cannot even be confirmed. A test has an Admin of one household
  try to read, change and delete another household's expenses, investments, budgets, recurring payments
  and users.
- Members add, edit and delete only their own records; only admins delete users.

## Sign-in and sessions

- Passwords hashed with Argon2id; lockout after repeated failures; rate limits on sign-in endpoints.
- Sessions in HttpOnly, Secure, SameSite cookies, with a CSRF token on every change.
- Optional Google or Neon Auth sign-in.

## Data at rest

- E-mail addresses and phone numbers are encrypted with AES-256-GCM. E-mails have a blind index for
  look-ups; phone numbers are bound to their owner. E-mails are never logged unmasked.
- Money is stored as exact decimals.

## Database (SQL injection)

- All queries are built with SQLAlchemy and sent as bound parameters (asyncpg prepared statements),
  never pasted into SQL text.
- Search text is escaped so `%` and `_` match literally; sorting only accepts known column names.
- A test scans the code and fails if `text()`, `execute()` or similar is ever given SQL built from strings;
  other tests send classic injection payloads and check they are treated as plain text.

## Browser protections (HTTP headers)

| Header | Value | Why |
| --- | --- | --- |
| Content-Security-Policy | strict, no `unsafe-inline` | Blocks injected scripts |
| Strict-Transport-Security | 1 year, subdomains | HTTPS only |
| Cross-Origin-Opener-Policy | `same-origin-allow-popups` | Isolates the window; Google Sign-In popup still works |
| Cross-Origin-Embedder-Policy | `credentialless` | Cross-origin content loads without cookies (not on the sign-in page, whose Google frame cannot support it) |
| Cross-Origin-Resource-Policy | `same-origin` | Other sites cannot embed our files or API responses |
| X-Frame-Options / `frame-ancestors` | `DENY` / `'none'` | No clickjacking |
| X-Content-Type-Options | `nosniff` | No MIME sniffing |
| Referrer-Policy | `strict-origin-when-cross-origin` | Limits what leaks in links |
| X-Robots-Tag (API) | `noindex, nofollow` | API responses are never indexed |

The application does not send a `Server` banner. (On Render, `Server: cloudflare` comes from Render's
own edge proxy.)

## Cross-origin requests (CORS)

- CORS is closed by default: the front end is served by the app itself, so other websites cannot read
  API responses.
- `CORS_ORIGINS` may list exact origins (such as `https://app.example.com`) if ever needed. `*`, wildcards
  and addresses with paths are refused at start-up.
- Changes (POST, PUT, PATCH, DELETE) sent from another website are rejected with `ORIGIN_DENIED`,
  including sign-in, which stops login CSRF.

## Public files

| Address | Contents |
| --- | --- |
| `/robots.txt` | Lets search engines see only the welcome, sign-in and sign-up pages; blocks the app and `/api/` |
| `/sitemap.xml` | Lists those public pages |
| `/.well-known/security.txt` | How to report vulnerabilities (RFC 9116); its expiry date renews itself |

**No source maps.** Source maps (`*.map`) would hand out the original, unminified source, so the app never
serves them: any `.map` address answers "not found", even if such a file is on disk. Bundled libraries
(such as Chart.js in `frontend/vendor/`) have their `sourceMappingURL` comment removed when they are added
or updated, and a test fails if any front-end script still points at a map.

## Checks on every change

Ruff (with security rules), Bandit, pip-audit, the full test suite and a Docker start-up test run in CI
on every pull request. Dependabot keeps dependencies up to date. See
[Contributing and pull requests](Contributing-and-Pull-Requests).
