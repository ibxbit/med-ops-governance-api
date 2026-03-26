# Medical Ops Governance API

Containerized FastAPI + PostgreSQL backend. The project is designed to start with Docker Compose only, without relying on local Python or local database setup.

## 1) Start Command (How to run)

Required environment variable:

```bash
export JWT_SECRET="replace-with-strong-secret"
```

PowerShell:

```powershell
$env:JWT_SECRET="replace-with-strong-secret"
```

Recommended security env vars:

```bash
export FIELD_ENCRYPTION_KEY="32-byte-or-longer-secret"
export ENFORCE_HTTPS="true"
export ALLOW_INSECURE_LOCALHOST="false"
```

```bash
docker compose up --build
```

Optional detached mode:

```bash
docker compose up --build -d
```

Stop services:

```bash
docker compose down
```

Stop and remove volumes (including database data):

```bash
docker compose down -v
```

## 2) Service Address (Services list)

- API service (`api`): `http://localhost:8000`
- API health endpoint: `http://localhost:8000/health`
- API OpenAPI docs: `http://localhost:8000/docs`
- PostgreSQL service (`db`): `localhost:5432`
  - Database: `medical_ops`
  - Username: `postgres`
  - Password: `postgres`

Defined runtime dependencies in `docker-compose.yml`:

- `api` (FastAPI app in Docker)
- `db` (PostgreSQL 16 in Docker)
- Explicit port mappings:
  - `8000:8000` (API)
  - `5432:5432` (PostgreSQL)

## 3) Verification Method

After `docker compose up --build`, verify with the following checks.

### A. Service status

```bash
docker compose ps
```

Expected: both `api` and `db` are `Up` (db healthy).

### B. API health check

```bash
curl http://localhost:8000/health
```

Expected response:

```json
{ "status": "ok" }
```

### C. API docs reachable

Open in browser:

- `http://localhost:8000/docs`

Expected: Swagger UI page loads successfully.

### D. Logs check (optional)

```bash
docker compose logs -f api
```

Expected: Uvicorn startup logs and no fatal import/runtime errors.

### E. Run self-tests

```bash
chmod +x run_tests.sh
./run_tests.sh
```

Expected: unit and API tests complete with final summary line.

## Notes

- The API reads `DATABASE_URL` from environment; default is container-friendly (`db` hostname).
- `JWT_SECRET` is mandatory; app fails fast on startup if missing.
- `FIELD_ENCRYPTION_KEY` is optional; when omitted the app derives field-encryption from `JWT_SECRET`.
- `ALLOW_INSECURE_LOCALHOST` defaults to `true` for local tooling; set it to `false` in production.
- In production behind a reverse proxy, set `X-Forwarded-Proto: https` so HTTPS enforcement can validate transport.
- The stack is self-contained in Docker Compose (zero private local dependency required for runtime).
