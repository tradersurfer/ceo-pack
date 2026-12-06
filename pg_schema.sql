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
