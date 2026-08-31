-- Remote/MMO opportunities are a shared corpus, separate from job postings.
-- The backend worker owns discovery writes; users only own their personal actions.

create table public.income_opportunities (
  opportunity_id text primary key,
  source text not null,
  external_id text not null,
  platform text not null,
  opportunity_type text not null,
  title text not null,
  location text not null default 'Remote',
  description text not null,
  url text not null,
  status text not null default 'active'
    check (status in ('active','blocked','closed')),
  compensation_text text,
  payout_days_min integer check (payout_days_min is null or payout_days_min >= 0),
  payout_days_max integer check (
    payout_days_max is null or payout_days_max >= 0
    and (payout_days_min is null or payout_days_max >= payout_days_min)
  ),
  payment_methods jsonb not null default '[]'::jsonb
    check (jsonb_typeof(payment_methods) = 'array'),
  kyc_required boolean not null default false,
  qualification_required boolean not null default false,
  region_eligible text not null default 'needs_verification'
    check (region_eligible in ('vietnam','global','needs_verification')),
  trust_level text not null default 'unknown'
    check (trust_level in ('official','user_shared','unknown')),
  risk_flags jsonb not null default '[]'::jsonb
    check (jsonb_typeof(risk_flags) = 'array'),
  matched_skills jsonb not null default '[]'::jsonb
    check (jsonb_typeof(matched_skills) = 'array'),
  reasons jsonb not null default '[]'::jsonb
    check (jsonb_typeof(reasons) = 'array'),
  score smallint not null default 0 check (score between 0 and 100),
  bucket text not null default 'C' check (bucket in ('A','B','C')),
  content_hash text not null,
  metadata jsonb not null default '{}'::jsonb
    check (jsonb_typeof(metadata) = 'object'),
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  last_changed_at timestamptz not null default now(),
  unique (source, external_id)
);

create index income_opportunities_shortlist_idx
  on public.income_opportunities(status, bucket, score desc);
create index income_opportunities_payout_idx
  on public.income_opportunities(status, payout_days_max, score desc);

create table public.income_source_runs (
  run_id uuid primary key default extensions.gen_random_uuid(),
  source text not null,
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  status text not null check (status in ('running','success','partial','failed')),
  fetched_count integer not null default 0 check (fetched_count >= 0),
  warnings jsonb not null default '[]'::jsonb
    check (jsonb_typeof(warnings) = 'array'),
  error text
);
create index income_source_runs_latest_idx
  on public.income_source_runs(source, started_at desc);

create table public.income_opportunity_actions (
  user_id uuid not null references auth.users(id) on delete cascade,
  opportunity_id text not null references public.income_opportunities(opportunity_id) on delete cascade,
  state text not null check (state in ('saved','applying','applied','paid','dismissed')),
  note text,
  updated_at timestamptz not null default now(),
  primary key (user_id, opportunity_id)
);
create index income_opportunity_actions_user_state_idx
  on public.income_opportunity_actions(user_id, state, updated_at desc);

alter table public.income_opportunities enable row level security;
alter table public.income_source_runs enable row level security;
alter table public.income_opportunity_actions enable row level security;

create policy income_opportunities_authenticated_read
  on public.income_opportunities for select to authenticated using (true);
create policy income_source_runs_authenticated_read
  on public.income_source_runs for select to authenticated using (true);

create policy income_actions_select_own
  on public.income_opportunity_actions for select to authenticated
  using ((select auth.uid()) = user_id);
create policy income_actions_insert_own
  on public.income_opportunity_actions for insert to authenticated
  with check ((select auth.uid()) = user_id);
create policy income_actions_update_own
  on public.income_opportunity_actions for update to authenticated
  using ((select auth.uid()) = user_id)
  with check ((select auth.uid()) = user_id);
create policy income_actions_delete_own
  on public.income_opportunity_actions for delete to authenticated
  using ((select auth.uid()) = user_id);

revoke all on public.income_opportunities, public.income_source_runs,
  public.income_opportunity_actions from anon, authenticated;
grant select on public.income_opportunities, public.income_source_runs to authenticated;
grant select, insert, update, delete on public.income_opportunity_actions to authenticated;
grant all on public.income_opportunities, public.income_source_runs,
  public.income_opportunity_actions to service_role;
