# Household Expenses

A private, self-hosted expense tracker for one family (or a few households), with budgets, investments
(LIC, PPF, NPS, mutual funds, shares, bonds and more), plain-language analytics and machine-learning
forecasts. It is built to be easy for elders: large text, big buttons, a zoom control on every page,
and a phone-first layout.

Everything is free and open source. No paid services and no credit card are needed.

**Live app:** <https://household-priyojit.onrender.com>. Accounts are created by sign-up and
approved by an admin. On the free plan the first visit after a quiet spell takes about a minute
while the app wakes up.

## What it does

- **Expenses:** add, edit and delete your own entries, with a built-in calculator (`120+45.5`, `-10%`),
  receipts, duplicate warnings, import/export, a day-by-day auto-sum and live totals.
- **Budgets:** monthly and per-category budgets, ±% adjustments with a live preview, copy last month,
  and alerts at 70 / 85 / 100 %.
- **Recurring payments:** rent, bills and EMIs are added automatically on schedule.
- **Investments:** LIC, PPF, NPS, Mutual Fund, Shares, Bonds, FD, RD, EPF, SSY, Gold, Real estate.
  - Track contributions, withdrawals, income and valuations, with XIRR returns.
  - 10-year forecast with a 95 % range (see [How the forecasts work](#how-the-forecasts-work)).
- **Analytics:**
  - Dashboard: where the money went, the last 12 months, day-by-day spikes, who paid and payment methods.
  - What-if sliders.
  - Reports in CSV, Excel or PDF.
- **Forecast & tips:** next month's spending per category with a 95 % prediction interval, anomaly
  alerts and saving tips.
- **Notices:** admins post important messages for everyone (info / important / urgent, pinned,
  with start and end dates). Unread notices appear at the top of Home.
- **Administration:**
  - Approve sign-ups, roles and fine-grained permissions.
  - Delete users, either keeping their records or removing them too.
  - Password help, categories, Google Sheets sync, an activity (audit) log, and ML model approval/rollback.
- **Security:**
  - Access control: role- and attribute-based checks on every API, and per-household isolation.
  - Passwords and sessions: Argon2id passwords, HttpOnly cookie sessions with CSRF protection and lockouts.
  - E-mail addresses are encrypted at rest (AES-256-GCM).
  - Strict Content-Security-Policy.

**Who can do what:**

- Members add, edit and delete **their own** records.
- Only admins can delete users and those users' records.
- Only the Super Admin manages admins, permissions and ML settings.

## Run it locally (Windows, macOS or Linux)

**Requirements:**

- [uv](https://docs.astral.sh/uv/). It installs Python 3.14.5 by itself.
- A PostgreSQL database. Either option works:
  - **Neon** (free tier): create a project and copy its connection string.
  - **Local PostgreSQL 17**, or the Docker image below, which has PostgreSQL built in.

```powershell
git clone https://github.com/PriyojitComputerVision/HouseHold.git
cd HouseHold
Copy-Item .env.example .env          # macOS/Linux: cp .env.example .env
uv run household-admin gen-secrets   # paste the two printed values into .env
notepad .env                         # set DATABASE_URL and the SUPER_ADMIN_* lines
uv run household
```

Open **<http://localhost:8000>** and sign in with your `SUPER_ADMIN_USER_ID`.

To give the Super Admin a password, use either option:

- Set `SUPER_ADMIN_INITIAL_PASSWORD` in `.env`. It is used once, and you must change it at first sign-in.
- Run `uv run household-admin set-password <your_admin_user_id>`.

`uv run household` does everything: it installs dependencies on the first run, brings the database
schema up to date, and starts the web server.

**Useful options:**

| Command | What it does |
| --- | --- |
| `uv run household --reload` | Restart automatically when code changes (development) |
| `uv run household --port 9000` | Use another port |
| `uv run household --no-migrate` | Skip the database upgrade step |
| `uv run household-admin check` | Test the database, storage and encryption settings |
| `uv run household-admin unlock <id>` | Clear a login lockout |
| `uv run household-admin backup` / `restore <file>` | Back up / restore the database (needs `pg_dump`) |

**Using it from a phone on the same Wi-Fi:** open `http://<your-PC-IP>:8000`. For sign-in over the
network, use HTTPS: set `SSL_CERTFILE` / `SSL_KEYFILE`, or put Caddy in front.

## Run it with Docker

One `Dockerfile` and one command. When no database is configured, PostgreSQL runs inside the
container, so nothing else is needed.

```powershell
docker build -t household .
docker run -d --name household -p 8000:8000 -v household-data:/data `
  -e SUPER_ADMIN_USER_ID=admin -e SUPER_ADMIN_EMAIL=you@example.com `
  -e SUPER_ADMIN_INITIAL_PASSWORD="Choose-a-long-one-2026" household
```

Then open <http://localhost:8000>.

**What the image does:**

- Use your own settings with `--env-file .env`. If `DATABASE_URL` points to Neon, Neon is used instead
  of the built-in database.
- Everything is kept in the `household-data` volume: the database, receipts, ML models and the
  generated keys. **Back up that volume.**
- `SECRET_KEY` and `EMAIL_ENCRYPTION_KEY` are generated on the first start unless you supply them.
  Losing the encryption key makes stored e-mail addresses unreadable.
- The container runs the same `household` command as non-root user `app`. It has a health check
  on `/health`.

**Updating to a new version** replaces the old image and container. Your data stays in the volume.

```powershell
git pull
docker build -t household .
docker rm -f household
docker run -d --name household -p 8000:8000 -v household-data:/data --env-file .env household
docker image prune -f --filter label=app=household   # removes only this app's old, untagged images
```

## Deploy to Render (free)

The app is deployed at **<https://household-priyojit.onrender.com>**.

[render.yaml](render.yaml) describes the service. It is a free Docker web service in Virginia, next
to a Neon `us-east-1` database, so the many small database queries behind each page stay fast.
To set up your own copy, follow these steps:

1. Sign in at render.com with GitHub. No credit card is needed.
2. Choose **New → Blueprint** and pick this repository.
3. Fill in the secret values from your `.env`. `SECRET_KEY` and `EMAIL_ENCRYPTION_KEY` **must be the
   same values** that encrypted your existing data.

After that, every push to `main` is deployed automatically once GitHub CI passes. Render builds the
new image, switches traffic to it when `/health` is OK, then removes the old one, with no downtime.

On the free plan, the service sleeps after 15 idle minutes, and the first visit afterwards takes
about a minute. Receipts and ML models go to S3 storage because the free instance has no
persistent disk.

## Configuration

All settings live in `.env`. Copy them from [.env.example](.env.example), which explains each one.
`.env` is git-ignored and must never be committed.

| Setting | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection (Neon URLs with `sslmode=require` work as-is) |
| `SECRET_KEY`, `EMAIL_ENCRYPTION_KEY` | Session signing and e-mail encryption keys (`household-admin gen-secrets`) |
| `SUPER_ADMIN_USER_ID`, `SUPER_ADMIN_EMAIL`, `SUPER_ADMIN_INITIAL_PASSWORD` | First administrator |
| `STORAGE_BACKEND` = `local` or `s3` | Where receipts and ML models are stored (S3-compatible, e.g. Neon object storage) |
| `APP_TIMEZONE` | Defaults to `Asia/Kolkata` (IST) for "today", months and schedules |
| `GOOGLE_CLIENT_ID`, `NEON_AUTH_URL` | Optional Google / Neon Auth sign-in |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | Optional Google Sheets sync (one sheet, with automatic sums) |

## How the forecasts work

### Household spending

- **Model:** LightGBM with a Tweedie loss, per category and month. Features include lags, rolling
  means, seasonality, budgets and recurring payments.
- **Testing before use:** every trained model is tested with a rolling-origin backtest against a
  3-month moving-average baseline.
- **Loss and 95 % CI:** MAE, RMSE and WAPE are reported with **95 % bootstrap confidence intervals**
  (1000 resamples), and a train/validation loss curve is shown.
- **Prediction intervals:** split-conformal **95 % intervals**.
- **Approval:** an admin must approve a model before it is published. Rollback is one click.
- **Storage:** model files are saved in storage (local or S3) with a SHA-256 checksum. They are
  loaded from there and verified before use.

### Investments

- **Contracted products (FD, RD, bonds):** compound interest at the contracted rate.
- **Administered-rate products (PPF, EPF, SSY, LIC):** compound interest with a ±1 percentage-point
  band for possible rate changes.
- **Market-linked holdings (mutual funds, shares, NPS, gold, real estate):**
  - Monthly returns come from your own valuations (Modified Dietz) and are shrunk toward an
    asset-class prior when the history is short.
  - The result is backtested against a no-growth baseline. The backtest loss is reported with a 95 %
    bootstrap CI and the empirical coverage of the 95 % band.
  - The portfolio is simulated with 2000 correlated Monte-Carlo paths, giving a median plus a
    2.5 %–97.5 % range.

CPU-heavy work (training, simulations) runs off the event loop. The whole API is async.

## Tests

```powershell
cd backend
$env:TEST_DATABASE_URL = "postgresql://USER:PASSWORD@localhost:5432/postgres"  # a server where tests may CREATE DATABASE
uv run pytest           # API, access control, ML, investments, notices, Sheets
uv run ruff check .
cd ..\frontend
npm test                # calculator unit tests (Node 22+)
```

The tests create and drop their own temporary database.

## Continuous integration

[.github/workflows/ci.yml](.github/workflows/ci.yml) runs on every pull request into `main` and every
push to `main`. It runs these checks:

- Ruff and Bandit.
- A dependency vulnerability audit.
- An Alembic migration check.
- The full pytest suite against PostgreSQL 17.
- Front-end syntax checks and unit tests.
- A Docker build and start-up test.

Nothing is deployed automatically. If a future job needs credentials, store them under
**Settings → Secrets and variables → Actions**. [scripts/set-github-secrets.ps1](scripts/set-github-secrets.ps1)
copies the values from your local `.env` into GitHub secrets with the GitHub CLI, without printing them.

## Project layout

```text
backend/            FastAPI app (package "household"): app/, migrations/ (Alembic), tests/
frontend/           Plain HTML/CSS/JS pages, Chart.js (vendored), front-end tests
Dockerfile          Single image: app + optional built-in PostgreSQL
pyproject.toml      uv workspace root, so `uv run household` works from here
.github/workflows/  CI
```

## License

[Apache-2.0](LICENSE)
