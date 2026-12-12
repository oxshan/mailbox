# mailbox

Mailbox manager: Python 3 backend (APIFlask + Waitress + PyJWT + SQLite) + Vue 3 / TypeScript dashboard. Console routes (`/api/*`) use username/password login + JWT; external Open API routes (`/open/v1/*`, including `/open/v1/docs` OpenAPI JSON) use managed API Keys.

## Commands

- Backend tests: `cd backend && ../.venv/bin/python -m unittest test_server`
- Backend run: `cd backend && MAIL_DOMAINS=a.com,b.com ADMIN_USERNAME=admin ADMIN_PASSWORD=... SMTP_PORT=25 HTTP_PORT=8080 ../.venv/bin/python server.py`
- Frontend install: `cd frontend && yarn`
- Frontend dev (proxies `/api` and `/open` to `127.0.0.1:8080`): `yarn dev`
- Frontend typecheck + build: `yarn build` (output in `frontend/dist`, served by the backend at `/`)

## Notes

- Storage is SQLite (`backend/data/mail.db`). Schema changes must upgrade existing databases in `Store.__init__` (`add_column` or `CREATE TABLE IF NOT EXISTS`). Databases from before `SCHEMA_VERSION` 2 are renamed aside at startup, not converted.
- Backend modules import each other by plain name (`import store`), so run and test from `backend/`.
- Tests never call addy.io or Duck: `fake_sources` in `test_server.py` stands in for both. Likewise `fake_microsoft` for Outlook accounts (`accounts.py`), whose mail is read by logging in, not received over SMTP.
- `MAIL_DOMAINS` only seeds the domain table on first start; afterwards domains are managed in the dashboard.
- Dependencies are pinned to exact versions (`backend/requirements.txt` and `frontend/package.json`).
