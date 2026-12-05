# Code Review — AI Knowledge Base Backend

**Scope:** Read-only senior engineering review of `backend/` (FastAPI, SQLAlchemy 2.0 async, PostgreSQL/Alembic, Celery/Redis, AWS S3, PyMuPDF, Qdrant).  
**Note:** `Horbax-Project/` in the parent workspace is a separate Node/Next.js repository and is outside this service.

---

## 1. Executive Summary

The codebase has clean separation of concerns across routes, services, Pydantic schemas, and SQLAlchemy models, along with strong upload validation (`app/documents/validator.py`) and layout-aware PDF text extraction (`app/documents/processing/pdf_extractor.py`).

However, the application is **not currently deployable or functional end-to-end** due to:
1. A critical indentation bug in `upload_document` that unconditionally marks every uploaded document as `FAILED`.
2. An incomplete Alembic migration history that cannot initialize a fresh database.
3. Missing runtime dependencies (`boto3`, `celery`, `redis`) in `requirements.txt` and missing required AWS keys in `.env.example`.
4. An unfinished document processing worker pipeline (`Stage 2` / `Stage 3` are `TODO`s, leaving documents stuck in `PROCESSING`).
5. Zero automated tests.

---
## 2. Critical Issues (P0 — Fix First)

### 2.1 Unconditional `FAILED` status overwrite on upload
- **File:** `app/documents/service.py` (`upload_document`, lines 258–302)
- **Problem:**
  - Lines 275–290 (`document.status = DocumentStatus.FAILED`, `document.processing_error = ...`, `await db.commit()`) are **not indented inside `except Exception as exc:`** (lines 270–274).
  - Every successful upload queues `process_document.delay(...)` and immediately falls through to overwrite the DB row to `FAILED`, creating a race condition with the Celery worker.
  - Lines 292–298 (`raise HTTPException(...) from exc`) are indented inside `except Exception as db_exc:` directly after `raise HTTPException(...) from db_exc`, making them unreachable dead code (and `exc` is out of scope once the first `except` block exits).
  - If `process_document.delay` fails, the S3 object uploaded earlier is not cleaned up (unlike the DB `IntegrityError` branch, which calls `_cleanup_s3_object`).
- **Fix:** Indent the failure status update, DB commit, and 503 exception inside `except Exception as exc:`, clean up the S3 object (or leave a recoverable state intentionally), and remove the dead lines and stale `TODO` at lines 304–306.

### 2.2 Broken Alembic migration history
- **Files:**
  - `alembic/versions/a1f2dfd951bb_create_core_tables.py`
  - `alembic/versions/7f07f5d2a663_add_company_active_status.py`
  - `alembic/versions/37e18e05dbf6_update_document_duplicate_index.py`
- **Problem:** The initial migration (`down_revision = None`) only creates `conversations`, `messages`, and `ix_invitations_company_status`. Tables `companies`, `users`, `invitations`, and `documents` are never created in any migration, even though later migrations alter them. Running `alembic upgrade head` on an empty database fails immediately.
- **Fix:** Create a clean baseline migration (or reset migrations before production) from `Base.metadata` that creates all tables, constraints, and indexes in dependency order.

### 2.3 Incomplete ingestion pipeline (`PROCESSING` forever)
- **Files:** `app/workers/tasks.py` (lines 162–190), `app/documents/processing/structure_analyzer.py` (empty, 0 bytes)
- **Problem:** `_process_document_async` transitions the document to `PROCESSING`, extracts text blocks via `extract_pdf`, saves `page_count`, and returns `{"status": "EXTRACTED", ...}`. Chunking, embeddings, Qdrant upsert, and setting `DocumentStatus.READY` + `chunk_count` are still `# TODO`s, so uploaded documents never become `READY`.

### 2.4 Dependency and environment drift
- **Files:** `requirements.txt`, `.env.example`, `app/core/config.py`
- **Problem:**
  - `requirements.txt` omits `boto3`, `celery`, and `redis` (even though `boto3==1.43.125`, `celery==5.7.0`, and `redis==8.2.0` are installed in `.venv` and imported by the app). Installing from `requirements.txt` in a fresh container/venv fails with `ModuleNotFoundError`.
  - `config.py` requires `AWS_S3_BUCKET: str`, which is missing from `.env.example`.
  - `.env.example` sets `JWT_SECRET_KEY=CHANGE_ME_GENERATE_A_REAL_SECRET` (32 chars), which silently bypasses `_secret_must_not_be_placeholder` in `config.py` (`len(v) < 32` and `weak` set check).

---

## 3. High-Priority Bugs & Reliability Risks (P1)

1. **Case-sensitive email lookup in `login()`** — `app/auth/service.py` (line 38)
   - `signup()` stores `data.email.lower()` (enforced by `ck_users_email_lowercase`), and `InvitationCreateRequest` normalizes email, but `login()` queries `User.email == email` without `.strip().lower()`. Mixed-case logins fail with `401`.
2. **Unhandled `IntegrityError` race in `signup()`** — `app/auth/service.py` (lines 84–111)
   - Concurrent signups with the same email can pass the `SELECT` check and collide on `await db.commit()`, raising an unhandled 500 instead of 409 Conflict (unlike `invitations/service.py`).
3. **`delete_document()` fails if Qdrant is unreachable or collection is missing** — `app/documents/service.py` (lines 469–499)
   - Deletes from S3 first, then creates an `AsyncQdrantClient` and calls `qdrant.delete(collection_name="documents", ...)` with no exception handling. Before Qdrant indexing is implemented (or if Qdrant is down), this raises 500 *after* deleting the S3 file, leaving the row stuck in `DELETING`.
4. **CORS disabled and misreferenced** — `app/main.py` (lines 8, 33–39)
   - `CORSMiddleware` is commented out, and the commented snippet references `Settings.CORS_ORIGINS` (the class) rather than the `settings` instance.
5. **Qdrant visibility sync gap** — `app/documents/service.py` (lines 424–426)
   - `update_visibility()` updates PostgreSQL only. Once Qdrant is wired up, changing `ALL_MEMBERS` to `ADMINS_ONLY` must also update Qdrant point payloads or members can retrieve restricted chunks.
6. **Document quota includes `FAILED` and `DELETING` rows** — `app/documents/service.py` (lines 173–182)
   - `MAX_DOCUMENTS_PER_COMPANY` counts all rows regardless of status.
7. **Worker resource & platform concerns** — `app/workers/tasks.py`, `app/workers/db.py`, `app/workers/celery_app.py`
   - `S3Storage()` is instantiated per task execution instead of reusing a worker-scoped instance.
   - `close_worker_db()` in `app/workers/db.py` is never hooked up to Celery's `worker_process_shutdown` signal.
   - `task_soft_time_limit` (`SoftTimeLimitExceeded`) relies on `SIGUSR1` and is not supported natively on Windows under `--pool=solo` / `threads` (relevant for local dev on Windows vs Linux prod).

---

## 4. Security & Auth Review

### Strengths
- **Password hashing:** Argon2 via `asyncio.to_thread` (`app/core/security.py`), with transparent rehash-on-login (`needs_rehash`).
- **Invitation tokens:** `secrets.token_urlsafe(32)` stored as SHA-256 hex digest (`app/invitations/service.py`), never raw in DB.
- **Tenant & status isolation:** Queries scope by `company_id`, visibility filters exclude `ADMINS_ONLY` for members and hide `DELETING` rows, and `get_current_user` re-validates `user.is_active` and `user.company.is_active` against the DB on every request (`app/core/dependencies.py`).
- **Upload validation:** Streaming 1 MiB chunk reads, 20 MiB hard cap, `%PDF-` signature check, path traversal stripping, and Unicode `Cc`/`Cf`/`Zl`/`Zp` filtering (`app/documents/validator.py`).

### Gaps
- **Raw invitation token in API response:** `InvitationCreateResponse` (`app/schemas/invitation.py`) returns `invitation_token` directly; acceptable for dev, must be replaced with email delivery before production.
- **No token revocation on password/role changes:** JWTs remain valid for `ACCESS_TOKEN_EXPIRE_MINUTES` (30m) if a user changes/resets their password or has their role downgraded.
- **No forgot-password / password-reset flow:** Auth currently only exposes `/signup`, `/login`, and `/me`.
- **No rate limiting:** Auth and public invitation endpoints (`/login`, `/signup`, `/invitations/preview`, `/invitations/accept`) have no brute-force / rate-limit protection.
- **Database URL normalization:** `_make_async_url` (`app/core/database.py`) handles `postgresql://` but not `postgres://`.

---

## 5. Code Hygiene & Tooling

- **Unused / stray files & imports:**
  - `app/router.py` is an unused partial draft of `pdf_extractor.py`, not an API router.
  - Stray imports: `from pymupdf.extra import Document_extend_toc_items` and `from fastapi.openapi.utils import status_code_ranges` in `app/documents/service.py` (lines 3–4); `from sqlalchemy.orm.query import RowReturningQuery` in `app/documents/routes.py` (line 2).
  - Empty `app/api/` directory.
  - Typo compatibility alias `DocumentToolarge = DocumentTooLarge` in `app/documents/validator.py` (line 39).
  - `backend/README.md` contains only two repeated title lines.
- **Formatting:** `app/documents/routes.py` has inconsistent indentation (1-space/2-space/4-space). Adopting `ruff` (`ruff check` + `ruff format`) will prevent both formatting drift and indentation bugs like the one in `documents/service.py`.
- **Automated tests:** None exist (`backend/app/scriptsdemo/test_s3_storage.py` is a manual S3 smoke script).

---

## 6. Recommended Remediation Checklist

- [ ] Fix indentation + S3 cleanup on enqueue failure in `app/documents/service.py` (`upload_document`).
- [ ] Rebuild Alembic migrations so `alembic upgrade head` works on a fresh DB.
- [ ] Update `requirements.txt` (include `boto3`, `celery`, `redis`; split dev/runtime deps) and `.env.example` (add `AWS_REGION`, `AWS_S3_BUCKET`, `AWS_PROFILE`; tighten weak secret check).
- [ ] Normalize email in `login()` and handle `IntegrityError` in `signup()` (`app/auth/service.py`).
- [ ] Enable `CORSMiddleware` using `settings.CORS_ORIGINS` (`app/main.py`).
- [ ] Guard Qdrant calls in `delete_document()` and implement Stage 2/3 in `structure_analyzer.py` + `app/workers/tasks.py`.
- [ ] Remove stray imports, `app/router.py`, and empty `app/api/`.
- [ ] Add `ruff` and a `pytest` suite covering auth, tenant isolation, visibility, upload validation, and worker state transitions.
