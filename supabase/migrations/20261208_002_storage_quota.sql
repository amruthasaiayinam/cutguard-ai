-- Cost guard for the CutGuard AI private beta.
-- This returns only a byte aggregate, never cross-creator asset metadata.

create or replace function public.application_storage_used()
returns bigint
language sql
stable
security definer
set search_path = public
as $$
  select coalesce(sum(bytes), 0)::bigint from public.assets;
$$;

create or replace function public.enforce_application_storage_quota()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
declare
  existing_bytes bigint;
  quota_bytes constant bigint := 5368709120; -- 5 GiB
begin
  select coalesce(sum(bytes), 0) into existing_bytes from public.assets;
  if existing_bytes + new.bytes > quota_bytes then
    raise exception 'CutGuard private-beta shared storage quota exceeded';
  end if;
  return new;
end;
$$;

drop trigger if exists assets_enforce_application_storage_quota on public.assets;
create trigger assets_enforce_application_storage_quota
before insert on public.assets
for each row execute function public.enforce_application_storage_quota();

revoke all on function public.application_storage_used() from public;
grant execute on function public.application_storage_used() to authenticated;

