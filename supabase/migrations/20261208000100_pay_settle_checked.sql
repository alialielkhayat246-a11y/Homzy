-- Settle a payment intent for gateways other than Paymob (EasyKash first), with the
-- checks the gateway can't do for us:
--   * the intent exists and is still open (idempotent: a repeat returns already=true)
--   * the amount the gateway says was paid is at least the intent's amount
--     (EasyKash can add its fees on the buyer, so it may be higher — never lower)
--   * the provider is recorded as the real one, not 'paymob'
-- Key-gated like pay_settle: only the backend (with PUSH_CRON_TOKEN) can call it.
create or replace function public.pay_settle_checked(p_key text, p_intent uuid, p_provider_ref text,
                                                     p_provider text, p_paid numeric)
returns jsonb language plpgsql security definer set search_path = public as $$
declare pi record;
begin
  if not public._check_cron_key(p_key) then raise exception 'forbidden'; end if;
  select * into pi from pay_intents where id = p_intent;
  if not found then return jsonb_build_object('ok', false, 'error', 'intent_not_found'); end if;
  if pi.status = 'paid' then return jsonb_build_object('ok', true, 'already', true); end if;
  if p_paid is null or p_paid + 0.01 < pi.amount then
    return jsonb_build_object('ok', false, 'error', 'amount_mismatch', 'expected', pi.amount, 'paid', p_paid);
  end if;
  update pay_intents set provider = p_provider where id = p_intent;
  return public._pay_settle_core(p_intent, p_provider_ref, p_provider);
end $$;

revoke all on function public.pay_settle_checked(text, uuid, text, text, numeric) from public;
grant execute on function public.pay_settle_checked(text, uuid, text, text, numeric) to anon, authenticated;
