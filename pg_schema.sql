-- CEO Pack registry on Postgres (Supabase schema "ceo_pack").
-- Mirrors the SQLite registry (tasks.py SCHEMA v2) column for column.
-- Timestamps are ISO-8601 TEXT and flags are INTEGER 0/1 on purpose: the
-- code compares them as strings/ints, so behaviour stays identical.
create schema if not exists ceo_pack;
set search_path = ceo_pack;

create table if not exists schema_version (version integer primary key);

create table if not exists tasks (
  id text primary key, run_id text not null, task_key text, seat text not null,
  title text not null, description text, status text not null default 'proposed',
  priority integer default 0, owner text, model_route text, due_date text,
  created_at text not null, updated_at text not null, started_at text,
  completed_at text, approved_at text, approved_by text,
  approval_required integer default 0, risk_flags text, result_json text,
  error_json text, retry_count integer default 0, max_retries integer default 1,
  parent_task_id text, metadata text, action_tool text, action_args_hash text
);
create index if not exists idx_tasks_run_id on tasks(run_id);
create index if not exists idx_tasks_seat on tasks(seat);
create index if not exists idx_tasks_status on tasks(status);
create index if not exists idx_tasks_task_key on tasks(task_key);

create table if not exists task_history (
  id bigint generated always as identity primary key,
  task_id text not null references tasks(id) on delete cascade,
  from_status text, to_status text not null, actor text, note text, at text not null
);
create index if not exists idx_history_task_id on task_history(task_id);

create table if not exists task_dependencies (
  task_id text not null references tasks(id) on delete cascade,
  depends_on_task_id text not null references tasks(id) on delete cascade,
  primary key (task_id, depends_on_task_id)
);

create table if not exists task_runs (
  run_id text primary key, goal text not null, head_seat text not null,
  model_key text, status text not null default 'planned',
  created_at text not null, updated_at text not null, completed_at text, plan_json text
);

create table if not exists approval_tokens (
  token_id text primary key, task_id text not null, tool_name text not null,
  args_hash text not null, approved_by text not null, approved_at text not null,
  expires_at text not null, used_at text, status text not null default 'live',
  minted_via text not null
);
create index if not exists idx_tokens_tool_hash on approval_tokens(tool_name, args_hash);
create index if not exists idx_tokens_task on approval_tokens(task_id);

create table if not exists gate_audit (
  id bigint generated always as identity primary key,
  at text not null, decision text not null, tool_name text, args_hash text,
  task_id text, token_id text, approved_by text, actor text, session_id text,
  reason text, mode text not null
);
create index if not exists idx_audit_at on gate_audit(at);

create table if not exists tool_intents (
  intent_id text primary key, task_id text not null, tool_name text not null,
  args_hash text not null, created_at text not null, session_id text
);
create index if not exists idx_intents_tool_hash on tool_intents(tool_name, args_hash);

create table if not exists approval_links (
  link_hash text primary key, task_id text not null, created_at text not null,
  expires_at text not null, used_at text, status text not null default 'live'
);
create index if not exists idx_links_task on approval_links(task_id);
alter table approval_links enable row level security;

-- Server-only access: RLS on, no policies (anon/authenticated get nothing).
alter table schema_version enable row level security;
alter table tasks enable row level security;
alter table task_history enable row level security;
alter table task_dependencies enable row level security;
alter table task_runs enable row level security;
alter table approval_tokens enable row level security;
alter table gate_audit enable row level security;
alter table tool_intents enable row level security;
insert into schema_version (version) values (2) on conflict do nothing;
-- v3: per-owner boards + OAuth tables. Run as the schema owner.
set search_path = ceo_pack;

-- owner_id on every board table; existing rows become 'legacy' (hidden).
do $$
declare t text;
begin
  foreach t in array array['tasks','task_history','task_dependencies','task_runs','approval_tokens','approval_links','gate_audit','tool_intents'] loop
    execute format('alter table ceo_pack.%I add column if not exists owner_id text', t);
    execute format('update ceo_pack.%I set owner_id = ''legacy'' where owner_id is null', t);
    execute format('alter table ceo_pack.%I alter column owner_id set default nullif(current_setting(''ceo_pack.user_id'', true), '''')', t);
    execute format('alter table ceo_pack.%I alter column owner_id set not null', t);
    execute format('drop policy if exists ceo_pack_server_all on ceo_pack.%I', t);
    execute format('drop policy if exists ceo_pack_owner on ceo_pack.%I', t);
    execute format($p$create policy ceo_pack_owner on ceo_pack.%I for all to ceo_pack_server
      using (owner_id = nullif(current_setting('ceo_pack.user_id', true), ''))
      with check (owner_id = nullif(current_setting('ceo_pack.user_id', true), ''))$p$, t);
  end loop;
end $$;
create index if not exists idx_tasks_owner on tasks(owner_id);
create index if not exists idx_runs_owner on task_runs(owner_id);

create table if not exists users (
  id text primary key, email text not null unique, password_hash text not null, created_at text not null);
create table if not exists oauth_clients (
  client_id text primary key, client_name text, redirect_uris text not null, created_at text not null);
create table if not exists oauth_codes (
  code_hash text primary key, client_id text not null, user_id text not null, redirect_uri text not null,
  code_challenge text not null, scope text not null, resource text, expires_at text not null, used_at text);
create table if not exists oauth_refresh_tokens (
  token_hash text primary key, client_id text not null, user_id text not null, scope text not null,
  resource text, expires_at text not null, revoked_at text, created_at text not null);

do $$
declare t text;
begin
  foreach t in array array['users','oauth_clients','oauth_codes','oauth_refresh_tokens','schema_version'] loop
    execute format('alter table ceo_pack.%I enable row level security', t);
    execute format('drop policy if exists ceo_pack_server_all on ceo_pack.%I', t);
    execute format('create policy ceo_pack_server_all on ceo_pack.%I for all to ceo_pack_server using (true) with check (true)', t);
  end loop;
end $$;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'ceo_pack_server') then
    grant select, insert, update, delete on all tables in schema ceo_pack to ceo_pack_server;
    grant usage, select on all sequences in schema ceo_pack to ceo_pack_server;
  end if;
end $$;
delete from schema_version; insert into schema_version (version) values (3);

-- v4 (merge of main v0.6.2 + v0.7): registry columns and tables added on main
-- (SQLite schema v3-v6), with the same per-owner isolation as the other board tables.
set search_path = ceo_pack;
alter table tasks add column if not exists action_preview text;
alter table gate_audit add column if not exists args_preview text;
alter table approval_tokens add column if not exists bound_session text;
alter table approval_tokens add column if not exists first_matched_at text;
alter table approval_tokens add column if not exists signature text;

create table if not exists tool_observations (
  id bigint generated always as identity primary key,
  at text not null, task_id text not null, tool_name text not null, args_hash text not null,
  session_id text, status text not null);
create index if not exists idx_obs_task on tool_observations(task_id);

create table if not exists kanban_links (
  kanban_task_id text primary key, board text, ceo_task_id text, run_id text, kind text not null,
  assignee text, status text not null, created_at text not null, updated_at text not null);
create index if not exists idx_kanban_ceo_task on kanban_links(ceo_task_id);
create index if not exists idx_kanban_run on kanban_links(run_id);

do $$
declare t text;
begin
  foreach t in array array['tool_observations','kanban_links'] loop
    execute format('alter table ceo_pack.%I add column if not exists owner_id text not null default nullif(current_setting(''ceo_pack.user_id'', true), '''')', t);
    execute format('alter table ceo_pack.%I enable row level security', t);
    execute format('drop policy if exists ceo_pack_owner on ceo_pack.%I', t);
    execute format($p$create policy ceo_pack_owner on ceo_pack.%I for all to ceo_pack_server
      using (owner_id = nullif(current_setting('ceo_pack.user_id', true), ''))
      with check (owner_id = nullif(current_setting('ceo_pack.user_id', true), ''))$p$, t);
  end loop;
end $$;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'ceo_pack_server') then
    grant select, insert, update, delete on all tables in schema ceo_pack to ceo_pack_server;
    grant usage, select on all sequences in schema ceo_pack to ceo_pack_server;
  end if;
end $$;
delete from schema_version; insert into schema_version (version) values (4);

-- v5: hosted app seat memory and saved decision log, per owner.
set search_path = ceo_pack;
create table if not exists seat_notes (
  id text primary key, seat text not null, note text not null, created_at text not null,
  owner_id text not null default nullif(current_setting('ceo_pack.user_id', true), ''));
create index if not exists idx_seat_notes_owner_seat on seat_notes(owner_id, seat);
create table if not exists decisions (
  id text primary key, decision text not null, options text, chosen text not null, reason text,
  needs_approval integer not null default 0, state text not null, inferred_risk text, created_at text not null,
  owner_id text not null default nullif(current_setting('ceo_pack.user_id', true), ''));
create index if not exists idx_decisions_owner_created on decisions(owner_id, created_at);
do $$
declare t text;
begin
  foreach t in array array['seat_notes','decisions'] loop
    execute format('alter table ceo_pack.%I enable row level security', t);
    execute format('drop policy if exists ceo_pack_owner on ceo_pack.%I', t);
    execute format($p$create policy ceo_pack_owner on ceo_pack.%I for all to ceo_pack_server
      using (owner_id = nullif(current_setting('ceo_pack.user_id', true), ''))
      with check (owner_id = nullif(current_setting('ceo_pack.user_id', true), ''))$p$, t);
  end loop;
end $$;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'ceo_pack_server') then
    grant select, insert, update, delete on all tables in schema ceo_pack to ceo_pack_server;
  end if;
end $$;
delete from schema_version; insert into schema_version (version) values (5);
