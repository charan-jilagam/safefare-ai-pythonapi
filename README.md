# SafeFare Fleet API — Python (FastAPI)

Python port of the Spring Boot `safefareai-api-java` service. Same SQL Server schema (the Flyway files are kept in
`db/migration` for reference — the schema already exists on your DB), same `/safe-fare/api/v1/...` URLs, same
`{code, msg, data, total, extend}` envelope, same RBAC / tenant rules, same vendor-first behaviour.

## Run
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in DB, FLEET_JWT_SECRET (openssl rand -base64 48) and BSJ_API_KEY
uvicorn app.main:app --host 0.0.0.0 --port 9096
# docs: http://localhost:9096/safe-fare/docs      health: /safe-fare/actuator/health
pytest -q                   # 18 tests, no network or SQL Server needed
```
`pymssql` talks to SQL Server directly (no ODBC driver). To use pyodbc instead set `SAFEFARE_DB_URL` to a full
SQLAlchemy URL (`mssql+pyodbc://...`).

## Vendor (BSJ / GPSTrackTech) key
Each tenant's key is resolved like the Java service (`vendor_accounts.secret_ref = "env:VAR"`). A tenant with no
`vendor_accounts` row uses `BSJ_API_KEY` + `FLEET_VENDOR_BASE_URL` (single-key deployments).
`app/vendor/api.py` has one method per endpoint in `BSJ_API_EN_latest-20250616.pdf` (1.1 … 9.2).
The client never retries (several vendor GETs are destructive), honours the vendor's "retry in N seconds" 503, and
classifies every outcome (`app/vendor/status.py`).

## Layout
```
app/config.py  db.py  main.py
app/common/    errors, envelope, times (UTC store / zoned output), paging, ranges, geo, audit
app/security/  principal, permissions (cached RBAC), tokens (JWT HS256), passwords (bcrypt), deps (tenant context)
app/vendor/    client, api (all BSJ endpoints), first (vendor-first read policy), credentials, times, errors, media
app/modules/   auth, me, screens, monitor, devices_repo, telemetry   <- ported so far
app/polling/   scheduler (realtime poller)
tests/         SQLite stand-in + httpx MockTransport
```

## Port status
See `PORTING_STATUS.md`.
