-- Account deletion is resumable. The request that starts a deletion records
-- when it began; if any later step fails (Storage cleanup or the Auth delete)
-- the render worker finishes the deletion after a grace period, so an account
-- can never stay half-deleted and locked.
alter table public.profiles
  add column if not exists account_deletion_requested_at timestamptz;

create index if not exists profiles_account_deletion_pending_idx
  on public.profiles(account_deletion_requested_at)
  where account_deletion_pending;

create or replace function public.prepare_account_deletion(p_user_id uuid)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_user_id uuid;
begin
  if auth.role() <> 'service_role' then
    raise exception 'service_role_required';
  end if;

  select id into v_user_id
  from public.profiles
  where id = p_user_id
  for update;

  if v_user_id is null then
    raise exception 'account_not_found';
  end if;
  if exists (
    select 1 from public.video_jobs
    where user_id = p_user_id and status in ('queued', 'running')
  ) then
    raise exception 'active_jobs';
  end if;

  update public.profiles
  set account_deletion_pending = true,
      account_deletion_requested_at = coalesce(account_deletion_requested_at, now())
  where id = p_user_id;
  return true;
end;
$$;

revoke all on function public.prepare_account_deletion(uuid) from public, anon, authenticated;
grant execute on function public.prepare_account_deletion(uuid) to service_role;
