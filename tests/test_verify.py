import unittest

from solana_pay_verify.base58 import b58encode
from solana_pay_verify.verify import (
    TOKEN_2022_PROGRAM,
    amount_status,
    is_finalized,
    memo_order_ids,
    parse_payment,
)
from tests.helpers import (
    MINT,
    OTHER,
    PAYER,
    RECIP_ATA,
    RECIPIENT,
    T0,
    Env,
    fake_sig,
    make_cfg,
    sol_tx,
    usdc_tx,
)


class ParsePayment(unittest.TestCase):
    cfg = make_cfg()

    def test_sol(self):
        p = parse_payment(sol_tx(100_000_000), self.cfg, "SOL")
        self.assertEqual(p["amount"], 100_000_000)
        self.assertEqual(p["payer"], PAYER)
        self.assertIsNone(parse_payment(sol_tx(100_000_000), self.cfg, "USDC"))

    def test_sol_wrong_recipient_or_failed(self):
        self.assertIsNone(parse_payment(sol_tx(5, recipient=OTHER), self.cfg, "SOL"))
        self.assertIsNone(parse_payment(sol_tx(5, err={"InstructionError": [0, "x"]}), self.cfg, "SOL"))

    def test_usdc(self):
        p = parse_payment(usdc_tx(15_000_000), self.cfg, "USDC")
        self.assertEqual((p["amount"], p["mint"]), (15_000_000, MINT))

    def test_usdc_wrong_mint_owner(self):
        self.assertIsNone(parse_payment(usdc_tx(15_000_000, mint="FakeMint11111111111111111111111111111111"), self.cfg, "USDC"))
        self.assertIsNone(parse_payment(usdc_tx(15_000_000, owner=OTHER), self.cfg, "USDC"))

    def test_token_2022_transfer_checked(self):
        tx = usdc_tx(15_000_000, token_program=TOKEN_2022_PROGRAM)
        p = parse_payment(tx, self.cfg, "USDC")
        self.assertEqual(p["amount"], 15_000_000)
        self.assertEqual(tx["transaction"]["message"]["instructions"][0]["programId"], TOKEN_2022_PROGRAM)
        self.assertEqual(tx["transaction"]["message"]["instructions"][0]["parsed"]["type"], "transferChecked")

    def test_memo_ids_anchored(self):
        self.assertEqual(memo_order_ids(sol_tx(1, memo="pay ORD-ABCDE234 thanks")), ["ORD-ABCDE234"])
        self.assertEqual(memo_order_ids(sol_tx(1, memo="ORD-ABCDE234")), ["ORD-ABCDE234"])
        self.assertEqual(memo_order_ids(sol_tx(1, memo="FOOORD-ABCDE234")), [])
        self.assertEqual(memo_order_ids(sol_tx(1, memo="ORD-ABCDE234X")), ["ORD-ABCDE234X"])
        self.assertNotIn("ORD-ABCDE234", memo_order_ids(sol_tx(1, memo="ORD-ABCDE234X")))
        self.assertEqual(memo_order_ids(sol_tx(1, memo="prefix-ORD-ABCDE234-suffix")), [])
        self.assertEqual(memo_order_ids(sol_tx(1)), [])
        # Generic prefix: ORD-1 must not match ORD-12
        self.assertEqual(memo_order_ids(sol_tx(1, memo="ORD-12")), ["ORD-12"])
        self.assertNotIn("ORD-1", memo_order_ids(sol_tx(1, memo="ORD-12")))
        self.assertEqual(memo_order_ids(sol_tx(1, memo="ORD-1")), ["ORD-1"])

    def test_both_memo_program_ids(self):
        from solana_pay_verify.verify import MEMO_PROGRAMS
        v1 = "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo"
        v2 = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
        self.assertEqual(MEMO_PROGRAMS, {v1, v2})
        raw = sol_tx(1)
        raw["transaction"]["message"]["instructions"].append(
            {"programId": v1, "data": b58encode(b"ORD-ZZZZZ222")})
        self.assertEqual(memo_order_ids(raw), ["ORD-ZZZZZ222"])
        raw2 = sol_tx(1)
        raw2["transaction"]["message"]["instructions"].append(
            {"programId": v2, "data": b58encode(b"ORD-YYYYY111")})
        self.assertEqual(memo_order_ids(raw2), ["ORD-YYYYY111"])

    def test_amount_status(self):
        self.assertEqual(amount_status(4, 5), "underpaid")
        self.assertEqual(amount_status(5, 5), "exact")
        self.assertEqual(amount_status(6, 5), "overpaid")

    def test_is_finalized(self):
        self.assertTrue(is_finalized({"confirmationStatus": "finalized"}))
        self.assertFalse(is_finalized({"confirmationStatus": "confirmed"}))
        self.assertFalse(is_finalized({"confirmationStatus": "processed"}))
        self.assertFalse(is_finalized({}))  # missing means not finalized
        self.assertFalse(is_finalized({"confirmationStatus": None}))


class ReferencePath(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.addCleanup(self.e.store.db.close)

    def pay(self, o, n=1, tx=None, status="finalized", **kw):
        sig = fake_sig(n)
        self.e.rpc.add(sig, tx, [o["reference"], RECIP_ATA], status=status)
        return sig

    def test_usdc_reference_paid(self):
        o = self.e.order(cur="USDC")
        sig = self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 1)
        row = self.e.store.get_order(o["id"])
        self.assertEqual((row["status"], row["signature"], row["match_method"]), ("paid", sig, "reference"))
        self.assertEqual(row["amount_status"], "exact")
        self.assertEqual(self.e.paid, [o["id"]])

    def test_sol_reference_paid_overpay_ok(self):
        o = self.e.order(amount=100_000_000, cur="SOL")
        self.pay(o, tx=sol_tx(o["amount_atomic"] + 12345, reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 1)
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "paid")
        self.assertEqual(row["amount_status"], "overpaid")
        self.assertEqual(row["overpayment_atomic"], 12345)

    def test_token_2022_reference_paid(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"], token_program=TOKEN_2022_PROGRAM))
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")

    def test_underpaid_not_accepted(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"] - 1, reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 0)
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "reference")
        self.assertEqual(row["amount_status"], "underpaid")
        self.assertIn("underpaid", row["note"])

    def test_wrong_mint_wrong_recipient_failed_tx_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, 1, usdc_tx(o["amount_atomic"], reference=o["reference"], mint="Fake111111111111111111111111111111111111"))
        self.pay(o, 2, usdc_tx(o["amount_atomic"], reference=o["reference"], owner=OTHER))
        self.pay(o, 3, usdc_tx(o["amount_atomic"], reference=o["reference"], err={"InstructionError": [0, "x"]}))
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_sol_paid_for_usdc_order_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=sol_tx(10**9, reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 0)

    def test_not_finalized_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"]), status="confirmed")
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_missing_confirmation_status_is_not_finalized(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"]), status=None)
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")
        # once the status is present and finalized, the same sig is accepted
        self.e.rpc.sigs[o["reference"]][0]["confirmationStatus"] = "finalized"
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")

    def test_payment_before_order_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"], block_time=T0 - 3600))
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_late_payment_needs_review(self):
        o = self.e.order(cur="USDC")
        late = o["expires_at"] + 10
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"], block_time=late))
        self.e.now = late + 5
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "needs_review")
        self.assertEqual(self.e.paid, [])

    def test_reference_must_be_in_tx_keys(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"]))  # indexed under reference but key absent
        self.assertEqual(self.e.v.run_once(), 0)

    def test_idempotent_and_signature_single_use(self):
        o1, o2 = self.e.order(cur="USDC"), self.e.order(cur="USDC")
        sig = fake_sig(1)
        tx = usdc_tx(o1["amount_atomic"], reference=o1["reference"])
        tx["transaction"]["message"]["accountKeys"] += [{"pubkey": o2["reference"], "signer": False, "writable": False}]
        self.e.rpc.add(sig, tx, [o1["reference"], o2["reference"], RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.v.run_once(), 0)
        statuses = sorted(self.e.store.get_order(o["id"])["status"] for o in (o1, o2))
        self.assertEqual(statuses, ["paid", "pending"])
        self.assertEqual(len(self.e.paid), 1)
        self.assertEqual(self.e.store.q("SELECT COUNT(*) c FROM payments")[0]["c"], 1)

    def test_settle_direct_double_use(self):
        o = self.e.order(cur="USDC")
        s = self.e.store
        self.assertTrue(s.settle(o["id"], "SIG", 1, MINT, PAYER, T0, "reference", T0, amount_status="exact"))
        self.assertFalse(s.settle(o["id"], "SIG", 1, MINT, PAYER, T0, "reference", T0, amount_status="exact"))


class MemoPath(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.addCleanup(self.e.store.db.close)

    def test_memo_match(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(7), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order(o["id"])["match_method"], "memo")
        self.assertEqual(self.e.store.get_order(o["id"])["amount_status"], "exact")

    def test_memo_v1_program_id(self):
        o = self.e.order(cur="USDC")
        tx = usdc_tx(o["amount_atomic"], memo=o["id"], memo_program="Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo")
        self.e.rpc.add(fake_sig(8), tx, [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")

    def test_memo_underpaid_not_matched(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(7), usdc_tx(o["amount_atomic"] - 1, memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "memo")
        self.assertEqual(row["amount_status"], "underpaid")
        self.assertIn("underpaid", row["note"])

    def test_memo_for_other_currency_order_not_matched(self):
        o = self.e.order(amount=100_000_000, cur="SOL")
        self.e.rpc.add(fake_sig(7), usdc_tx(10**9, memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)

    def test_memo_lookalike_id_does_not_settle(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(7), usdc_tx(o["amount_atomic"], memo=o["id"] + "X"), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_ord1_memo_does_not_settle_ord12(self):
        """Anchored memo: a payment memo of ORD-12 must not settle an order whose id is ORD-1."""
        short = self.e.order(cur="USDC", order_id="ORD-1")
        self.e.rpc.add(fake_sig(7), usdc_tx(short["amount_atomic"], memo="ORD-12"), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order("ORD-1")["status"], "pending")
        # A later exact memo still pays the short id
        self.e.rpc.add(fake_sig(8), usdc_tx(short["amount_atomic"], memo="ORD-1"), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order("ORD-1")["status"], "paid")

    def test_unfinalized_sig_does_not_advance_memo_cursor(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA], status="confirmed")
        self.assertEqual(self.e.v.run_once(), 0)
        self.e.rpc.sigs[RECIP_ATA][0]["confirmationStatus"] = "finalized"
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")

    def test_missing_status_does_not_advance_memo_cursor(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA], status=None)
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertIsNone(self.e.store.kv_get("cursor:" + RECIP_ATA))
        self.e.rpc.sigs[RECIP_ATA][0]["confirmationStatus"] = "finalized"
        self.assertEqual(self.e.v.run_once(), 1)

    def test_plain_price_without_reference_not_matched(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"]), [RECIP_ATA])  # no memo/ref
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_cursor_skips_old_and_rescan_is_idempotent(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(7), [RECIP_ATA])
        self.e.v.run_once()
        n_tx = len([c for c in self.e.rpc.calls if c[0] == "tx"])
        self.e.v.run_once()
        self.assertEqual(len([c for c in self.e.rpc.calls if c[0] == "tx"]), n_tx)
        self.e.rpc.add(fake_sig(2), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)

    def test_old_transactions_before_order_ignored(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"], memo=o["id"], block_time=T0 - 5000), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_attach_sig_without_ref_or_memo_needs_review_never_unlocks(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(9)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"]), [RECIP_ATA])
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertFalse(res["auto_accepted"])
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "pasted_sig")
        self.assertIn("no reference or memo", row["note"])
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "needs_review")

    def test_attach_sig_overpay_without_identifiers_still_not_unlocked(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(10)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"] + 10**6), [RECIP_ATA])
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertFalse(res["auto_accepted"])
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "needs_review")

    def test_attach_sig_with_reference_pays(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(11)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"], reference=o["reference"]), [RECIP_ATA])
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertTrue(res["auto_accepted"])
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")
        self.assertEqual(self.e.store.get_order(o["id"])["match_method"], "reference")

    def test_attach_sig_with_memo_underpaid_needs_review(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(12)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"] - 1, memo=o["id"]), [RECIP_ATA])
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertFalse(res["auto_accepted"])
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "memo")
        self.assertIn("underpaid", row["note"])

    def test_expiry_sweep(self):
        o = self.e.order(cur="USDC")
        self.e.now = o["expires_at"] + self.e.cfg.grace_seconds + 1
        self.e.v.run_once()
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "expired")

    def test_ata_cache_expires_and_picks_up_new_account(self):
        o = self.e.order(cur="USDC")
        self.e.cfg.ata_cache_seconds = 60
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.rpc.ata_calls, 1)
        self.e.v.run_once()
        self.assertEqual(self.e.rpc.ata_calls, 1)  # still inside the TTL
        new_ata = "8pgnNhANiX1oycZmenrxkxZRuKkzsRwHmuFJDAuzhkCC"
        self.e.rpc.atas = [RECIP_ATA, new_ata]
        self.e.rpc.add(fake_sig(3), usdc_tx(o["amount_atomic"], memo=o["id"]), [new_ata])
        self.assertEqual(self.e.v.run_once(), 0)  # cached list does not include new_ata
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")
        self.e.now += 61
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertGreaterEqual(self.e.rpc.ata_calls, 2)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")

    def test_empty_ata_list_is_not_cached(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.atas = []
        self.e.v.run_once()
        n = self.e.rpc.ata_calls
        self.assertGreaterEqual(n, 1)
        self.e.rpc.atas = [RECIP_ATA]
        self.e.rpc.add(fake_sig(4), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertGreater(self.e.rpc.ata_calls, n)



if __name__ == "__main__":
    unittest.main()
