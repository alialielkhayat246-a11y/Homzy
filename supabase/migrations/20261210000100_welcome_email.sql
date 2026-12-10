-- Welcome email: sent once to each new account after it picks a role (/welcome).
-- welcome_sent_at is the "already sent" marker; claim/release make it race-safe.

alter table public.profiles add column if not exists welcome_sent_at timestamptz;

-- existing accounts were never meant to get a welcome email
update public.profiles set welcome_sent_at = now() where welcome_sent_at is null;

-- Atomically claim the right to send this user's welcome email (once, ever).
-- Returns the details the email needs, or ok=false if already sent / not onboarded.
create or replace function public.claim_welcome_email()
returns jsonb language plpgsql security definer set search_path = public as $$
declare uid uuid := auth.uid(); r record;
begin
  if uid is null then return jsonb_build_object('ok',false,'error','not_authenticated'); end if;
  update public.profiles p set welcome_sent_at = now()
   where p.id = uid and p.welcome_sent_at is null and p.onboarded
  returning p.full_name, p.role, coalesce(nullif(p.email,''), (select u.email from auth.users u where u.id = uid)) as email
  into r;
  if not found then return jsonb_build_object('ok',false,'error','already_sent'); end if;
  return jsonb_build_object('ok',true,'name',r.full_name,'role',r.role,'email',r.email);
end $$;

-- Undo a claim when the email could not actually be sent (so a later visit retries).
create or replace function public.release_welcome_email()
returns void language sql security definer set search_path = public as $$
  update public.profiles set welcome_sent_at = null
   where id = auth.uid() and welcome_sent_at > now() - interval '10 minutes';
$$;

revoke all on function public.claim_welcome_email() from public, anon;
revoke all on function public.release_welcome_email() from public, anon;
grant execute on function public.claim_welcome_email() to authenticated;
grant execute on function public.release_welcome_email() to authenticated;
