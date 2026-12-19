-- Keeps the free-tier Supabase project awake.
--
-- Supabase pauses a free project after 7 days with no activity, which breaks login and
-- every request until someone restores it from the dashboard. The GitHub Actions workflow
-- .github/workflows/supabase-keepalive.yml calls this function once a day through PostgREST,
-- which counts as activity.
--
-- Run this ONCE in the Supabase SQL editor (Dashboard -> SQL Editor -> New query -> Run).
-- This repo has no supabase/migrations directory, and MediCue's own schema is managed by
-- Alembic, so this function deliberately lives outside both: it is not part of the app.
--
-- It reads nothing. It returns the server's clock, so the reply proves the database answered.
-- `set search_path = ''` keeps it from resolving names through a caller's search_path.
-- The anon role may only execute this one function; row-level security still guards every table.

create or replace function public.keepalive()
returns timestamptz
language sql
stable
set search_path = ''
as $$ select now() $$;

revoke all on function public.keepalive() from public;
grant execute on function public.keepalive() to anon;
