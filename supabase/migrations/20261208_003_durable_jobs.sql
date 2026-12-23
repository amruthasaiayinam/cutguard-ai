-- Durable queue payloads are consumed only by the server-side worker using
-- SUPABASE_SERVICE_ROLE_KEY. Creators retain RLS-limited access to their job
-- progress and completed result JSON.

alter table public.verification_runs
  add column if not exists payload_json jsonb not null default '{}'::jsonb,
  add column if not exists attempts integer not null default 0,
  add column if not exists locked_at timestamptz;

create or replace function public.claim_next_verification_run()
returns setof public.verification_runs
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  with candidate as (
    select id from public.verification_runs
    where status = 'QUEUED'
    order by created_at
    for update skip locked
    limit 1
  )
  update public.verification_runs run
  set status = 'RUNNING', locked_at = now(), attempts = run.attempts + 1,
      detail = 'Worker started', progress = 0
  from candidate
  where run.id = candidate.id
  returning run.*;
end;
$$;

revoke all on function public.claim_next_verification_run() from public, anon, authenticated;
grant execute on function public.claim_next_verification_run() to service_role;
