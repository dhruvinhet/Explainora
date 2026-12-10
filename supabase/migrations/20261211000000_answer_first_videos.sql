-- Answer-first videos: the written answer and script on each job, an
-- optional script review, single-scene "explain simpler" redos, and viewer
-- feedback. Additive and backward compatible: existing code ignores the new
-- columns and tables. Apply after 20261210000000.

-- 1. The written answer + storyboard (written by the render worker) and the
--    owner's review of the script (written by the web API). review_plan is
--    the full planned answer and storyboard of a job parked for review; the
--    worker that resumes the job renders it without planning again.
alter table public.video_jobs
  add column if not exists script jsonb,
  add column if not exists script_review jsonb,
  add column if not exists review_plan jsonb;

-- A job waiting for its script review gives its worker back: it returns to
-- the queue (stage 'review') and becomes claimable at the review deadline,
-- or as soon as the owner approves (set_script_review moves available_at to
-- now). Parking does not use up a render attempt. Only the worker holding
-- the job can park it.
create or replace function public.park_video_job_for_review(
  p_job_id text, p_worker_id text, p_script jsonb, p_review_plan jsonb, p_until timestamptz
) returns boolean
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.video_jobs set
    status = 'queued', stage = 'review', progress = 12,
    detail = 'Waiting for you to review the script',
    script = p_script, review_plan = p_review_plan, script_review = null,
    available_at = p_until,
    locked_by = null, locked_at = null, heartbeat_at = null,
    attempt_count = greatest(attempt_count - 1, 0)
  where id = p_job_id and status = 'running' and locked_by = p_worker_id;
  return found;
end;
$$;

revoke all on function public.park_video_job_for_review(text, text, jsonb, jsonb, timestamptz)
  from public, anon, authenticated;
grant execute on function public.park_video_job_for_review(text, text, jsonb, jsonb, timestamptz)
  to service_role;

-- 2. "Explain this part simpler": one scene of a finished video is rewritten
--    and re-rendered. A redo never consumes a generation credit; abuse is
--    bounded instead: at most 3 successful-or-pending redos per video and one
--    active redo per user at a time (see create_scene_redo).
create table if not exists public.scene_redos (
  id text primary key check (id ~ '^[0-9a-f]{12}$'),
  video_id text not null references public.videos(id) on delete cascade,
  user_id uuid not null references public.profiles(id) on delete cascade,
  scene_index integer not null check (scene_index >= 0),
  level text not null default 'simpler' check (level in ('simpler')),
  status text not null default 'queued' check (status in ('queued','running','completed','failed')),
  detail text,
  error_message text,
  locked_by text,
  locked_at timestamptz,
  attempt_count integer not null default 0 check (attempt_count >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  completed_at timestamptz
);
create index if not exists scene_redos_queue_idx
  on public.scene_redos(status, created_at) where status in ('queued', 'running');
create index if not exists scene_redos_video_idx on public.scene_redos(video_id);
create index if not exists scene_redos_user_idx on public.scene_redos(user_id);

drop trigger if exists scene_redos_set_updated_at on public.scene_redos;
create trigger scene_redos_set_updated_at before update on public.scene_redos
  for each row execute function public.set_updated_at();

alter table public.scene_redos enable row level security;
drop policy if exists "users read own scene redos" on public.scene_redos;
create policy "users read own scene redos" on public.scene_redos
  for select to authenticated using ((select auth.uid()) = user_id);
grant select on public.scene_redos to authenticated;

create or replace function public.create_scene_redo(
  p_user_id uuid, p_video_id text, p_scene_index integer, p_redo_id text
) returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_scene_count integer;
  v_used integer;
  v_active integer;
begin
  select scene_count into v_scene_count from public.videos
    where id = p_video_id and user_id = p_user_id for update;
  if not found then
    return jsonb_build_object('allowed', false, 'reason', 'not_found');
  end if;
  if p_scene_index < 0 or p_scene_index >= v_scene_count then
    return jsonb_build_object('allowed', false, 'reason', 'bad_scene');
  end if;
  select count(*) into v_active from public.scene_redos
    where user_id = p_user_id and status in ('queued', 'running');
  if v_active > 0 then
    return jsonb_build_object('allowed', false, 'reason', 'busy');
  end if;
  select count(*) into v_used from public.scene_redos
    where video_id = p_video_id and status <> 'failed';
  if v_used >= 3 then
    return jsonb_build_object('allowed', false, 'reason', 'limit', 'used', v_used, 'limit', 3);
  end if;
  insert into public.scene_redos (id, video_id, user_id, scene_index)
    values (p_redo_id, p_video_id, p_user_id, p_scene_index);
  return jsonb_build_object('allowed', true, 'id', p_redo_id, 'used', v_used + 1, 'limit', 3,
                            'remaining', 3 - v_used - 1);
end;
$$;

-- Workers claim one redo with SKIP LOCKED and heartbeat it while it renders
-- (heartbeat_scene_redo refreshes locked_at). A redo whose heartbeat stopped
-- for p_stale_after_seconds is retried once more, then failed.
drop function if exists public.claim_scene_redo(text);
create or replace function public.claim_scene_redo(
  p_worker_id text, p_stale_after_seconds integer default 90
) returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare v_redo public.scene_redos;
begin
  update public.scene_redos set
    status = case when attempt_count >= 2 then 'failed' else 'queued' end,
    error_message = case when attempt_count >= 2 then 'The render worker stopped responding.' else null end,
    completed_at = case when attempt_count >= 2 then now() else null end,
    locked_by = null, locked_at = null
  where status = 'running'
    and locked_at < now() - make_interval(secs => greatest(p_stale_after_seconds, 60));

  select * into v_redo from public.scene_redos
    where status = 'queued'
    order by created_at
    for update skip locked
    limit 1;
  if not found then return null; end if;

  update public.scene_redos set
    status = 'running', detail = 'Rewriting the scene', locked_by = left(p_worker_id, 200),
    locked_at = now(), attempt_count = attempt_count + 1
  where id = v_redo.id
  returning * into v_redo;
  return to_jsonb(v_redo);
end;
$$;

create or replace function public.heartbeat_scene_redo(p_redo_id text, p_worker_id text)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.scene_redos set locked_at = now()
    where id = p_redo_id and status = 'running' and locked_by = left(p_worker_id, 200);
  return found;
end;
$$;

revoke all on function public.create_scene_redo(uuid, text, integer, text) from public, anon, authenticated;
revoke all on function public.claim_scene_redo(text, integer) from public, anon, authenticated;
revoke all on function public.heartbeat_scene_redo(text, text) from public, anon, authenticated;
grant execute on function public.create_scene_redo(uuid, text, integer, text) to service_role;
grant execute on function public.claim_scene_redo(text, integer) to service_role;
grant execute on function public.heartbeat_scene_redo(text, text) to service_role;

-- 3. Viewer feedback: thumbs up/down plus an optional "what was unclear?",
--    one row per viewer and video (a new vote replaces the old one).
create table if not exists public.video_feedback (
  id uuid primary key default gen_random_uuid(),
  video_id text not null references public.videos(id) on delete cascade,
  user_id uuid not null references public.profiles(id) on delete cascade,
  rating smallint not null check (rating in (-1, 1)),
  unclear text check (unclear is null or char_length(unclear) <= 1000),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (video_id, user_id)
);
create index if not exists video_feedback_created_idx on public.video_feedback(created_at desc);
create index if not exists video_feedback_user_idx on public.video_feedback(user_id);

drop trigger if exists video_feedback_set_updated_at on public.video_feedback;
create trigger video_feedback_set_updated_at before update on public.video_feedback
  for each row execute function public.set_updated_at();

alter table public.video_feedback enable row level security;
drop policy if exists "users read own feedback" on public.video_feedback;
create policy "users read own feedback" on public.video_feedback
  for select to authenticated using ((select auth.uid()) = user_id);
grant select on public.video_feedback to authenticated;
