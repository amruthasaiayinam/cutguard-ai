-- CutGuard AI private beta: tenant-isolated application data.
-- Apply this migration in the Supabase SQL editor as the project owner.
-- All creator-facing reads and writes use an authenticated user JWT; the
-- service-role key is deliberately not required by the Streamlit UI.

create extension if not exists pgcrypto;

create type public.asset_kind as enum ('GUIDE', 'RAW', 'EDIT', 'EVIDENCE', 'RECOVERY');
create type public.revision_status as enum ('DRAFT', 'BASELINE', 'SUPERSEDED');
create type public.job_status as enum ('QUEUED', 'RUNNING', 'COMPLETE', 'FAILED', 'CANCELLED');

create table public.campaigns (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references auth.users(id) on delete cascade default auth.uid(),
  name text not null check (char_length(trim(name)) between 1 and 180),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.assets (
  id uuid primary key default gen_random_uuid(),
  campaign_id uuid not null references public.campaigns(id) on delete cascade,
  kind public.asset_kind not null,
  object_path text not null,
  original_name text not null,
  sha256 text not null check (char_length(sha256) >= 32),
  bytes bigint not null check (bytes >= 0),
  created_at timestamptz not null default now(),
  expires_at timestamptz
);

create table public.revisions (
  id uuid primary key default gen_random_uuid(),
  campaign_id uuid not null references public.campaigns(id) on delete cascade,
  asset_id uuid not null references public.assets(id) on delete restrict,
  kind text not null default 'EDIT',
  status public.revision_status not null default 'DRAFT',
  created_at timestamptz not null default now(),
  unique (campaign_id, asset_id)
);

create table public.verification_runs (
  id uuid primary key default gen_random_uuid(),
  campaign_id uuid not null references public.campaigns(id) on delete cascade,
  revision_id uuid references public.revisions(id) on delete set null,
  mode text not null default 'BRAND_COMPLIANCE',
  status public.job_status not null default 'QUEUED',
  progress numeric(5,2) not null default 0 check (progress between 0 and 1),
  detail text,
  result_json jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.verification_results (
  id uuid primary key default gen_random_uuid(),
  run_id uuid not null references public.verification_runs(id) on delete cascade,
  requirement_id text not null,
  status text not null check (status in ('PASS', 'FAIL', 'NEEDS_REVIEW')),
  expected text not null,
  actual text,
  reason text,
  method text,
  score numeric,
  recommendation text,
  created_at timestamptz not null default now()
);

create table public.evidence (
  id uuid primary key default gen_random_uuid(),
  result_id uuid not null references public.verification_results(id) on delete cascade,
  asset_id uuid references public.assets(id) on delete set null,
  timestamp_seconds numeric,
  object_path text,
  source_video_path text,
  note text,
  created_at timestamptz not null default now()
);

create table public.recovery_records (
  id uuid primary key default gen_random_uuid(),
  campaign_id uuid not null references public.campaigns(id) on delete cascade,
  result_id uuid references public.verification_results(id) on delete set null,
  source_asset_id uuid references public.assets(id) on delete set null,
  output_asset_id uuid references public.assets(id) on delete set null,
  start_seconds numeric not null check (start_seconds >= 0),
  end_seconds numeric not null check (end_seconds > start_seconds),
  confirmed_by_creator boolean not null default false,
  created_at timestamptz not null default now()
);

create table public.feedback (
  id uuid primary key default gen_random_uuid(),
  campaign_id uuid not null references public.campaigns(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade default auth.uid(),
  message text not null check (char_length(trim(message)) between 1 and 4000),
  result_id uuid references public.verification_results(id) on delete set null,
  created_at timestamptz not null default now()
);

create index assets_campaign_idx on public.assets(campaign_id, created_at);
create index revisions_campaign_idx on public.revisions(campaign_id, created_at desc);
create index runs_campaign_idx on public.verification_runs(campaign_id, created_at desc);
create index results_run_idx on public.verification_results(run_id);
create index evidence_result_idx on public.evidence(result_id);

create or replace function public.is_campaign_owner(target_campaign uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.campaigns c where c.id = target_campaign and c.owner_id = auth.uid());
$$;

create or replace function public.touch_updated_at()
returns trigger language plpgsql security invoker set search_path = public as $$
begin new.updated_at = now(); return new; end;
$$;

create trigger campaigns_touch_updated_at before update on public.campaigns
for each row execute function public.touch_updated_at();
create trigger runs_touch_updated_at before update on public.verification_runs
for each row execute function public.touch_updated_at();

alter table public.campaigns enable row level security;
alter table public.assets enable row level security;
alter table public.revisions enable row level security;
alter table public.verification_runs enable row level security;
alter table public.verification_results enable row level security;
alter table public.evidence enable row level security;
alter table public.recovery_records enable row level security;
alter table public.feedback enable row level security;

create policy "campaign owners manage their campaigns" on public.campaigns
  for all to authenticated using (owner_id = auth.uid()) with check (owner_id = auth.uid());
create policy "campaign owners manage assets" on public.assets
  for all to authenticated using (public.is_campaign_owner(campaign_id)) with check (public.is_campaign_owner(campaign_id));
create policy "campaign owners manage revisions" on public.revisions
  for all to authenticated using (public.is_campaign_owner(campaign_id)) with check (public.is_campaign_owner(campaign_id));
create policy "campaign owners manage runs" on public.verification_runs
  for all to authenticated using (public.is_campaign_owner(campaign_id)) with check (public.is_campaign_owner(campaign_id));
create policy "campaign owners read results" on public.verification_results
  for all to authenticated using (exists (select 1 from public.verification_runs r where r.id = run_id and public.is_campaign_owner(r.campaign_id)))
  with check (exists (select 1 from public.verification_runs r where r.id = run_id and public.is_campaign_owner(r.campaign_id)));
create policy "campaign owners read evidence" on public.evidence
  for all to authenticated using (exists (select 1 from public.verification_results vr join public.verification_runs r on r.id = vr.run_id where vr.id = result_id and public.is_campaign_owner(r.campaign_id)))
  with check (exists (select 1 from public.verification_results vr join public.verification_runs r on r.id = vr.run_id where vr.id = result_id and public.is_campaign_owner(r.campaign_id)));
create policy "campaign owners manage recoveries" on public.recovery_records
  for all to authenticated using (public.is_campaign_owner(campaign_id)) with check (public.is_campaign_owner(campaign_id));
create policy "campaign owners manage feedback" on public.feedback
  for all to authenticated using (public.is_campaign_owner(campaign_id)) with check (public.is_campaign_owner(campaign_id) and user_id = auth.uid());

-- Restrict direct execution to the authenticated application role.
revoke all on all tables in schema public from anon;
grant select, insert, update, delete on all tables in schema public to authenticated;
