-- CutGuard AI: durable job recovery, bounded retries and backend storage limits.
-- Apply after 001–003.  Additive: no table is dropped and no data is deleted.

-- 1. Job leases and retries --------------------------------------------------
alter table public.verification_runs
  add column if not exists max_attempts integer not null default 3 check (max_attempts between 1 and 10),
  add column if not exists heartbeat_at timestamptz,
  add column if not exists not_before timestamptz,
  add column if not exists last_error text;

create index if not exists runs_claim_idx on public.verification_runs(status, not_before, created_at);

-- The old zero-argument claim function is replaced by a lease-aware one.
drop function if exists public.claim_next_verification_run();

create or replace function public.claim_next_verification_run(lease_seconds integer default 900)
returns setof public.verification_runs
language plpgsql
security definer
set search_path = public
as $$
begin
  -- A RUNNING job whose worker stopped heart-beating has lost its lease.
  -- If it has no attempts left, it is failed with an explanation instead of
  -- being retried forever.
  update public.verification_runs
     set status = 'FAILED', progress = 1, locked_at = null,
         detail = 'Stopped: the worker was interrupted on every attempt',
         last_error = coalesce(last_error, 'lease expired')
   where status = 'RUNNING'
     and coalesce(heartbeat_at, locked_at) < now() - make_interval(secs => lease_seconds)
     and attempts >= max_attempts;

  return query
  with candidate as (
    select id from public.verification_runs
     where (status = 'QUEUED' and (not_before is null or not_before <= now()))
        or (status = 'RUNNING'
            and coalesce(heartbeat_at, locked_at) < now() - make_interval(secs => lease_seconds)
            and attempts < max_attempts)
     order by created_at
     for update skip locked
     limit 1
  )
  update public.verification_runs run
     set detail = case when run.status = 'RUNNING' then 'Restarted after a worker interruption' else 'Worker started' end,
         status = 'RUNNING', locked_at = now(), heartbeat_at = now(),
         attempts = run.attempts + 1, progress = 0, not_before = null
    from candidate
   where run.id = candidate.id
  returning run.*;
end;
$$;

-- Called by the worker when an attempt fails.  Transient failures are queued
-- again with a growing delay; permanent failures (or exhausted attempts) end
-- the job.  `expected_attempt` stops a superseded attempt from overwriting a
-- newer one.
create or replace function public.finish_failed_verification_run(
  run_id uuid, expected_attempt integer, error_text text, permanent boolean default false
) returns text
language plpgsql
security definer
set search_path = public
as $$
declare
  outcome text;
begin
  update public.verification_runs
     set status = case when permanent or attempts >= max_attempts then 'FAILED'::public.job_status else 'QUEUED'::public.job_status end,
         not_before = case when permanent or attempts >= max_attempts then null else now() + make_interval(secs => 30 * attempts) end,
         progress = case when permanent or attempts >= max_attempts then 1 else 0 end,
         locked_at = null,
         last_error = left(error_text, 2000),
         detail = case when permanent or attempts >= max_attempts
                       then 'Stopped safely: ' || left(error_text, 300)
                       else 'Retrying after an error (attempt ' || attempts || ' of ' || max_attempts || ')' end
   where id = run_id and attempts = expected_attempt and status = 'RUNNING'
  returning status::text into outcome;
  return coalesce(outcome, 'SUPERSEDED');
end;
$$;

revoke all on function public.claim_next_verification_run(integer) from public, anon, authenticated;
revoke all on function public.finish_failed_verification_run(uuid, integer, text, boolean) from public, anon, authenticated;
grant execute on function public.claim_next_verification_run(integer) to service_role;
grant execute on function public.finish_failed_verification_run(uuid, integer, text, boolean) to service_role;

-- 2. Storage limits enforced by the database --------------------------------
-- The app already checks these before upload; the database is the backstop
-- that holds even if a client skips the app's check.  An advisory lock
-- serialises concurrent inserts so two uploads cannot both slip under a limit.
create or replace function public.enforce_asset_limits()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
declare
  per_file constant bigint := 536870912;      -- 512 MiB
  per_creator constant bigint := 2147483648;  -- 2 GiB
  global_limit constant bigint := 5368709120; -- 5 GiB
  owner uuid;
  creator_bytes bigint;
  total_bytes bigint;
begin
  if new.bytes > per_file then
    raise exception 'CutGuard limit: each file may be at most 512 MB' using errcode = 'check_violation';
  end if;
  perform pg_advisory_xact_lock(hashtext('cutguard_storage_quota'));
  select c.owner_id into owner from public.campaigns c where c.id = new.campaign_id;
  select coalesce(sum(a.bytes), 0) into creator_bytes
    from public.assets a join public.campaigns c on c.id = a.campaign_id
   where c.owner_id = owner and a.id is distinct from new.id;
  if creator_bytes + new.bytes > per_creator then
    raise exception 'CutGuard limit: creator storage would exceed 2 GB' using errcode = 'check_violation';
  end if;
  select coalesce(sum(a.bytes), 0) into total_bytes from public.assets a where a.id is distinct from new.id;
  if total_bytes + new.bytes > global_limit then
    raise exception 'CutGuard limit: shared private-beta storage would exceed 5 GB' using errcode = 'check_violation';
  end if;
  return new;
end;
$$;

drop trigger if exists assets_enforce_application_storage_quota on public.assets;
drop trigger if exists assets_enforce_limits on public.assets;
create trigger assets_enforce_limits
before insert or update of bytes, campaign_id on public.assets
for each row execute function public.enforce_asset_limits();
