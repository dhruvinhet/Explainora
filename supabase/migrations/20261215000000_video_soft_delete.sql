-- Soft delete for videos (owner-initiated "Delete" in My Videos).
--
-- A deleted video is only hidden from its owner: the row, its scenes, assets
-- and storage files are kept. Plan usage is NOT affected: it is counted in
-- profiles.videos_used, which is reserved when a render starts
-- (create_video_job_with_quota) and refunded only for failed or canceled
-- jobs. Nothing here touches that counter.
--
-- Additive and safe to re-run. The app works before this runs (nothing is
-- hidden and Delete answers "not available yet"), and picks the column up
-- within a minute after it runs.

alter table public.videos
  add column if not exists deleted_at timestamptz;

comment on column public.videos.deleted_at is
  'Set when the owner deletes the video from their library. The row and files are kept; usage counts are unaffected.';

-- The library lists a user's visible videos newest first.
create index if not exists videos_user_visible_created_idx
  on public.videos (user_id, created_at desc)
  where deleted_at is null;

-- Direct reads with a user or anonymous token (row level security) never
-- return a deleted video either. The app's server reads with the service
-- role and filters deleted_at itself.
drop policy if exists "users read own videos" on public.videos;
create policy "users read own videos" on public.videos
  for select to authenticated
  using ((select auth.uid()) = user_id and deleted_at is null);

drop policy if exists "public videos are readable" on public.videos;
create policy "public videos are readable" on public.videos
  for select to anon
  using (is_public and deleted_at is null);
