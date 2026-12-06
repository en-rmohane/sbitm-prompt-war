# Prompt War — College Fest Event Platform

A production-ready, serverless **Prompt War** competition platform built with **Python Flask**, **PostgreSQL (Neon/Supabase pooled)**, **Cloudinary**, and **Vercel**, engineered to handle **200+ concurrent students** without connection exhaustion or local disk I/O.

---

## Key Features & Round Types

- **Student Portal**
  - Registration & Login with `bcrypt` (cost 12) + `HS256` JWT in `HttpOnly; Secure; SameSite=Lax` cookies + double-submit CSRF protection.
  - Team registration (1–4 members, unique team name, leader auto-added, one team per student).
  - Live countdown timers and automatic deadline locking.
  - Three distinct round types:
    1. `image_to_prompt` (**Round 1**): Students inspect an admin-uploaded reference image (with click-to-zoom lightbox) and write a prompt that reproduces it.
    2. `prompt_with_image` (**Round 2**): Students submit their college website homepage design prompt **and** upload the AI-generated image (JPG/PNG/WebP, drag-and-drop preview, replaceable until deadline).
    3. `text_only` (**Future rounds**): Prompt-only submissions.
  - Atomic PostgreSQL `INSERT ... ON CONFLICT (team_id, round_id) DO UPDATE` UPSERT so edits before `ends_at` never race.
- **Admin Console** (`/admin/login`)
  - Full CRUD on rounds, toggle open/close, reopen rounds, and extend deadlines (`+15m` or custom).
  - Upload/replace Round 1 reference images directly to Cloudinary.
  - View all teams and disqualify/reinstate teams.
  - Filter submissions by round or team, inspect Cloudinary thumbnails + full-size links, score entries, and export CSV (`team, round, prompt_text, generated_image_url, submitted_at`).

---

## Architecture & Concurrency Design (200 Concurrent Users)

| Concern | Solution |
| --- | --- |
| Serverless DB pooling | `SQLAlchemy 2.x` with `poolclass=NullPool`, `pool_pre_ping=True`, `connect_timeout=5`, connected to a **PgBouncer `-pooler` URL** |
| Query safety | Per-transaction `SET LOCAL statement_timeout = 10000` (10s) |
| Read caching | Public `/api/rounds`, `/api/rounds/<id>`, `/api/leaderboard` emit `Cache-Control: public, max-age=10` |
| Image storage | **Cloudinary** signed REST uploads (`timeout=8s`) into `prompt-war/round-{id}/`; only `secure_url` stored in Postgres |
| Rate limiting | **Upstash Redis REST** (`INCR` + `EXPIRE`), with atomic Postgres `RateLimitCounter` fallback (zero in-memory state) |
| Rate limits enforced | Login: `10/min/IP` & `10/min/email` · Submissions: `20/min/IP` · Image uploads: `10/min/user` |

---

## Step-by-Step Deployment Guide

### 1. Create Neon.tech (or Supabase) Pooled PostgreSQL
1. Sign in to [Neon.tech](https://neon.tech) (or Supabase) and create a project in **ap-south-1 (Mumbai)** to match Vercel's `bom1` region.
2. Copy the **Pooled** connection string (the hostname **must** contain `-pooler`, e.g. `ep-xxxx-pooler.ap-south-1.aws.neon.tech`).
3. Format it for `psycopg` v3:
   ```
   postgresql+psycopg://USER:PASSWORD@ep-xxxx-pooler.ap-south-1.aws.neon.tech/neondb?sslmode=require
   ```

### 2. Create a Free Cloudinary Account
1. Sign up at [Cloudinary](https://cloudinary.com/).
2. From the Programmable Media Dashboard, copy:
   - `CLOUDINARY_CLOUD_NAME`
   - `CLOUDINARY_API_KEY`
   - `CLOUDINARY_API_SECRET` (kept strictly server-side; never exposed to browser JS)

### 3. Push Code to GitHub
```bash
git init
git add .
git commit -m "Initial Prompt War platform"
git branch -M main
git remote add origin https://github.com/<your-org>/prompt-war.git
git push -u origin main
```

### 4. Import on Vercel & Configure Environment Variables
Import your GitHub repository on [Vercel](https://vercel.com/) and add all environment variables under **Project Settings → Environment Variables**:

- `DATABASE_URL` (pooled Neon/Supabase URL)
- `JWT_SECRET` (64+ char random hex string)
- `ADMIN_EMAIL` (e.g., `admin@promptwar.edu`)
- `ADMIN_PASSWORD` (strong admin password)
- `CLOUDINARY_CLOUD_NAME`
- `CLOUDINARY_API_KEY`
- `CLOUDINARY_API_SECRET`
- `MAX_UPLOAD_MB` (`5`)
- Optional Upstash Redis REST:
  - `UPSTASH_REDIS_REST_URL`
  - `UPSTASH_REDIS_REST_TOKEN`
- Optional one-time seed secret:
  - `ADMIN_SEED_KEY` (only if using the HTTP seed endpoint instead of `seed_admin.py`)

### 5. Verify Vercel Region (`bom1`)
`vercel.json` pins the serverless function region to `bom1` (`ap-south-1` Mumbai) so Lambda-to-Neon latency stays under ~20ms:
```json
{
  "rewrites": [{ "source": "/(.*)", "destination": "/api/index" }],
  "regions": ["bom1"]
}
```

### 6. Deploy
Trigger a deployment on Vercel (or push to `main`).

### 7. Initialize Database & Seed Admin (Run Once)
**Option A (Recommended — Local CLI against Neon URL):**
```bash
pip install -r requirements.txt
# Set DATABASE_URL, ADMIN_EMAIL, ADMIN_PASSWORD in .env
python seed_admin.py
```

**Option B (Protected One-Time HTTP Endpoint):**
Set `ADMIN_SEED_KEY` in Vercel env vars, redeploy, and run:
```bash
curl -X POST https://<your-app>.vercel.app/api/admin/seed \
  -H "X-Admin-Seed-Key: <your-admin-seed-key>"
```

### 8. Create Round 1 (`image_to_prompt`) & Upload Reference Image
1. Sign in at `/admin/login` and go to `/admin/rounds` (or use the API):
   - Create Round 1 with `round_type="image_to_prompt"`.
2. Upload the Round 1 reference image via the UI or:
   ```bash
   POST /api/admin/rounds/1/reference-image
   # multipart/form-data field: reference_image=<file>
   ```

### 9. Create Round 2 (`prompt_with_image`)
In `/admin/rounds`, create Round 2 with `round_type="prompt_with_image"` (no reference image required). Students will submit their college homepage prompt along with their AI-generated image.

---

## Cloudinary Transformations & Asset Management

- **Folder structure**: Every uploaded file is isolated per round inside `prompt-war/round-{round_id}/` using a server-generated UUID `public_id` (client filenames are never trusted).
- **Thumbnail URL**:
  `https://res.cloudinary.com/<cloud>/image/upload/w_400,q_auto,f_auto/<public_id>`
- **Full-size URL**:
  `https://res.cloudinary.com/<cloud>/image/upload/q_auto,f_auto/<public_id>`
- **Cleanup on replacement**: When a student replaces their Round 2 image (or an admin replaces Round 1's reference image) before the deadline, the backend performs a best-effort `cloudinary_delete(old_public_id)` after the DB commit succeeds.

---

## Testing & Load Testing

### Unit Tests (`pytest`)
```bash
pytest -v
```
Tests cover:
- `tests/test_auth.py`: bcrypt cost 12, JWT `HttpOnly` + `SameSite=Lax` cookie, role decorators, CSRF double-submit check
- `tests/test_team.py`: team creation with leader auto-add, duplicate team name rejection, 4-member cap
- `tests/test_submission.py`: `ON CONFLICT` UPSERT before deadline, locking after `ends_at`, `round_type` validation
- `tests/test_image_upload.py`: JPG/PNG/WebP magic-byte & MIME validation, size limits, Cloudinary transformation URLs, admin reference image upload

### 200-User Load Test (`locustfile.py`)
```bash
locust -f locustfile.py --host=https://<your-staging-url> --users 200 --spawn-rate 20
```

---

## Scaling Further Beyond 200 Concurrent Students
1. **Direct-to-Cloudinary Signed Browser Uploads**: For 1,000+ concurrent image uploads, issue a short-lived Cloudinary signature from Flask (`GET /api/submissions/sign`) so browsers upload directly to Cloudinary without consuming Vercel function time, then POST only the verified `secure_url` + signature to `/api/submissions`.
2. **Upstash Redis**: Configure `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` so rate-limit increments avoid Postgres writes entirely during login bursts.
3. **Read Caching**: Increase `Cache-Control: max-age` on `/api/rounds` and `/api/leaderboard` at Vercel's edge CDN during peak read windows.
