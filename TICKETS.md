# Peace Maker — Delivery Tickets

> **Source of Truth:** [ARCHITECTURE.md](./ARCHITECTURE.md)  
> **Rule:** Each ticket is designed as **one atomic, single-PR change**, ordered strictly by dependency. Every ticket MUST respect all 8 Critical Engineering Constraints in `ARCHITECTURE.md` (no in-app schedulers, `expires_at` filtering, strict `raw_story` isolation, hashed OTP + E.164 normalization, `wa.me` invites, 48h decline grace, retention rules, per-case unique hash, and the Peace Maker Constitution).

---

## Dependency Overview

```text
Backend:  BE-01 → BE-02 → BE-03 → BE-04 → BE-05 ──────────────────────┐
                                      └──→ BE-06 ──┐                  │
                                                   ↓                  ↓
                          BE-07 → BE-08 → BE-09 → BE-10 → BE-11 → BE-12 → BE-13 → BE-14

Frontend: FE-01 → FE-02 → FE-03 (can start after FE-01)
                     └──→ FE-04 → FE-05 → FE-06 → FE-07 → FE-08
```

---

## Backend Tickets (`BE-01` – `BE-14`)

### BE-01 — Backend Scaffold, Configuration & Async Database Session
- **Depends on:** None
- **Goal:** Stand up the minimal FastAPI skeleton, typed environment configuration, and async SQLAlchemy database session management with zero in-app schedulers or background cron loops.
- **Files Touched:**
  - `backend/app/__init__.py`
  - `backend/app/main.py`
  - `backend/app/config.py`
  - `backend/app/database.py`
  - `backend/requirements.txt`
  - `backend/.env.example`
- **Acceptance Criteria:**
  - `config.py` loads `DATABASE_URL`, `JWT_SECRET`, `JWT_ALGORITHM`, `JWT_EXPIRE_MINUTES`, `OTP_SECRET`, `OTP_EXPIRE_MINUTES`, `CLEANUP_SECRET`, `AI_PROVIDER` (`gemini` | `groq`), `GEMINI_API_KEY`, `GROQ_API_KEY`, `FRONTEND_URL`, `CORS_ORIGINS`, `ENV`, and optional SMTP/email settings via `pydantic-settings`.
  - `database.py` configures an async SQLAlchemy engine (`asyncpg`), `async_sessionmaker`, declarative `Base`, and `get_db()` dependency.
  - `main.py` initializes FastAPI with CORS configured from `CORS_ORIGINS`, exposes `GET /api/health` returning `{"status": "ok"}`, and registers **zero** in-app cron/timer/scheduler libraries.
  - `backend/.env.example` documents every required variable with safe placeholder values.

### BE-02 — SQLAlchemy Models & Initial Alembic Migration
- **Depends on:** BE-01
- **Goal:** Implement all 7 exact PostgreSQL tables, columns, data types, defaults, and constraints specified in `ARCHITECTURE.md`, plus the initial async Alembic migration.
- **Files Touched:**
  - `backend/app/models.py`
  - `backend/alembic.ini`
  - `backend/alembic/env.py`
  - `backend/alembic/versions/0001_initial_schema.py`
- **Acceptance Criteria:**
  - `models.py` defines `users`, `otp_codes`, `cases`, `rounds`, `private_submissions`, `reports`, and `closing_notes` with exact column names, types, nullability, and defaults from `ARCHITECTURE.md`.
  - Constraints implemented verbatim: `check_contact_present` on `users`, `unique_case_round` on `rounds`, `unique_round_author` on `private_submissions`, unique constraints on `users.email`, `users.phone`, `cases.case_hash`, `cases.invite_token`, and `reports.round_id`.
  - Foreign keys enforce `ON DELETE CASCADE` on `rounds.case_id`, `private_submissions.round_id`, `reports.round_id`, and `closing_notes.case_id`.
  - Non-breaking indexes added on `otp_codes(contact, expires_at)`, `cases(expires_at)`, `cases(initiator_id)`, `cases(target_id)`, and `closing_notes(case_id)`.
  - `alembic upgrade head` and `alembic downgrade base` succeed cleanly against PostgreSQL.

### BE-03 — Pydantic Schemas, Enums & Normalization Helpers
- **Depends on:** BE-02
- **Goal:** Define strict request/response Pydantic schemas, valid state/relationship enums, E.164 phone/email normalization utilities, and the strict AI Report schema—physically separating private caller payloads from shared/public payloads.
- **Files Touched:**
  - `backend/app/schemas.py`
- **Acceptance Criteria:**
  - Enums cover all 12 `cases.status` values, 3 `rounds.status` values, 4 `relationship_type` values (`friend`, `partner`, `family`, `colleague`), `decline_type` (`temporary` | `permanent`), and `toxicity_flag` (`LOW` | `MODERATE` | `HIGH`).
  - Phone normalization validates and outputs E.164 format (e.g., `+919876543210`); email normalization trims and lowercases; auth request schemas reject requests where both `email` and `phone` are missing.
  - `AIReportSchema` matches the exact JSON schema in `ARCHITECTURE.md` (`core_bridge`, `what_each_did_right`, `blind_spots`, `controllables_vs_uncontrollables`, `suggested_reset_steps`, `toxicity_flag`, `toxicity_note`, `closing_encouragement`).
  - `InvitePreviewResponse` and `CaseSummaryResponse` contain **no** `raw_story`, `core_emotion`, `conflict_style`, or `desired_outcome` fields.
  - `CaseDetailResponse` allows only a single `my_submission: PrivateSubmissionResponse | None` field (never a list of both parties' submissions).

### BE-04 — Auth Utilities (OTP Hashing, Delivery Hook & JWT)
- **Depends on:** BE-03
- **Goal:** Implement cryptographically secure OTP generation, `code_hash` hashing/verification (never plaintext), dev console / free email OTP delivery hook, JWT creation/verification, and `get_current_user` dependency.
- **Files Touched:**
  - `backend/app/auth.py`
- **Acceptance Criteria:**
  - OTPs are generated using `secrets` (6 digits) and hashed via HMAC-SHA256 keyed with `OTP_SECRET` (or salted SHA-256); plain OTPs are never written to DB or returned in API responses.
  - Verification uses `hmac.compare_digest`.
  - In `ENV=development`, OTP delivery logs the code cleanly to server stdout; when email SMTP/API settings are provided, sends email OTP cleanly without failing local dev setup.
  - `create_access_token()` and `decode_access_token()` sign and verify JWTs containing `sub` (`user.id`).
  - `get_current_user()` rejects missing, invalid, or expired tokens with HTTP `401` and returns the corresponding `User` row.

### BE-05 — Passwordless OTP Auth Router
- **Depends on:** BE-04
- **Goal:** Build the passwordless OTP authentication endpoints supporting email or E.164 phone login and profile lookup.
- **Files Touched:**
  - `backend/app/routers/__init__.py`
  - `backend/app/routers/auth.py`
  - `backend/app/main.py`
- **Acceptance Criteria:**
  - `POST /api/auth/request-otp` normalizes email or E.164 phone, stores only `code_hash` with `expires_at = NOW() + OTP_EXPIRE_MINUTES` in `otp_codes`, invokes the delivery hook, and returns a generic success message.
  - `POST /api/auth/verify-otp` queries `otp_codes` filtering `contact`, `used = FALSE`, and `expires_at > NOW()`, verifies `code_hash` in constant time, marks `used = TRUE`, looks up or creates the `users` row (enforcing `name` on first-time signup and optional `gender`), and returns `{access_token, token_type, user}`.
  - `GET /api/me` requires JWT and returns the authenticated user's profile.
  - Re-using an already-used or expired OTP returns HTTP `400`/`401` with a clear error message.

### BE-06 — Peace Maker AI Mediator Service
- **Depends on:** BE-03
- **Goal:** Build the pluggable AI mediation service (Gemini free tier or Groq free tier) implementing the "Peace Maker Constitution" with strict Pydantic-validated JSON output for both neutral invite summaries and round mediation reports.
- **Files Touched:**
  - `backend/app/services/__init__.py`
  - `backend/app/services/mediator_ai.py`
- **Acceptance Criteria:**
  - Supports `AI_PROVIDER=gemini` and `AI_PROVIDER=groq` using structured JSON output mode.
  - System prompt embeds every clause of the Peace Maker Constitution: neutral translator (not judge), intent vs. impact, no harsh verbatim quoting of raw complaints, validate what each did right before naming blind spots, controllables vs. uncontrollables, incorporate `upcoming_event_context`, reserve `HIGH` toxicity for clear repeated harm/manipulation/disrespect, and encourage in-person closure.
  - `generate_invite_summary()` produces a calm, safe, neutral preview string from initiator's Round 1 story and relationship context without leaking raw accusations.
  - `generate_mediation_report()` validates AI output against `AIReportSchema` (with a single repair/retry attempt on malformed JSON), supports Round 2+ by passing prior round report summaries (never raw complaints verbatim), and falls back cleanly on provider errors without logging `raw_story`.

### BE-07 — Case Creation & Active Case Listing Endpoints
- **Depends on:** BE-05
- **Goal:** Enable authenticated users to create isolated cases with unique `case_hash` + `invite_token` + Round 1, generate `wa.me` deep links, and list their non-expired cases.
- **Files Touched:**
  - `backend/app/routers/cases.py`
  - `backend/app/main.py`
- **Acceptance Criteria:**
  - `POST /api/cases` creates a case with a unique `case_hash` (format `PM-XXXXXX`, retried on rare collision), cryptographically random `invite_token`, `status = 'CREATED'`, `current_round = 1`, `expires_at = NULL`, and Round 1 (`status = 'COLLECTING'`).
  - Includes a helper building `https://wa.me/{digits_only_phone}?text={url_encoded_message}` pointing to `{FRONTEND_URL}/invite/{invite_token}` (or `https://wa.me/?text=...` if phone is omitted) with zero paid Meta API calls.
  - `GET /api/me/cases` returns cases where caller is `initiator_id` OR `target_id` AND `expires_at IS NULL OR expires_at > NOW()`, ordered by most recent first.
  - Declined cases returned to the initiator include the gentle grounding message: `"They aren't ready to talk right now. You did your part—give them space and stay strong."`
  - Zero `raw_story` or other-party private submission fields appear in list responses.

### BE-08 — Case Detail Endpoint with Strict Privacy Isolation
- **Depends on:** BE-07
- **Goal:** Implement `GET /api/cases/{case_id}` returning complete shared case state, reports, closing notes, and strictly only the caller's own `private_submission`.
- **Files Touched:**
  - `backend/app/routers/cases.py`
- **Acceptance Criteria:**
  - Returns HTTP `404` if the case does not exist OR `expires_at IS NOT NULL AND expires_at <= NOW()`.
  - Returns HTTP `403` if the authenticated user is neither `initiator_id` nor `target_id`.
  - Returns case metadata, `rounds` (with submission completion booleans `initiator_submitted` / `target_submitted` only—never other party's text), `reports` (parsed `report_json` + `toxicity_flag`), `closing_notes`, `a_ready_to_close`/`b_ready_to_close`, caller role (`initiator` | `target`), initiator grounding notice if declined, and `my_submission` filtered explicitly by `author_id == current_user.id`.
  - Verified that the other party's `raw_story`, `core_emotion`, `conflict_style`, and `desired_outcome` are never queried into the response or serialized.

### BE-09 — Private Submissions & Background AI Mediation Trigger
- **Depends on:** BE-06, BE-08
- **Goal:** Allow participants to submit their private POV for the active round, generate the safe `invite_summary` on Round 1 initiator submission, and trigger FastAPI `BackgroundTasks` AI mediation once both sides submit.
- **Files Touched:**
  - `backend/app/routers/cases.py`
- **Acceptance Criteria:**
  - `POST /api/cases/{case_id}/submissions` enforces participant membership, non-expired case filter, active collecting round, and `unique_round_author` (returning HTTP `409` on duplicate submission for the same round).
  - On Round 1 submission by initiator: transitions `CREATED → A_SUBMITTED`, calls `mediator_ai.generate_invite_summary()`, saves `invite_summary`, transitions to `INVITED`, and returns the invite URL + `wa.me` share link.
  - On Round 1 submission by target: transitions `WAITING_FOR_B → B_SUBMITTED`.
  - Whenever **both** initiator and target have submitted for `current_round`, transitions round and case to `ANALYZING` and schedules FastAPI `BackgroundTasks` to run AI mediation using a **fresh** async DB session (never reusing the request-scoped session).
  - When background mediation succeeds, saves `reports` row (`report_json` + `toxicity_flag`), sets round `status = 'COMPLETED'`, and sets case `status = 'REPORT_READY'`.
  - When background mediation fails after retry, logs error without sensitive text and reverts status safely so it is not stuck permanently in `ANALYZING`.

### BE-10 — Public Invite Preview Endpoint
- **Depends on:** BE-09
- **Goal:** Expose the unauthenticated invite preview endpoint powering the browser landing card from WhatsApp deep links without leaking private data.
- **Files Touched:**
  - `backend/app/routers/__init__.py`
  - `backend/app/routers/invites.py`
  - `backend/app/main.py`
- **Acceptance Criteria:**
  - `GET /api/invite/{invite_token}` filters `expires_at IS NULL OR expires_at > NOW()` and returns HTTP `404` for unknown or expired tokens.
  - Response includes only `case_hash`, `initiator_name`, `invite_summary`, `relationship_type`, `status`, `expires_at`, `can_join` / `can_resume`, and `about_url: "/about"`.
  - Response **never** exposes `raw_story`, `core_emotion`, `conflict_style`, `desired_outcome`, initiator email, or initiator phone.

### BE-11 — Invite Join & Decline Flow (48-Hour Grace Window)
- **Depends on:** BE-10
- **Goal:** Implement target joining (including resuming within the 48-hour decline grace window) and the two-option gentle decline flow.
- **Files Touched:**
  - `backend/app/routers/invites.py`
- **Acceptance Criteria:**
  - `POST /api/invite/{invite_token}/join` requires JWT, checks `expires_at IS NULL OR expires_at > NOW()`, blocks initiator from joining own case (HTTP `400`), and blocks a third user if a different `target_id` is already assigned (HTTP `403`).
  - Joining from `INVITED`, `DECLINED_TEMPORARY`, or `DECLINED_PERMANENT` (within 48h) attaches `target_id`, clears `decline_reason`, resets `expires_at = NULL`, and transitions status to `WAITING_FOR_B`.
  - `POST /api/invite/{invite_token}/decline` accepts `decline_type` (`temporary` | `permanent`) and optional `decline_reason`, sets status to `DECLINED_TEMPORARY` or `DECLINED_PERMANENT`, and sets `expires_at = NOW() + INTERVAL '48 hours'`.
  - Response returns `status`, `expires_at`, a gentle target-facing message (for `permanent`: non-pushy note reminding them it is their choice, one honest conversation can bring closure when someone puts in effort, and the link stays open 48h if they change their mind), and the exact initiator grounding copy: `"They aren't ready to talk right now. You did your part—give them space and stay strong."`

### BE-12 — Round 2 Continuation & Mutual Closure Handshake
- **Depends on:** BE-09, BE-11
- **Goal:** Implement multi-round continuation (keeping `expires_at = NULL`) and the two-party mutual closure handshake with optional closing notes and 24-hour post-closure retention.
- **Files Touched:**
  - `backend/app/routers/cases.py`
- **Acceptance Criteria:**
  - `POST /api/cases/{case_id}/request-round-2` verifies participant & non-expired case in `REPORT_READY` or `WAITING_FOR_OTHER_CLOSE`, increments `current_round`, inserts a new `rounds` row (`COLLECTING`), resets `a_ready_to_close = FALSE` and `b_ready_to_close = FALSE`, sets `closed_at = NULL`, sets `expires_at = NULL`, and sets `status = 'ROUND_2_IN_PROGRESS'`.
  - `POST /api/cases/{case_id}/ready-to-close` verifies participant & non-expired case, optionally inserts a `closing_notes` row (when non-empty `message` supplied), and sets only the caller's flag (`a_ready_to_close` for initiator, `b_ready_to_close` for target).
  - If only one party is ready → `status = 'WAITING_FOR_OTHER_CLOSE'` and `expires_at = NULL`.
  - If both parties are ready → `status = 'CLOSED_RESOLVED'`, `closed_at = NOW()`, and `expires_at = closed_at + INTERVAL '24 hours'`.

### BE-13 — New Case Endpoint & Internal Hard-Delete Cleanup Endpoint
- **Depends on:** BE-12
- **Goal:** Support spinning up a completely isolated fresh case from an existing case and implement the secret-protected hard-delete cleanup endpoint for external schedulers.
- **Files Touched:**
  - `backend/app/routers/cases.py`
  - `backend/app/routers/internal.py`
  - `backend/app/main.py`
- **Acceptance Criteria:**
  - `POST /api/cases/{case_id}/new-case` verifies caller is a participant, creates a brand-new case with a fresh unique `case_hash`, fresh `invite_token`, new Round 1 (`COLLECTING`), `status = 'CREATED'`, `expires_at = NULL`, and copies **zero** submissions, reports, or closing notes from the prior case.
  - `POST /api/internal/cleanup` checks the `X-Cleanup-Secret` header against `CLEANUP_SECRET` using `hmac.compare_digest` (missing/invalid returns HTTP `401`).
  - Hard-deletes rows from `cases` where `expires_at IS NOT NULL AND expires_at <= NOW()` (confirming cascades delete dependent `rounds`, `private_submissions`, `reports`, and `closing_notes`) and hard-deletes rows from `otp_codes` where `expires_at <= NOW()`.
  - Returns JSON summary `{deleted_cases, deleted_otps}` and never deletes rows with `expires_at IS NULL`.

### BE-14 — Automated Backend Tests & Deployment Config
- **Depends on:** BE-13
- **Goal:** Add an async pytest verification suite proving privacy isolation, retention filtering, OTP security, and the full state machine, alongside Render blueprint and daily GitHub Actions cleanup workflow.
- **Files Touched:**
  - `backend/tests/conftest.py`
  - `backend/tests/test_auth.py`
  - `backend/tests/test_privacy_isolation.py`
  - `backend/tests/test_state_machine.py`
  - `backend/tests/test_cleanup_and_expiry.py`
  - `render.yaml`
  - `.github/workflows/cleanup.yml`
- **Acceptance Criteria:**
  - Tests verify: OTP hashing (no plaintext in DB), E.164 normalization, `check_contact_present`, `raw_story` never returned to the other party or on `/api/invite/{token}`, expired cases excluded from all read endpoints, decline sets 48h `expires_at` and supports resume within 48h, Round 2 keeps `expires_at = NULL` and resets close flags, mutual close sets 24h `expires_at`, `new-case` isolates data completely, and `/api/internal/cleanup` rejects bad secret and only deletes expired rows.
  - AI calls are mocked in tests with deterministic valid `AIReportSchema` payloads (plus one invalid-JSON retry test).
  - `render.yaml` configures the free web service with `alembic upgrade head` start/pre-deploy command and uvicorn.
  - `.github/workflows/cleanup.yml` runs daily via GitHub Actions cron calling `POST ${API_BASE_URL}/api/internal/cleanup` with `X-Cleanup-Secret` from repository secrets.

---

## Frontend Tickets (`FE-01` – `FE-08`)

### FE-01 — Frontend Scaffold, Design System, Routing & API Client
- **Depends on:** BE-01 (can run in parallel with BE-02–BE-14)
- **Goal:** Initialize the responsive React (Vite + Tailwind CSS + TypeScript) app hosted on Vercel with a calm, empathetic visual system, navigation shell, and cold-start-aware API client.
- **Files Touched:**
  - `frontend/package.json`
  - `frontend/index.html`
  - `frontend/vite.config.ts`
  - `frontend/tailwind.config.ts`
  - `frontend/vercel.json`
  - `frontend/src/main.tsx`
  - `frontend/src/App.tsx`
  - `frontend/src/api/client.ts`
  - `frontend/src/components/Layout.tsx`
- **Acceptance Criteria:**
  - Responsive layout works cleanly on both 375px mobile and 1280px+ laptop viewports with calm, empathetic neutral styling and accessible contrast.
  - Routes stubbed for `/`, `/about`, `/auth`, `/dashboard`, `/cases/new`, `/cases/:caseId`, and `/invite/:inviteToken`.
  - `api/client.ts` reads `VITE_API_BASE_URL`, attaches JWT Bearer token when present, normalizes API errors, and shows a calm retry/waking state when Render's free tier experiences cold-start latency.
  - `vercel.json` configures SPA fallback rewrites so direct navigation to `/invite/:token` and `/about` never 404s.

### FE-02 — Passwordless OTP Auth Pages & Auth Context
- **Depends on:** FE-01, BE-05
- **Goal:** Build the mobile-first email/phone OTP sign-in flow with session hydration and redirect-back support for invite deep links.
- **Files Touched:**
  - `frontend/src/context/AuthContext.tsx`
  - `frontend/src/pages/Auth.tsx`
  - `frontend/src/components/ProtectedRoute.tsx`
  - `frontend/src/App.tsx`
- **Acceptance Criteria:**
  - Users can sign in with **email OR phone** (client-side country code helper guiding E.164 input like `+919876543210`), enter name and optional gender for signup, request an OTP, and verify the 6-digit code.
  - `AuthContext` stores the JWT, hydrates user state via `GET /api/me`, and handles logout/401 cleanly.
  - Unauthenticated users visiting protected pages or clicking `[Share My Side Privately]` on `/invite/:token` are redirected to `/auth?next=...` and returned directly to their intended route after verification.

### FE-03 — Public `/about` ("What is Peace Maker?") Page & Landing View
- **Depends on:** FE-01
- **Goal:** Create the calm, trustworthy `/about` page explaining neutrality, privacy, and retention rules, plus a clean public landing page (`/`).
- **Files Touched:**
  - `frontend/src/pages/About.tsx`
  - `frontend/src/pages/Landing.tsx`
  - `frontend/src/components/Layout.tsx`
- **Acceptance Criteria:**
  - `/about` is publicly accessible without login and linked from the header/footer and invite preview card.
  - Clearly explains: Peace Maker is a neutral translator (not a judge), your private story is strictly isolated and never shown verbatim to the other person, how rounds work, retention windows (48h decline grace, 24h post-closure auto-deletion, active multi-round continuity), and why talking in person is encouraged at closure.
  - `/` Landing page concisely introduces Peace Maker with clear CTAs (`Start a Mediation`, `What is Peace Maker?`).

### FE-04 — Dashboard, Case Creation Form & WhatsApp Invite Share Card
- **Depends on:** FE-02, BE-07
- **Goal:** Build the authenticated case dashboard and new-case creation form with zero-API WhatsApp `wa.me` deep link sharing.
- **Files Touched:**
  - `frontend/src/pages/Dashboard.tsx`
  - `frontend/src/pages/NewCase.tsx`
  - `frontend/src/components/StatusBadge.tsx`
  - `frontend/src/components/WhatsAppShareCard.tsx`
- **Acceptance Criteria:**
  - `/dashboard` fetches `GET /api/me/cases` and displays each case's `title`, `case_hash`, `relationship_type`, human-friendly status badge, round number, and the gentle grounding banner when a case is `DECLINED_TEMPORARY` or `DECLINED_PERMANENT`.
  - `/cases/new` collects `title`, `relationship_type`, optional `relationship_duration`, and optional `upcoming_event_context`, submits `POST /api/cases`, and guides the initiator directly to share their private side (Round 1) before generating the invite link.
  - `WhatsAppShareCard` provides a one-tap `https://wa.me/...` button (optional phone input to prefill target number) plus a copy-link fallback pointing to `/invite/{invite_token}`.

### FE-05 — Private Story Submission Flow
- **Depends on:** FE-04, BE-09
- **Goal:** Deliver a calm, distraction-free submission screen for Round 1 and Round 2+ private POVs with unmistakable privacy reassurance.
- **Files Touched:**
  - `frontend/src/components/PrivateSubmissionForm.tsx`
  - `frontend/src/components/PrivacyNotice.tsx`
  - `frontend/src/pages/CaseDetail.tsx`
- **Acceptance Criteria:**
  - Inputs for `raw_story` (required), `core_emotion`, `conflict_style`, and `desired_outcome` (optional) with a persistent privacy badge: *"Strictly private — only you and the neutral AI mediator read this."*
  - After Round 1 initiator submission, displays the newly generated safe `invite_summary` preview and the `WhatsAppShareCard`.
  - Handles Round 2+ submissions cleanly and locks/disables duplicate submission for the current round with clear waiting feedback.

### FE-06 — Public Invite Preview & 48-Hour Decline Flow
- **Depends on:** FE-02, FE-03, BE-10, BE-11
- **Goal:** Build `/invite/:inviteToken` as the welcoming browser preview card opened from WhatsApp, including the two-option gentle decline modal.
- **Files Touched:**
  - `frontend/src/pages/InvitePreview.tsx`
  - `frontend/src/components/DeclineModal.tsx`
- **Acceptance Criteria:**
  - Calls `GET /api/invite/:inviteToken` and displays `initiator_name`, safe `invite_summary`, `relationship_type`, `case_hash`, and a `[What is Peace Maker?]` link to `/about`. Never renders any private complaint fields.
  - Shows primary buttons `[Share My Side Privately]` (triggers auth if needed, then `POST /join` and routes to `/cases/:caseId` submission view) and `[Not Now]` (opens `DeclineModal`).
  - `DeclineModal` presents exactly two choices: **"Not right now (I need some time)"** (`temporary`) and **"I don't want to continue at all"** (`permanent`), plus an optional gentle reason field.
  - Selecting `permanent` displays the calm, non-pushy note reminding them it is their choice, that one honest conversation can sometimes bring closure when someone puts in effort, and that the link stays open for 48 hours if they change their mind.
  - Handles expired/invalid tokens gracefully with a reassuring message.

### FE-07 — Case Detail, Analysis Polling & Neutral AI Report View
- **Depends on:** FE-05, BE-08, BE-09
- **Goal:** Render the responsive case workspace with safe polling during `ANALYZING`, collapsed caller-only private submission, multi-round switcher, and structured Peace Maker report cards.
- **Files Touched:**
  - `frontend/src/pages/CaseDetail.tsx`
  - `frontend/src/components/ReportCard.tsx`
- **Acceptance Criteria:**
  - Polls `GET /api/cases/:caseId` gently while `status === 'ANALYZING'` (stopping automatically once `REPORT_READY` or on error/unmount), showing calm progress copy without blocking UI.
  - Displays the caller's own `my_submission` inside a clearly labeled private collapsible panel (never implying the other party can see it).
  - Supports switching across historical rounds (`Round 1`, `Round 2`, ...) when present.
  - `ReportCard` renders every section of `AIReportSchema` cleanly on mobile and laptop: **Core Bridge**, **What Each Did Right**, **Blind Spots**, **What You Can vs. Cannot Control**, **Suggested Reset Steps**, calm safety banner when `toxicity_flag === 'HIGH'` (showing `toxicity_note`), and **Closing Encouragement** promoting an in-person conversation.

### FE-08 — Round 2 Continuation, Mutual Closure Handshake & Responsive Polish
- **Depends on:** FE-06, FE-07, BE-12, BE-13
- **Goal:** Complete the Stage 2 user journey (`Request Round 2`, `I'm Ready to Close` with optional closing note, `Start a Fresh Case`) and polish responsive UX across mobile and desktop.
- **Files Touched:**
  - `frontend/src/components/ClosureModal.tsx`
  - `frontend/src/components/CaseActionBar.tsx`
  - `frontend/src/pages/CaseDetail.tsx`
  - `frontend/src/components/Layout.tsx`
- **Acceptance Criteria:**
  - `CaseActionBar` presents `[Request Round 2]` (`POST /request-round-2`), `[I'm Ready to Close]` (opens `ClosureModal` for optional `closing_note` → `POST /ready-to-close`), and `[Start a Fresh Case]` (`POST /new-case`, navigating to the new isolated case).
  - Displays waiting status clearly when only one party is ready to close (`WAITING_FOR_OTHER_CLOSE`).
  - Once `CLOSED_RESOLVED`, displays shared `closing_notes`, encourages meeting/talking in person for lasting clarity, and shows the gentle 24-hour auto-deletion notice based on `expires_at`.
  - Verified manually for clean layout, tap-target sizing, and zero horizontal overflow at `375px` mobile, `768px` tablet, and `1280px+` laptop widths.
