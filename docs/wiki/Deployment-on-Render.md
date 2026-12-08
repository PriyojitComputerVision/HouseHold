# Deployment on Render

The app runs at <https://household-priyojit.onrender.com> as a free Docker web service in Virginia,
next to its Neon PostgreSQL database (`us-east-1`). The service is described in
[render.yaml](https://github.com/PriyojitComputerVision/HouseHold/blob/main/render.yaml).

## How a release happens

1. A pull request is merged into `main` (direct pushes are blocked; see
   [Contributing and pull requests](Contributing-and-Pull-Requests)).
2. GitHub CI runs on `main`.
3. Render deploys only after CI passes (`autoDeployTrigger: checksPass`). It builds the image, switches
   traffic once `/health` answers, then stops the old version, with no downtime.

On the free plan the service sleeps after 15 idle minutes; the first visit afterwards takes about a minute.

## Environment settings

Plain settings are in `render.yaml` and applied when Render syncs the blueprint. Secrets are entered
once in the Render dashboard (**Environment**) and never stored in git.

| Setting | Where | Notes |
| --- | --- | --- |
| `ENVIRONMENT=production` | render.yaml | Hides the API docs, requires a strong `SECRET_KEY` |
| `PUBLIC_BASE_URL` | render.yaml | `https://household-priyojit.onrender.com`, used in sitemap, robots.txt and security.txt |
| `COOKIE_SECURE=true`, `FORWARDED_ALLOW_IPS=*` | render.yaml | Render terminates HTTPS and forwards the client address |
| `STORAGE_BACKEND=s3` | render.yaml | The free instance has no disk; receipts and models go to S3 storage |
| `DATABASE_URL` | dashboard (secret) | Neon connection string |
| `SECRET_KEY`, `EMAIL_ENCRYPTION_KEY` | dashboard (secret) | Must stay the same, or stored e-mails become unreadable |
| `S3_BUCKET`, `AWS_*` | dashboard (secret) | S3-compatible storage |
| `SUPER_ADMIN_*`, `GOOGLE_CLIENT_ID` | dashboard (secret) | First administrator and Google Sign-In |
| `CORS_ORIGINS` | not set | Leave empty. `*` or a non-origin value stops the app from starting |

The full list, with explanations, is in
[.env.example](https://github.com/PriyojitComputerVision/HouseHold/blob/main/.env.example).

## Checking a release

After a deploy, these should all work:

- <https://household-priyojit.onrender.com/health> returns `{"status": "ok", "database": "ok"}`.
- `/robots.txt`, `/sitemap.xml` and `/.well-known/security.txt` show the site's own address.
- Signing in with a password and with Google both work.

## Rolling back

In the Render dashboard, open the service, choose **Events**, and use **Rollback** on the last good
deploy. Then fix the problem with a pull request; the next merge deploys normally.
