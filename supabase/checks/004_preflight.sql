-- READ-ONLY pre-flight for migration 20261210_004.  Changes nothing.
-- Run in the Supabase SQL editor and check each row against "expect".
with
cols as (select string_agg(column_name, ',' order by column_name) c from information_schema.columns
         where table_schema = 'public' and table_name = 'verification_runs'),
fns as (select string_agg(p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', ', ' order by p.proname) f
        from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'public' and p.proname in ('claim_next_verification_run', 'finish_failed_verification_run',
              'application_storage_used', 'enforce_application_storage_quota', 'enforce_asset_limits', 'is_campaign_owner')),
trg as (select string_agg(tgname, ',') t from pg_trigger where tgrelid = 'public.assets'::regclass and not tgisinternal)
select 'postgres version' as check, version() as value, 'PostgreSQL 15 or newer' as expect
union all select 'verification_runs columns', (select c from cols), 'includes attempts, locked_at, payload_json (003); NOT yet heartbeat_at (004)'
union all select 'public functions', (select f from fns), 'claim_next_verification_run() with no arguments; no finish_failed_verification_run yet'
union all select 'asset triggers', (select t from trg), 'assets_enforce_application_storage_quota'
union all select 'runs by status', (select string_agg(status::text || '=' || n, ', ') from (select status, count(*) n from public.verification_runs group by 1) s), 'no RUNNING rows older than 15 min (they would be restarted or failed)'
union all select 'stale RUNNING runs', (select count(*)::text from public.verification_runs where status = 'RUNNING' and coalesce(locked_at, updated_at) < now() - interval '15 minutes'), '0 (or acceptable to restart)'
union all select 'files over 512 MB', (select count(*)::text from public.assets where bytes > 536870912), '0'
union all select 'creators over 2 GB', (select count(*)::text from (select c.owner_id from public.assets a join public.campaigns c on c.id = a.campaign_id group by 1 having sum(a.bytes) > 2147483648) x), '0'
union all select 'total stored bytes', (select coalesce(sum(bytes), 0)::text from public.assets), 'under 5368709120';
