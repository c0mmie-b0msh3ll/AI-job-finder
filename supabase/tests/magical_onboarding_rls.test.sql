begin;

create extension if not exists pgtap with schema extensions;
select plan(16);

insert into auth.users (id, aud, role, email, encrypted_password, email_confirmed_at, raw_app_meta_data, raw_user_meta_data, created_at, updated_at)
values
  ('11111111-1111-4111-8111-111111111111', 'authenticated', 'authenticated', 'one@example.test', '', now(), '{}', '{}', now(), now()),
  ('22222222-2222-4222-8222-222222222222', 'authenticated', 'authenticated', 'two@example.test', '', now(), '{}', '{}', now(), now());

insert into public.sources(source_id, name) values ('fixture', 'Fixture');
insert into public.job_entities(entity_id, title, company) values ('job-fixture', 'AI Intern', 'Fixture Co');

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);

select lives_ok(
  $$insert into public.profiles(user_id, display_name) values ('11111111-1111-4111-8111-111111111111', 'Owner')$$,
  'owner can insert their profile'
);
select throws_ok(
  $$insert into public.profiles(user_id, display_name) values ('22222222-2222-4222-8222-222222222222', 'Not owner')$$,
  '42501', null, 'cross-user insert is blocked'
);
select results_eq(
  $$select count(*)::bigint from public.profiles where user_id = '11111111-1111-4111-8111-111111111111'$$,
  array[1::bigint], 'owner can select their profile'
);

reset role;
insert into public.profiles(user_id, display_name) values ('22222222-2222-4222-8222-222222222222', 'Other owner');
set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);

update public.profiles set display_name = 'tampered' where user_id = '22222222-2222-4222-8222-222222222222';
select results_eq(
  $$select count(*)::bigint from public.profiles where display_name = 'tampered'$$,
  array[0::bigint], 'cross-user update touches no rows'
);
delete from public.profiles where user_id = '22222222-2222-4222-8222-222222222222';
select results_eq(
  $$select count(*)::bigint from public.profiles where user_id = '22222222-2222-4222-8222-222222222222'$$,
  array[0::bigint], 'other profile remains invisible after blocked delete'
);

select lives_ok(
  $$insert into public.career_facts(user_id,evidence_id,section,fact_text,provenance) values ('11111111-1111-4111-8111-111111111111','mine','Profile','Grounded fact','{"source":"test"}')$$,
  'owner can create evidence'
);
select lives_ok(
  $$insert into public.user_job_matches(user_id,entity_id,profile_version,score,bucket) values ('11111111-1111-4111-8111-111111111111','job-fixture',1,90,'A')$$,
  'owner match is permitted'
);
select lives_ok(
  $$insert into public.background_tasks(task_id,user_id,kind,status,phase) values ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa','11111111-1111-4111-8111-111111111111','match','running','scan')$$,
  'owner task is permitted'
);
select lives_ok(
  $$insert into public.task_events(task_id,user_id,sequence,event_type,phase,progress) values ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa','11111111-1111-4111-8111-111111111111',1,'candidate','scan',30)$$,
  'owner task event is permitted'
);
select lives_ok(
  $$insert into public.resume_artifacts(user_id,entity_id,profile_version,status) values ('11111111-1111-4111-8111-111111111111','job-fixture',1,'preparing')$$,
  'owner resume artifact is permitted'
);

reset role;
insert into public.career_facts(user_id,evidence_id,section,fact_text,provenance)
values ('22222222-2222-4222-8222-222222222222','theirs','Profile','Private fact','{"source":"test"}');
insert into public.user_job_matches(user_id,entity_id,profile_version,score,bucket)
values ('22222222-2222-4222-8222-222222222222','job-fixture',1,80,'A');
insert into public.background_tasks(task_id,user_id,kind,status,phase)
values ('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb','22222222-2222-4222-8222-222222222222','match','running','scan');
insert into public.task_events(task_id,user_id,sequence,event_type,phase,progress)
values ('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb','22222222-2222-4222-8222-222222222222',1,'candidate','scan',30);
insert into public.resume_artifacts(user_id,entity_id,profile_version,status)
values ('22222222-2222-4222-8222-222222222222','job-fixture',1,'preparing');

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
select results_eq($$select count(*)::bigint from public.career_facts$$, array[1::bigint], 'evidence is isolated');
select results_eq($$select count(*)::bigint from public.user_job_matches$$, array[1::bigint], 'matches are isolated');
select results_eq($$select count(*)::bigint from public.task_events$$, array[1::bigint], 'events are isolated');
select results_eq($$select count(*)::bigint from public.resume_artifacts$$, array[1::bigint], 'resume artifacts are isolated');

select lives_ok(
  $$insert into storage.objects(bucket_id,name,owner_id) values ('source-cvs','11111111-1111-4111-8111-111111111111/cv.pdf','11111111-1111-4111-8111-111111111111')$$,
  'owner can upload into their storage prefix'
);
select throws_ok(
  $$insert into storage.objects(bucket_id,name,owner_id) values ('source-cvs','22222222-2222-4222-8222-222222222222/cv.pdf','11111111-1111-4111-8111-111111111111')$$,
  '42501', null, 'cross-user storage prefix is blocked'
);

select * from finish();
rollback;
