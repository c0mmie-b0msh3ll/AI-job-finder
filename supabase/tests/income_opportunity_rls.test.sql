begin;

create extension if not exists pgtap with schema extensions;
select plan(7);

insert into auth.users (id, aud, role, email, encrypted_password, email_confirmed_at, raw_app_meta_data, raw_user_meta_data, created_at, updated_at)
values
  ('33333333-3333-4333-8333-333333333333', 'authenticated', 'authenticated', 'income-one@example.test', '', now(), '{}', '{}', now(), now()),
  ('44444444-4444-4444-8444-444444444444', 'authenticated', 'authenticated', 'income-two@example.test', '', now(), '{}', '{}', now(), now());

insert into public.income_opportunities(
  opportunity_id, source, external_id, platform, opportunity_type, title,
  description, url, content_hash
) values (
  'income-fixture', 'fixture', 'one', 'Fixture', 'ai_training', 'AI evaluation',
  'Grounded public description', 'https://example.test/opportunity', 'fixture-hash'
);

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"33333333-3333-4333-8333-333333333333","role":"authenticated"}', true);

select results_eq(
  $$select count(*)::bigint from public.income_opportunities where opportunity_id = 'income-fixture'$$,
  array[1::bigint], 'authenticated users can read the shared income corpus'
);
select throws_ok(
  $$insert into public.income_opportunities(opportunity_id,source,external_id,platform,opportunity_type,title,description,url,content_hash) values ('forbidden','x','x','x','x','x','x','https://example.test','x')$$,
  '42501', null, 'clients cannot write the shared income corpus'
);
select lives_ok(
  $$insert into public.income_opportunity_actions(user_id,opportunity_id,state) values ('33333333-3333-4333-8333-333333333333','income-fixture','saved')$$,
  'owner can save an opportunity'
);
select throws_ok(
  $$insert into public.income_opportunity_actions(user_id,opportunity_id,state) values ('44444444-4444-4444-8444-444444444444','income-fixture','saved')$$,
  '42501', null, 'cross-user action insert is blocked'
);

reset role;
insert into public.income_opportunity_actions(user_id,opportunity_id,state)
values ('44444444-4444-4444-8444-444444444444','income-fixture','applied');

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"33333333-3333-4333-8333-333333333333","role":"authenticated"}', true);

select results_eq(
  $$select count(*)::bigint from public.income_opportunity_actions$$,
  array[1::bigint], 'other users actions remain invisible'
);
update public.income_opportunity_actions set state = 'paid'
where user_id = '44444444-4444-4444-8444-444444444444';
select results_eq(
  $$select count(*)::bigint from public.income_opportunity_actions where state = 'paid'$$,
  array[0::bigint], 'cross-user update touches no visible rows'
);
delete from public.income_opportunity_actions
where user_id = '44444444-4444-4444-8444-444444444444';
select results_eq(
  $$select count(*)::bigint from public.income_opportunity_actions where user_id = '44444444-4444-4444-8444-444444444444'$$,
  array[0::bigint], 'cross-user delete cannot reveal or remove the other row'
);

select * from finish();
rollback;
