# Private-beta deployment (do not provision yet)

> **Status (2026-12-10):** hosting budget is **$0**. The Fly.io option below is
> *not approved* and is kept only as a reference for sizing. No host has been
> provisioned. Oracle Always Free has not been set up.
>
> Before deploying the updated worker: apply migration **004**
> (`20261210_004_job_recovery_and_limits.sql`). The worker calls the new
> lease-aware `claim_next_verification_run(lease_seconds)` and
> `finish_failed_verification_run(...)` functions and writes `heartbeat_at`.
> Build the image with `docker build -t cutguard-ai:latest .`; the build
> downloads CLIP + EasyOCR weights once and fails if they cannot load offline.

## Recommended US option: Fly.io, IAD

Use one Streamlit web machine and one separately scaled CPU worker in **IAD**.
This preserves the existing UI and keeps CLIP/OCR/FFmpeg off the request path.
The measured 2.10 GB peak RSS means the worker needs 4 GB RAM with one job at a
time. Fly's published shared-CPU 4x / 4 GB IAD price is about $23.66/month;
a small 1 GB web machine is about $5.92/month. With Supabase Free and R2's
free allowance, expected beta infrastructure is roughly **$30–40/month**
before OpenAI use. Do not create a Fly organization or deploy until approved.

Sources: [Fly US pricing](https://www.fly.io/docs/about/pricing/),
[Cloudflare R2 pricing](https://developers.cloudflare.com/r2/pricing/), and
[Supabase pricing](https://supabase.com/pricing).

## Deployment secrets

Set these only in the host's encrypted secret store, never in Git or Streamlit
browser code: `OPENAI_API_KEY`, `OPENAI_MODEL`, `SUPABASE_URL`,
`SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY` (worker only), `R2_ENDPOINT`,
`R2_BUCKET`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`.

Apply migrations `001`, `002`, and `003` in order before starting the worker.
Run exactly one worker instance; its SQL claim uses `FOR UPDATE SKIP LOCKED`.
The web process must not receive `SUPABASE_SERVICE_ROLE_KEY`.
Set `CUTGUARD_ASYNC_JOBS=1` only on the deployed web process after the worker
is running and its service-role secret is configured. Local development keeps
this `0`, preserving the existing synchronous verification workflow.

The included `fly.web.toml.template` and `fly.worker.toml.template` specify
US East (IAD) sizing but contain placeholder app names and no credentials. The
web machine may scale to zero; keep the worker at one instance only while the
beta allows one concurrent verification. This is configuration only—no Fly
account, payment method, or deployment has been created.

## Retention and limits

R2 already deletes `private/` objects after seven days. The Streamlit app
cleans expired records on the creator's next signed-in visit. The 5 GB global
storage trigger is enforced in Postgres; the UI separately checks 512 MB per
file and 2 GB per creator. The background worker also runs an hourly
idempotent sweep that removes expired database records, including the case in
which R2 lifecycle deletion happened first.
