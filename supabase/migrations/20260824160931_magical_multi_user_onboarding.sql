-- FreshApply hosted schema. SQLite remains the local CLI/test backend.
create extension if not exists pgcrypto with schema extensions;

create table public.sources (
  source_id text primary key,
  name text not null,
  policy jsonb not null default '{}'::jsonb,
  enabled boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.source_runs (
  run_id uuid primary key default extensions.gen_random_uuid(),
  source_id text not null references public.sources(source_id) on delete cascade,
  status text not null check (status in ('running','complete','partial','failed')),
  complete boolean not null default false,
  cursor jsonb,
  stats jsonb not null default '{}'::jsonb,
  warnings jsonb not null default '[]'::jsonb,
  started_at timestamptz not null default now(),
  completed_at timestamptz
);
create index source_runs_source_started_idx on public.source_runs(source_id, started_at desc);

create table public.job_entities (
  entity_id text primary key,
  title text not null,
  company text not null,
  city_id text,
  location_display text,
  role_family text,
  seniority text,
  status text not null default 'active' check (status in ('active','closed','needs_verification')),
  canonical_url text,
  current_version integer not null default 1,
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  closed_at timestamptz
);
create index job_entities_active_role_city_idx on public.job_entities(status, role_family, city_id)
  where status = 'active';

create table public.job_entity_sources (
  entity_id text not null references public.job_entities(entity_id) on delete cascade,
  source_id text not null references public.sources(source_id) on delete cascade,
  external_id text not null,
  source_url text,
  apply_url text,
  requisition_id text,
  content_hash text,
  payload jsonb not null default '{}'::jsonb,
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  primary key (source_id, external_id)
);
create index job_entity_sources_entity_idx on public.job_entity_sources(entity_id);
create index job_entity_sources_requisition_idx on public.job_entity_sources(requisition_id)
  where requisition_id is not null;

create table public.profiles (
  user_id uuid primary key references auth.users(id) on delete cascade,
  display_name text,
  onboarding_status text not null default 'not_started'
    check (onboarding_status in ('not_started','in_progress','complete')),
  profile_version integer not null default 0 check (profile_version >= 0),
  target jsonb not null default '{"roles":[],"locations":[],"level":""}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.career_vaults (
  vault_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  version integer not null check (version > 0),
  vault jsonb not null,
  content_hash text not null,
  created_at timestamptz not null default now(),
  unique (user_id, version)
);
create index career_vaults_user_idx on public.career_vaults(user_id);

create table public.career_facts (
  fact_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  evidence_id text not null,
  section text not null,
  heading text,
  fact_text text not null,
  tags jsonb not null default '[]'::jsonb,
  provenance jsonb not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (user_id, evidence_id)
);
create index career_facts_user_idx on public.career_facts(user_id);

create table public.profile_uploads (
  upload_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  storage_path text not null,
  original_name text not null,
  content_type text not null,
  byte_size bigint not null check (byte_size between 1 and 10485760),
  sha256 text not null,
  status text not null default 'uploaded' check (status in ('uploaded','parsed','rejected','deleted')),
  created_at timestamptz not null default now(),
  unique (upload_id, user_id)
);
create index profile_uploads_user_idx on public.profile_uploads(user_id);

create table public.onboarding_sessions (
  session_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  upload_id uuid,
  status text not null check (status in ('extracting','needs_clarification','review_ready','confirmed','failed')),
  input_kind text not null check (input_kind in ('prompt','cv')),
  source_name text,
  extracted jsonb not null default '{}'::jsonb,
  missing_fields jsonb not null default '[]'::jsonb,
  next_questions jsonb not null default '[]'::jsonb,
  error jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (session_id, user_id),
  foreign key (upload_id, user_id) references public.profile_uploads(upload_id, user_id) on delete set null (upload_id)
);
create index onboarding_sessions_user_updated_idx on public.onboarding_sessions(user_id, updated_at desc);
create index onboarding_sessions_upload_idx on public.onboarding_sessions(upload_id) where upload_id is not null;

create table public.onboarding_messages (
  message_id bigint generated always as identity primary key,
  session_id uuid not null references public.onboarding_sessions(session_id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null check (role in ('user','assistant','system')),
  content text not null,
  created_at timestamptz not null default now(),
  foreign key (session_id, user_id) references public.onboarding_sessions(session_id, user_id) on delete cascade
);
create index onboarding_messages_session_idx on public.onboarding_messages(session_id, message_id);
create index onboarding_messages_user_idx on public.onboarding_messages(user_id);

create table public.user_job_matches (
  user_id uuid not null references auth.users(id) on delete cascade,
  entity_id text not null references public.job_entities(entity_id) on delete cascade,
  profile_version integer not null,
  score smallint not null check (score between 0 and 100),
  bucket text not null check (bucket in ('A','B','C')),
  reasons jsonb not null default '[]'::jsonb,
  blockers jsonb not null default '[]'::jsonb,
  computed_at timestamptz not null default now(),
  primary key (user_id, entity_id, profile_version)
);
create index user_job_matches_user_rank_idx on public.user_job_matches(user_id, profile_version, score desc);
create index user_job_matches_entity_idx on public.user_job_matches(entity_id);

create table public.background_tasks (
  task_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid references auth.users(id) on delete cascade,
  onboarding_session_id uuid references public.onboarding_sessions(session_id) on delete cascade,
  kind text not null,
  status text not null check (status in ('queued','running','succeeded','partial','failed','cancelled')),
  phase text not null,
  progress smallint not null default 0 check (progress between 0 and 100),
  snapshot jsonb not null default '{}'::jsonb,
  result jsonb,
  error jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (task_id, user_id),
  foreign key (onboarding_session_id, user_id) references public.onboarding_sessions(session_id, user_id) on delete cascade
);
create index background_tasks_user_active_idx on public.background_tasks(user_id, updated_at desc)
  where status in ('queued','running');
create index background_tasks_onboarding_session_idx on public.background_tasks(onboarding_session_id)
  where onboarding_session_id is not null;

create table public.task_events (
  event_id bigint generated always as identity primary key,
  task_id uuid not null references public.background_tasks(task_id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  sequence integer not null check (sequence > 0),
  event_type text not null,
  phase text not null,
  progress smallint not null check (progress between 0 and 100),
  payload jsonb not null default '{}'::jsonb,
  occurred_at timestamptz not null default now(),
  unique (task_id, sequence),
  foreign key (task_id, user_id) references public.background_tasks(task_id, user_id) on delete cascade
);
create index task_events_user_event_idx on public.task_events(user_id, event_id);
create index task_events_task_sequence_idx on public.task_events(task_id, sequence);

create table public.resume_artifacts (
  artifact_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  entity_id text not null references public.job_entities(entity_id) on delete restrict,
  profile_version integer not null,
  status text not null check (status in ('preparing','change_review','accepted','rejected','rendered','failed')),
  storage_path text,
  manifest jsonb not null default '{}'::jsonb,
  content_hash text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (artifact_id, user_id)
);
create index resume_artifacts_user_updated_idx on public.resume_artifacts(user_id, updated_at desc);
create index resume_artifacts_entity_idx on public.resume_artifacts(entity_id);

create table public.applications (
  application_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  entity_id text not null references public.job_entities(entity_id) on delete restrict,
  artifact_id uuid,
  state text not null check (state in ('shortlisted','preparing','ready_for_review','applying','submitted','replied','interview','offer','rejected','withdrawn')),
  receipt jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (application_id, user_id),
  foreign key (artifact_id, user_id) references public.resume_artifacts(artifact_id, user_id) on delete set null (artifact_id)
);
create index applications_user_state_idx on public.applications(user_id, state, updated_at desc);
create index applications_entity_idx on public.applications(entity_id);
create index applications_artifact_idx on public.applications(artifact_id) where artifact_id is not null;

create table public.application_answers (
  answer_id uuid primary key default extensions.gen_random_uuid(),
  application_id uuid not null references public.applications(application_id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  field_key text not null,
  answer text not null,
  approved_at timestamptz,
  created_at timestamptz not null default now(),
  unique (application_id, field_key),
  foreign key (application_id, user_id) references public.applications(application_id, user_id) on delete cascade
);
create index application_answers_user_idx on public.application_answers(user_id);

create table public.notifications (
  notification_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  entity_id text references public.job_entities(entity_id) on delete cascade,
  channel text not null,
  version integer not null default 1,
  payload jsonb not null default '{}'::jsonb,
  sent_at timestamptz,
  created_at timestamptz not null default now()
);
create index notifications_user_idx on public.notifications(user_id, created_at desc);
create index notifications_entity_idx on public.notifications(entity_id) where entity_id is not null;

create table public.dispositions (
  disposition_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  entity_id text not null references public.job_entities(entity_id) on delete cascade,
  disposition text not null,
  note text,
  created_at timestamptz not null default now()
);
create index dispositions_user_entity_idx on public.dispositions(user_id, entity_id);

create table public.outcome_events (
  outcome_id uuid primary key default extensions.gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  application_id uuid not null references public.applications(application_id) on delete cascade,
  event_type text not null,
  payload jsonb not null default '{}'::jsonb,
  occurred_at timestamptz not null default now(),
  foreign key (application_id, user_id) references public.applications(application_id, user_id) on delete cascade
);
create index outcome_events_user_idx on public.outcome_events(user_id, occurred_at desc);
create index outcome_events_application_idx on public.outcome_events(application_id, occurred_at);

-- Authenticated users may read the shared corpus; only the backend service writes it.
alter table public.sources enable row level security;
alter table public.source_runs enable row level security;
alter table public.job_entities enable row level security;
alter table public.job_entity_sources enable row level security;

create policy sources_authenticated_read on public.sources for select to authenticated using (true);
create policy source_runs_authenticated_read on public.source_runs for select to authenticated using (true);
create policy job_entities_authenticated_read on public.job_entities for select to authenticated using (true);
create policy job_entity_sources_authenticated_read on public.job_entity_sources for select to authenticated using (true);

revoke all on public.sources, public.source_runs, public.job_entities, public.job_entity_sources from anon;
grant select on public.sources, public.source_runs, public.job_entities, public.job_entity_sources to authenticated;
grant all on public.sources, public.source_runs, public.job_entities, public.job_entity_sources to service_role;

-- Each private table gets explicit CRUD policies. WITH CHECK prevents ownership reassignment.
do $policy$
declare table_name text;
begin
  foreach table_name in array array[
    'profiles','career_vaults','career_facts','profile_uploads','onboarding_sessions',
    'onboarding_messages','user_job_matches','background_tasks','task_events','resume_artifacts',
    'applications','application_answers','notifications','dispositions','outcome_events'
  ] loop
    execute format('alter table public.%I enable row level security', table_name);
    execute format('create policy %I on public.%I for select to authenticated using ((select auth.uid()) = user_id)', table_name || '_select_own', table_name);
    execute format('create policy %I on public.%I for insert to authenticated with check ((select auth.uid()) = user_id)', table_name || '_insert_own', table_name);
    execute format('create policy %I on public.%I for update to authenticated using ((select auth.uid()) = user_id) with check ((select auth.uid()) = user_id)', table_name || '_update_own', table_name);
    execute format('create policy %I on public.%I for delete to authenticated using ((select auth.uid()) = user_id)', table_name || '_delete_own', table_name);
    execute format('revoke all on public.%I from anon', table_name);
    execute format('grant select, insert, update, delete on public.%I to authenticated', table_name);
    execute format('grant all on public.%I to service_role', table_name);
  end loop;
end
$policy$;

grant usage, select on all sequences in schema public to authenticated, service_role;

-- Private CV and generated-artifact buckets. API validation additionally checks magic bytes.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values
  ('source-cvs', 'source-cvs', false, 10485760, array['application/pdf','application/vnd.openxmlformats-officedocument.wordprocessingml.document']),
  ('resume-artifacts', 'resume-artifacts', false, 15728640, array['application/pdf','text/html','application/json'])
on conflict (id) do update set
  public = excluded.public,
  file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;

create policy storage_select_own on storage.objects for select to authenticated
using (bucket_id in ('source-cvs','resume-artifacts') and (storage.foldername(name))[1] = (select auth.uid())::text);
create policy storage_insert_own on storage.objects for insert to authenticated
with check (bucket_id in ('source-cvs','resume-artifacts') and (storage.foldername(name))[1] = (select auth.uid())::text);
create policy storage_update_own on storage.objects for update to authenticated
using (bucket_id in ('source-cvs','resume-artifacts') and (storage.foldername(name))[1] = (select auth.uid())::text)
with check (bucket_id in ('source-cvs','resume-artifacts') and (storage.foldername(name))[1] = (select auth.uid())::text);
create policy storage_delete_own on storage.objects for delete to authenticated
using (bucket_id in ('source-cvs','resume-artifacts') and (storage.foldername(name))[1] = (select auth.uid())::text);

-- Private Realtime Broadcast: one topic per user, snapshot stays authoritative on reconnect.
create or replace function public.broadcast_task_event()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform realtime.send(
    to_jsonb(new),
    'task_event',
    'user:' || new.user_id::text || ':tasks',
    true
  );
  return new;
end;
$$;

create trigger broadcast_task_event_after_insert
after insert on public.task_events
for each row execute function public.broadcast_task_event();

create policy realtime_task_broadcast_receive on realtime.messages
for select to authenticated
using (
  (select realtime.topic()) = 'user:' || (select auth.uid())::text || ':tasks'
  and realtime.messages.extension = 'broadcast'
);

revoke all on function public.broadcast_task_event() from public, anon, authenticated;
grant execute on function public.broadcast_task_event() to service_role;
