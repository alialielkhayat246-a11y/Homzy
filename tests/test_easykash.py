"""EasyKash gateway: signature, mobile format, checkout request, callback + settle rules.
No network: EasyKash and the database RPC are mocked."""
import unittest
from unittest.mock import Mock, patch

from backend import config, payments

INTENT = "3f2b8c1e-1d2a-4b5c-9e8f-0123456789ab"
# The docs' own example (Callback Response Verification page).
DOC_SECRET = "da9fe30575517d987762a859842b5631"
DOC_FIELDS = {"ProductCode": "EDV4471", "Amount": "11.00", "ProductType": "Direct Pay",
              "PaymentMethod": "Cash Through Fawry", "status": "PAID", "easykashRef": "2911105009",
              "customerReference": "TEST11111",
              "signatureHash": "0bd9ce502950ffa358314c170dace42e7ba3e0c776f5a32eb15c3d496bc9c294835036dd90d4f287233b800c9bde2f6591b6b8a1f675b6bfe64fd799da29d1d0"}


def signed(fields, secret=DOC_SECRET):
    import hashlib, hmac
    data = "".join(str(fields[k]) for k in payments._EK_SIGNED)
    return {**fields, "signatureHash": hmac.new(secret.encode(), data.encode(), hashlib.sha512).hexdigest()}


class EasyKashTests(unittest.TestCase):
    def setUp(self):
        self.p = [patch.object(config, "EASYKASH_HMAC_SECRET", DOC_SECRET),
                  patch.object(config, "EASYKASH_API_KEY", "test-key"),
                  patch.object(config, "PAYMENT_PROVIDER", "easykash")]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_signature_matches_docs_example(self):
        self.assertTrue(payments.easykash_signature_ok(DOC_FIELDS))

    def test_signature_rejects_tampered_amount(self):
        self.assertFalse(payments.easykash_signature_ok({**DOC_FIELDS, "Amount": "1.00"}))

    def test_signature_rejects_missing_hash(self):
        self.assertFalse(payments.easykash_signature_ok({k: v for k, v in DOC_FIELDS.items() if k != "signatureHash"}))

    def test_enabled_needs_both_keys(self):
        self.assertTrue(payments.enabled())
        with patch.object(config, "EASYKASH_HMAC_SECRET", ""):
            self.assertFalse(payments.enabled())

    def test_mobile_formats(self):
        self.assertEqual(payments._ek_mobile("+201012345678"), "01012345678")
        self.assertEqual(payments._ek_mobile("201012345678"), "01012345678")
        self.assertEqual(payments._ek_mobile("01012345678"), "01012345678")
        self.assertEqual(payments._ek_mobile("1012345678"), "01012345678")
        self.assertEqual(payments._ek_mobile(""), "01000000000")

    def test_checkout_request_and_redirect(self):
        resp = Mock(status_code=200, content=b"x", ok=True)
        resp.json.return_value = {"redirectUrl": "https://www.easykash.net/DirectPayV1/ABC123"}
        with patch("requests.post", return_value=resp) as post:
            out = payments._easykash_checkout(INTENT, 299.0, "EGP", "علي", "a@b.com", "+201012345678")
        self.assertEqual(out, {"ok": True, "checkout_url": "https://www.easykash.net/DirectPayV1/ABC123", "intent_id": INTENT})
        url, kw = post.call_args[0][0], post.call_args[1]
        self.assertTrue(url.endswith("/api/directpayv1/pay"))
        self.assertEqual(kw["headers"]["authorization"], "test-key")
        b = kw["json"]
        self.assertEqual((b["amount"], b["currency"], b["customerReference"], b["mobile"]), (299.0, "EGP", INTENT, "01012345678"))
        self.assertTrue(b["redirectUrl"].endswith("/pay/return"))

    def test_installments_rule(self):
        f = payments.easykash_installments_for
        self.assertTrue(f("subscription", {"plan": "basic", "cycle": "yearly"}, 2490))
        self.assertFalse(f("subscription", {"plan": "basic", "cycle": "monthly"}, 249))
        self.assertTrue(f("subscription", {"plan": "team", "cycle": "monthly"}, 1999))   # ≥ 1500
        self.assertFalse(f("ai_credits", {"pack": "p500"}, 199))
        self.assertTrue(f("booking", {}, 4200))

    def test_checkout_adds_installment_options_only_when_asked(self):
        resp = Mock(status_code=200, content=b"x", ok=True)
        resp.json.return_value = {"redirectUrl": "https://www.easykash.net/DirectPayV1/X"}
        with patch("requests.post", return_value=resp) as post:
            payments._easykash_checkout(INTENT, 249.0, "EGP", "x", "a@b.com", "", installments=False)
            small = post.call_args[1]["json"]["paymentOptions"]
            payments._easykash_checkout(INTENT, 2490.0, "EGP", "x", "a@b.com", "", installments=True)
            big = post.call_args[1]["json"]["paymentOptions"]
        self.assertEqual(small, [2, 4, 5, 6, 31])
        self.assertEqual(big[:5], [2, 4, 5, 6, 31])
        for i in (8, 9, 10, 17, 21, 22, 23):
            self.assertIn(i, big)

    def test_checkout_error_is_reported(self):
        resp = Mock(status_code=401, content=b"x", ok=False, text="unauthorized")
        resp.json.return_value = {"message": "unauthorized"}
        with patch("requests.post", return_value=resp):
            out = payments._easykash_checkout(INTENT, 299.0, "EGP", "x", "a@b.com", "")
        self.assertFalse(out["ok"]); self.assertEqual(out["error"], "easykash_error")

    def test_callback_ping_answers_ok(self):
        self.assertEqual(payments.handle_easykash_callback({}), {"ok": True, "ping": True})

    def test_callback_bad_signature_does_not_settle(self):
        f = {**signed({**DOC_FIELDS, "customerReference": INTENT}), "Amount": "999"}
        with patch.object(payments, "easykash_confirm_and_settle") as settle:
            out = payments.handle_easykash_callback(f)
        self.assertEqual(out["error"], "bad_signature"); settle.assert_not_called()

    def test_callback_valid_confirms_then_settles(self):
        f = signed({**DOC_FIELDS, "customerReference": INTENT, "Amount": "299.00"})
        with patch.object(payments, "easykash_inquire", return_value={"status": "PAID", "Amount": "305.50", "easykashRef": "EK1"}), \
             patch.object(payments, "_rpc", return_value={"ok": True}) as rpc:
            out = payments.handle_easykash_callback(f)
        self.assertTrue(out["settled"])
        fn, args = rpc.call_args[0]
        self.assertEqual(fn, "pay_settle_checked")
        self.assertEqual((args["p_intent"], args["p_provider"], args["p_paid"], args["p_provider_ref"]), (INTENT, "easykash", 305.5, "EK1"))

    def test_inquiry_not_paid_does_not_settle(self):
        with patch.object(payments, "easykash_inquire", return_value={"status": "NEW", "voucher": "123456"}), \
             patch.object(payments, "_rpc") as rpc:
            out = payments.easykash_confirm_and_settle(INTENT)
        self.assertEqual((out["status"], out["settled"], out["voucher"]), ("NEW", False, "123456")); rpc.assert_not_called()

    def test_bad_reference_rejected_without_calling_easykash(self):
        with patch.object(payments, "easykash_inquire") as inq:
            out = payments.easykash_confirm_and_settle("'; drop table x;--")
        self.assertEqual(out["error"], "bad_reference"); inq.assert_not_called()


if __name__ == "__main__":
    unittest.main()
