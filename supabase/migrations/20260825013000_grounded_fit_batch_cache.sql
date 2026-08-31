-- One cache row per user/job. A new JD or Career Vault creates a new input_hash.
create table public.fit_explanations (
  user_id uuid not null references auth.users(id) on delete cascade,
  entity_id text not null references public.job_entities(entity_id) on delete cascade,
  input_hash text not null,
  job_content_hash text not null,
  vault_hash text not null,
  model text not null default '',
  provider text not null check (provider in ('groq','local_fallback')),
  explanation jsonb not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (user_id, entity_id)
);
create index fit_explanations_user_input_idx
on public.fit_explanations(user_id, input_hash);

alter table public.fit_explanations enable row level security;
create policy fit_explanations_select_own on public.fit_explanations
for select to authenticated using ((select auth.uid()) = user_id);
create policy fit_explanations_insert_own on public.fit_explanations
for insert to authenticated with check ((select auth.uid()) = user_id);
create policy fit_explanations_update_own on public.fit_explanations
for update to authenticated using ((select auth.uid()) = user_id)
with check ((select auth.uid()) = user_id);
create policy fit_explanations_delete_own on public.fit_explanations
for delete to authenticated using ((select auth.uid()) = user_id);

revoke all on public.fit_explanations from anon;
grant select, insert, update, delete on public.fit_explanations to authenticated;
grant all on public.fit_explanations to service_role;
