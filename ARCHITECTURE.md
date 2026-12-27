# Peace Maker — System Architecture (Single Source of Truth)

> **Status:** Draft awaiting approval (do not begin Ticket BE-01 until approved)  
> **Product:** Mobile-first responsive browser app (laptop + mobile) for neutral, empathetic, AI-mediated conflict resolution between friends, partners, family members, or colleagues.  
> **Budget Target:** \$0/month MVP

---

## 1. Tech Stack & Hosting (\$0/month MVP)

| Layer | Technology | Hosting / Tier | Notes |
| --- | --- | --- | --- |
| **Backend** | Python 3.11+ · FastAPI · SQLAlchemy (Async) · Alembic | Render (free web service tier) | Sleeps when idle; must handle cold starts gracefully and contain zero in-app schedulers. |
| **Database** | PostgreSQL (asyncpg driver) | Supabase or Neon (free tier) | Requires `gen_random_uuid()` (built into PostgreSQL 13+ or `pgcrypto`). |
| **Frontend** | React · Vite · Tailwind CSS (TypeScript) | Vercel (free tier) | Mobile-first responsive SPA for mobile + laptop; optional PWA manifest later. |
| **AI Layer** | Google Gemini API (free tier) or Groq API (free tier) | Hosted free-tier API | Strict JSON schema output validated with Pydantic before persistence. |
| **Scheduled Cleanup** | GitHub Actions cron or Supabase `pg_cron` | Free tier | Calls `POST /api/internal/cleanup` daily with `X-Cleanup-Secret`. |

---

## 2. Critical Engineering Constraints

Every backend and frontend ticket **MUST** enforce all 8 constraints below:

1. **No in-app cron timers / schedulers:**
   - Render's free tier sleeps when idle, so background timers inside FastAPI (`APScheduler`, `asyncio` sleep loops, Celery Beat) are prohibited.
   - Every read query on cases, submissions, rounds, reports, and closing notes **MUST** filter `WHERE expires_at IS NULL OR expires_at > NOW()` (checked against `cases.expires_at` directly or via join to `cases`).
   - OTP verification reads **MUST** filter `expires_at > NOW()` and `used = FALSE`.
   - Hard deletes happen **only** via `POST /api/internal/cleanup`, protected by an `X-Cleanup-Secret` header compared in constant time (`hmac.compare_digest`), designed to be called daily by GitHub Actions or Supabase `pg_cron`.

2. **Strict privacy isolation:**
   - `private_submissions.raw_story` (along with the author's private `core_emotion`, `conflict_style`, and `desired_outcome`) is strictly private to `author_id` and the backend AI mediation service.
   - It must **NEVER** be returned to the other party and **NEVER** exposed on any public or invite endpoint.
   - Use separate Pydantic response schemas for caller-owned submissions vs. shared/public payloads so accidental leakage cannot occur during serialization.

3. **Passwordless OTP Auth:**
   - Users authenticate via **email OR phone** (at least one required).
   - Store phones normalized in **E.164 format** (e.g., `+919876543210`) and emails lowercased/trimmed.
   - Never store plain OTP codes in the database—store `code_hash` only (e.g., salted SHA-256 or HMAC-SHA256 using an app secret).
   - OTPs are single-use (`used = TRUE` on verification) and short-lived (e.g., 10 minutes).
   - In dev mode (`ENV=development`), log OTP codes to the server console; in production, support free email OTP delivery (e.g., SMTP / Resend free tier) or configured delivery provider.

4. **WhatsApp Invite (Zero paid Meta API for MVP):**
   - Generate `https://wa.me/{phone}?text={encoded_message}` deep links pointing to `{FRONTEND_URL}/invite/{invite_token}` (strip the leading `+` inside the `wa.me` path segment per WhatsApp spec; fallback to `https://wa.me/?text={encoded_message}` if target phone is not entered).
   - Clicking the link opens a public browser preview card with:
     - `[Share My Side Privately]`
     - `[Not Now]`
     - `[What is Peace Maker?]` linking to `/about` explaining neutrality and privacy.

5. **Decline Flow (48-hour grace window):**
   - If the Target clicks `[Not Now]`, offer exactly two choices:
     - **"Not right now (I need some time)"** → `status = 'DECLINED_TEMPORARY'`
     - **"I don't want to continue at all"** → `status = 'DECLINED_PERMANENT'` (display a gentle, non-pushy note reminding them it is their choice, that one honest conversation can sometimes bring closure when someone puts in effort, and that the link remains open for 48 hours if they change their mind).
   - Set `expires_at = NOW() + INTERVAL '48 hours'` and return a gentle, grounding notification message for the Initiator:
     > `"They aren't ready to talk right now. You did your part—give them space and stay strong."`
   - Within the 48-hour window, the Target can reopen `/invite/{invite_token}` and join to resume the case.

6. **Retention Rule (Active Rounds vs. Closed Cases):**
   - While a case is active or continuing across rounds (`CREATED`, `A_SUBMITTED`, `INVITED`, `WAITING_FOR_B`, `B_SUBMITTED`, `ANALYZING`, `REPORT_READY`, `ROUND_2_IN_PROGRESS`, `WAITING_FOR_OTHER_CLOSE`): `expires_at = NULL` (keep track across the trial of rounds).
   - Once **BOTH** parties confirm closure (`CLOSED_RESOLVED`): set `closed_at = NOW()` and `expires_at = closed_at + INTERVAL '24 hours'`.
   - When declined (`DECLINED_TEMPORARY` or `DECLINED_PERMANENT`): set `expires_at = NOW() + INTERVAL '48 hours'`.

7. **Per-case unique hash:**
   - Every case gets its own unique `case_hash` (e.g., `PM-8F2K9X`) and cryptographically random `invite_token`.
   - Zero data leakage between different cases for the same user (including when using `POST /api/cases/{case_id}/new-case`, which never copies submissions, reports, or closing notes).

8. **AI Philosophy ("Peace Maker Constitution"):**
   - Neutral translator, **NOT** a courtroom judge. Distinguish **intent** from **impact**.
   - Never quote raw private complaints harshly.
   - Validate what each person did right before naming blind spots.
   - Separate what each person **can control** vs. **cannot control**.
   - Factor in any `upcoming_event_context` (e.g., an upcoming group trip).
   - Only flag `toxicity_flag` as `HIGH` for clear repeated harm, manipulation, or disrespect.
   - Always encourage talking in person for lasting clarity at closure.

---

## 3. Exact PostgreSQL Database Schema

Implement these exact 7 tables, columns, data types, defaults, and constraints via SQLAlchemy Async models and Alembic migrations:

### Table: `users`
- `id` `UUID` `PRIMARY KEY` `DEFAULT gen_random_uuid()`
- `name` `VARCHAR(100)` `NOT NULL`
- `email` `VARCHAR(255)` `UNIQUE` `NULL`
- `phone` `VARCHAR(20)` `UNIQUE` `NULL` (E.164 format)
- `gender` `VARCHAR(30)` `NULL`
- `created_at` `TIMESTAMPTZ` `DEFAULT NOW()`
- **CONSTRAINT** `check_contact_present` `CHECK (email IS NOT NULL OR phone IS NOT NULL)`

### Table: `otp_codes`
- `id` `UUID` `PRIMARY KEY` `DEFAULT gen_random_uuid()`
- `contact` `VARCHAR(255)` `NOT NULL` (email or normalized E.164 phone)
- `code_hash` `TEXT` `NOT NULL`
- `expires_at` `TIMESTAMPTZ` `NOT NULL`
- `used` `BOOLEAN` `DEFAULT FALSE`
- `created_at` `TIMESTAMPTZ` `DEFAULT NOW()`

### Table: `cases`
- `id` `UUID` `PRIMARY KEY` `DEFAULT gen_random_uuid()`
- `case_hash` `VARCHAR(16)` `UNIQUE` `NOT NULL` (short public case ID per pair/session, e.g., `PM-8F2K9X`)
- `title` `VARCHAR(150)` `NOT NULL`
- `relationship_type` `VARCHAR(50)` `NOT NULL` (`friend`, `partner`, `family`, `colleague`)
- `relationship_duration` `VARCHAR(50)` `NULL`
- `upcoming_event_context` `TEXT` `NULL`
- `initiator_id` `UUID` `NOT NULL` `REFERENCES users(id)`
- `target_id` `UUID` `NULL` `REFERENCES users(id)`
- `invite_token` `VARCHAR(64)` `UNIQUE` `NOT NULL`
- `invite_summary` `TEXT` `NULL` (safe, neutral summary for preview card)
- `status` `VARCHAR(40)` `NOT NULL` `DEFAULT 'CREATED'`
  - Valid values: `CREATED`, `A_SUBMITTED`, `INVITED`, `WAITING_FOR_B`, `B_SUBMITTED`, `ANALYZING`, `REPORT_READY`, `ROUND_2_IN_PROGRESS`, `WAITING_FOR_OTHER_CLOSE`, `CLOSED_RESOLVED`, `DECLINED_TEMPORARY`, `DECLINED_PERMANENT`
- `current_round` `INT` `NOT NULL` `DEFAULT 1`
- `a_ready_to_close` `BOOLEAN` `DEFAULT FALSE`
- `b_ready_to_close` `BOOLEAN` `DEFAULT FALSE`
- `decline_reason` `TEXT` `NULL`
- `created_at` `TIMESTAMPTZ` `DEFAULT NOW()`
- `closed_at` `TIMESTAMPTZ` `NULL`
- `expires_at` `TIMESTAMPTZ` `NULL` (`NULL` while active; `closed_at + 24h` when closed; `NOW() + 48h` when declined)

### Table: `rounds`
- `id` `UUID` `PRIMARY KEY` `DEFAULT gen_random_uuid()`
- `case_id` `UUID` `NOT NULL` `REFERENCES cases(id)` `ON DELETE CASCADE`
- `round_number` `INT` `NOT NULL`
- `status` `VARCHAR(30)` `DEFAULT 'COLLECTING'` (`COLLECTING`, `ANALYZING`, `COMPLETED`)
- `created_at` `TIMESTAMPTZ` `DEFAULT NOW()`
- **CONSTRAINT** `unique_case_round` `UNIQUE (case_id, round_number)`

### Table: `private_submissions`
- `id` `UUID` `PRIMARY KEY` `DEFAULT gen_random_uuid()`
- `round_id` `UUID` `NOT NULL` `REFERENCES rounds(id)` `ON DELETE CASCADE`
- `author_id` `UUID` `NOT NULL` `REFERENCES users(id)`
- `raw_story` `TEXT` `NOT NULL`
- `core_emotion` `VARCHAR(100)` `NULL`
- `conflict_style` `VARCHAR(100)` `NULL`
- `desired_outcome` `TEXT` `NULL`
- `submitted_at` `TIMESTAMPTZ` `DEFAULT NOW()`
- **CONSTRAINT** `unique_round_author` `UNIQUE (round_id, author_id)`

### Table: `reports`
- `id` `UUID` `PRIMARY KEY` `DEFAULT gen_random_uuid()`
- `round_id` `UUID` `UNIQUE` `NOT NULL` `REFERENCES rounds(id)` `ON DELETE CASCADE`
- `report_json` `JSONB` `NOT NULL`
- `toxicity_flag` `VARCHAR(20)` `DEFAULT 'LOW'` (`LOW`, `MODERATE`, `HIGH`)
- `created_at` `TIMESTAMPTZ` `DEFAULT NOW()`

### Table: `closing_notes`
- `id` `UUID` `PRIMARY KEY` `DEFAULT gen_random_uuid()`
- `case_id` `UUID` `NOT NULL` `REFERENCES cases(id)` `ON DELETE CASCADE`
- `author_id` `UUID` `NOT NULL` `REFERENCES users(id)`
- `message` `TEXT` `NOT NULL`
- `created_at` `TIMESTAMPTZ` `DEFAULT NOW()`

> **Recommended Non-Breaking Indexes:** `otp_codes(contact, expires_at)`, `cases(expires_at)`, `cases(initiator_id)`, `cases(target_id)`, and `closing_notes(case_id)`. Cascade deletions on `cases` automatically remove associated `rounds`, `private_submissions`, `reports`, and `closing_notes` during `POST /api/internal/cleanup`.

---

## 4. State Machine & Retention Rules

```mermaid
stateDiagram-v2
    [*] --> CREATED: POST /api/cases (Round 1, expires_at=NULL)
    CREATED --> A_SUBMITTED: Initiator saves Round 1 story
    A_SUBMITTED --> INVITED: Safe invite_summary generated
    INVITED --> WAITING_FOR_B: POST /api/invite/{token}/join
    INVITED --> DECLINED_TEMPORARY: Decline (temporary, expires_at=+48h)
    INVITED --> DECLINED_PERMANENT: Decline (permanent, expires_at=+48h)
    DECLINED_TEMPORARY --> WAITING_FOR_B: Target joins within 48h (expires_at=NULL)
    DECLINED_PERMANENT --> WAITING_FOR_B: Target joins within 48h (expires_at=NULL)
    WAITING_FOR_B --> B_SUBMITTED: Target submits Round 1 story
    B_SUBMITTED --> ANALYZING: Both parties submitted (BackgroundTasks AI)
    ANALYZING --> REPORT_READY: Report saved (round=COMPLETED)
    REPORT_READY --> ROUND_2_IN_PROGRESS: POST /request-round-2 (expires_at=NULL)
    ROUND_2_IN_PROGRESS --> ANALYZING: Both parties submit current round
    REPORT_READY --> WAITING_FOR_OTHER_CLOSE: One party ready-to-close
    WAITING_FOR_OTHER_CLOSE --> CLOSED_RESOLVED: Both ready-to-close (expires_at=closed_at+24h)
    WAITING_FOR_OTHER_CLOSE --> ROUND_2_IN_PROGRESS: POST /request-round-2 (reset flags, expires_at=NULL)
    DECLINED_TEMPORARY --> [*]: Cleanup after 48h
    DECLINED_PERMANENT --> [*]: Cleanup after 48h
    CLOSED_RESOLVED --> [*]: Cleanup after 24h
```

### Retention Summary
- **Active & Multi-Round Cases:** `expires_at = NULL`.
- **Declined Cases (`DECLINED_TEMPORARY` / `DECLINED_PERMANENT`):** `expires_at = NOW() + INTERVAL '48 hours'`. Resuming via `/join` within 48 hours clears `expires_at` back to `NULL` and clears `decline_reason`.
- **Closed Cases (`CLOSED_RESOLVED`):** `closed_at = NOW()`, `expires_at = closed_at + INTERVAL '24 hours'`.
- **Failure Safety During `ANALYZING`:** If the external AI provider times out or returns unparseable output after retry, log the structured error without raw user story content, mark a retryable failure state cleanly (e.g., revert round to `COLLECTING` or keep case retryable via re-trigger), and never leave a case permanently unrecoverable.

---

## 5. Core API Endpoints

All endpoints return JSON. Protected endpoints require `Authorization: Bearer <JWT>`. Every case-scoped query enforces `expires_at IS NULL OR expires_at > NOW()`.

### Auth
| Method & Path | Auth | Behavior |
| --- | --- | --- |
| `POST /api/auth/request-otp` | Public | Accepts `email` and/or `phone` (normalizes phone to E.164, email to lowercase). Generates CSPRNG 6-digit OTP, stores only `code_hash` in `otp_codes` with expiry, logs to console in dev or sends via configured free email delivery. |
| `POST /api/auth/verify-otp` | Public | Verifies `code` against latest unused non-expired `code_hash` (constant-time compare), marks `used = TRUE`, upserts `users` row (requiring `name` on first signup; optional `gender`), returns JWT + user profile. |
| `GET /api/me` | JWT | Returns authenticated user profile (`id`, `name`, `email`, `phone`, `gender`, `created_at`). |

### Case Creation, Invite & Decline
| Method & Path | Auth | Behavior |
| --- | --- | --- |
| `POST /api/cases` | JWT | Creates a case with unique `case_hash` (e.g., `PM-8F2K9X`), unique `invite_token`, `status = 'CREATED'`, `current_round = 1`, `expires_at = NULL`, and creates Round 1 (`COLLECTING`). Also supports returning a `wa.me` deep link template once invite summary is ready. |
| `GET /api/me/cases` | JWT | Lists all cases where caller is `initiator_id` OR `target_id` AND `expires_at IS NULL OR expires_at > NOW()`. Never returns `raw_story`. Includes grounding notification text for declined cases where caller is initiator. |
| `GET /api/cases/{case_id}` | JWT (Participant) | Verifies caller is `initiator_id` or `target_id` and case is not expired. Returns case metadata, rounds, reports, closing notes, `a_ready_to_close`/`b_ready_to_close`, initiator grounding message if declined, and **ONLY the caller's own `private_submission`** (never the other party's). |
| `POST /api/cases/{case_id}/submissions` | JWT (Participant) | Saves caller's private POV (`raw_story`, `core_emotion`, `conflict_style`, `desired_outcome`) for `current_round` (enforcing `unique_round_author`). On Round 1 by initiator, transitions `CREATED → A_SUBMITTED`, generates safe neutral `invite_summary`, and transitions to `INVITED` (returning invite URL + `wa.me` deep link). On Round 1 by target, transitions to `B_SUBMITTED`. Whenever **both** parties have submitted for `current_round`, sets round & case to `ANALYZING` and triggers FastAPI `BackgroundTasks` AI mediation. |
| `GET /api/invite/{invite_token}` | Public | Public preview for non-expired cases only (`expires_at IS NULL OR expires_at > NOW()`). Returns `case_hash`, `initiator_name`, `invite_summary`, `relationship_type`, `status`, `expires_at`, `can_resume`, and `about_url: "/about"` ("What is Peace Maker?"). **NEVER** returns `raw_story`, `core_emotion`, `conflict_style`, `desired_outcome`, email, or phone. |
| `POST /api/invite/{invite_token}/join` | JWT | Attaches `target_id = current_user.id` (blocks initiator from joining own case and blocks a third party if a different `target_id` is already bound). Allows resuming within 48h if status is `DECLINED_TEMPORARY` or `DECLINED_PERMANENT` (clears `decline_reason`, sets `expires_at = NULL`). Transitions to `WAITING_FOR_B`. |
| `POST /api/invite/{invite_token}/decline` | Public / Optional JWT | Accepts `decline_type` (`temporary` \| `permanent`) and optional `decline_reason`. Sets status to `DECLINED_TEMPORARY` or `DECLINED_PERMANENT` and `expires_at = NOW() + INTERVAL '48 hours'`. Returns gentle target-facing confirmation message (non-pushy 48h reminder for `permanent`) and stores/exposes the grounding message for the Initiator: `"They aren't ready to talk right now. You did your part—give them space and stay strong."` |

### Stage 2: Rounds, Handshake & Cleanup
| Method & Path | Auth | Behavior |
| --- | --- | --- |
| `POST /api/cases/{case_id}/request-round-2` | JWT (Participant) | Increments `current_round` (Round 2, 3, ...), creates next `rounds` row (`COLLECTING`), resets `a_ready_to_close = FALSE`, `b_ready_to_close = FALSE`, sets `closed_at = NULL` and `expires_at = NULL`, sets `status = 'ROUND_2_IN_PROGRESS'`. |
| `POST /api/cases/{case_id}/ready-to-close` | JWT (Participant) | Optionally saves `closing_note` in `closing_notes`. Flips caller's flag (`a_ready_to_close` for initiator, `b_ready_to_close` for target). If only one flag is true → `status = 'WAITING_FOR_OTHER_CLOSE'`, `expires_at = NULL`. If both flags are true → `status = 'CLOSED_RESOLVED'`, `closed_at = NOW()`, `expires_at = closed_at + INTERVAL '24 hours'`. |
| `POST /api/cases/{case_id}/new-case` | JWT (Participant) | Creates a fresh case with a **new** `case_hash`, **new** `invite_token`, new Round 1 (`COLLECTING`), `expires_at = NULL`, carrying zero submissions, reports, or closing notes from the prior case. |
| `POST /api/internal/cleanup` | `X-Cleanup-Secret` | Constant-time header check against `CLEANUP_SECRET`. Hard-deletes rows in `cases` where `expires_at IS NOT NULL AND expires_at <= NOW()` (cascading to `rounds`, `private_submissions`, `reports`, `closing_notes`) and `otp_codes` where `expires_at <= NOW()`. Returns deletion counts JSON. |

### Health Check
| Method & Path | Auth | Behavior |
| --- | --- | --- |
| `GET /api/health` | Public | Lightweight liveness endpoint for Render wake-up checks. |

---

## 6. AI Report JSON Schema (Round 1 & Subsequent Rounds)

The AI mediation service (`app/services/mediator_ai.py`) must instruct Gemini / Groq to emit strict JSON conforming to this exact schema and validate it with Pydantic:

```json
{
  "core_bridge": "string",
  "what_each_did_right": {
    "initiator": "string",
    "target": "string"
  },
  "blind_spots": {
    "initiator": "string",
    "target": "string"
  },
  "controllables_vs_uncontrollables": {
    "initiator_can_control": "string",
    "initiator_cannot_control": "string",
    "target_can_control": "string",
    "target_cannot_control": "string"
  },
  "suggested_reset_steps": ["string"],
  "toxicity_flag": "LOW",
  "toxicity_note": null,
  "closing_encouragement": "string"
}
```

### Field Constraints
- `toxicity_flag`: enum `"LOW" | "MODERATE" | "HIGH"` (mapped to `reports.toxicity_flag`).
- `toxicity_note`: `string | null` (required non-empty calm safety note when `HIGH`; otherwise `null` or brief neutral note).
- `suggested_reset_steps`: non-empty list of concrete, actionable, compassionate next steps factoring in `upcoming_event_context` when provided.
- `closing_encouragement`: always encourages speaking in person (or a calm direct conversation) for lasting clarity.
- **Privacy rule for prompts:** Never copy harsh verbatim quotes from `raw_story` into `invite_summary` or the shared `report_json`.
- **Multi-round context (Round 2+):** Pass prior round `report_json` summaries alongside the current round's private submissions so the mediator tracks progress neutrally across rounds without re-exposing prior `raw_story` complaints verbatim.

---

## 7. Repository & Backend Folder Structure

```text
peace-maker/
├── ARCHITECTURE.md
├── TICKETS.md
├── render.yaml                       # Render free-tier web service blueprint
├── .github/
│   └── workflows/
│       └── cleanup.yml               # Daily scheduled POST /api/internal/cleanup
├── backend/
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/
│   │       └── 0001_initial_schema.py
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py                   # FastAPI app, CORS, router mounting, /api/health
│   │   ├── config.py                 # Pydantic Settings (DB URL, JWT, AI keys, CLEANUP_SECRET)
│   │   ├── database.py               # Async SQLAlchemy engine, session maker, get_db dependency
│   │   ├── models.py                 # Exact 7 SQLAlchemy ORM tables + constraints
│   │   ├── schemas.py                # Request/response Pydantic schemas + AI Report schema
│   │   ├── auth.py                   # OTP hashing, E.164 helpers, JWT encode/decode, get_current_user
│   │   ├── services/
│   │   │   ├── __init__.py
│   │   │   └── mediator_ai.py        # Gemini/Groq JSON-schema AI client + Peace Maker Constitution
│   │   └── routers/
│   │       ├── __init__.py
│   │       ├── auth.py               # /api/auth/request-otp, /verify-otp, /api/me
│   │       ├── cases.py              # /api/cases, /api/me/cases, submissions, round-2, close, new-case
│   │       ├── invites.py            # /api/invite/{token}, /join, /decline
│   │       └── internal.py           # /api/internal/cleanup (X-Cleanup-Secret)
│   ├── tests/
│   │   ├── conftest.py
│   │   ├── test_auth.py
│   │   ├── test_privacy_isolation.py
│   │   ├── test_state_machine.py
│   │   └── test_cleanup_and_expiry.py
│   ├── requirements.txt
│   └── .env.example
└── frontend/
    ├── vercel.json                   # SPA rewrite rules
    ├── index.html
    ├── package.json
    ├── vite.config.ts
    ├── tailwind.config.ts
    └── src/
        ├── main.tsx
        ├── App.tsx                   # Routes: /, /about, /auth, /dashboard, /cases/new, /cases/:caseId, /invite/:inviteToken
        ├── api/client.ts             # Typed fetch wrapper with JWT + cold-start retry UX
        ├── context/AuthContext.tsx
        ├── components/               # Layout, StatusBadge, ReportCard, PrivacyNotice, Modal
        └── pages/                    # Landing, About, Auth, Dashboard, NewCase, CaseDetail, InvitePreview
```
