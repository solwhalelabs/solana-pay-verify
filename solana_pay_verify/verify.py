"""Read-only on-chain payment verification.

Matching is by Solana Pay reference key or order-ID memo ONLY. There is no amount-based matching path.
After a reference or memo match, the amount is validated and reported as underpaid, exact, or overpaid.
Underpayment goes to needs_review; exact and overpaid payments are accepted (overpayment is recorded,
never sent back). A payment with neither reference nor memo is not auto-matched.

Both paths require: an explicitly finalized signature (missing confirmationStatus means not finalized),
tx succeeded, correct recipient + mint, block time not before the order, and a signature that has never
settled an order before (enforced by a DB primary key).

SPL amounts use pre/post token balances for the recipient owner and mint, which covers classic SPL Token
and Token-2022 transferChecked (the amount checked is what the recipient actually received).
"""
import json
import re
import threading
import time

from .base58 import b58decode
from .rpc import RpcError

MEMO_PROGRAMS = {
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
    "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo",
}
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


def is_finalized(entry):
    """True only when confirmationStatus is the string 'finalized'. Missing means not finalized."""
    return entry.get("confirmationStatus") == "finalized"


def amount_status(received, expected):
    if received < expected:
        return "underpaid"
    if received > expected:
        return "overpaid"
    return "exact"


def memo_patterns(prefix):
    """Anchored patterns so PREFIX-1 is not a substring hit on PREFIX-12."""
    esc = re.escape(prefix)
    full = re.compile(rf"{esc}-[A-Z0-9]{{1,16}}")
    token = re.compile(rf"(?<![A-Za-z0-9-])({esc}-[A-Z0-9]{{1,16}})(?![A-Za-z0-9-])")
    return full, token


def memo_order_ids(tx, prefix="ORD"):
    """Order IDs found in any SPL Memo instruction (top-level or inner), both memo program ids.

    A memo matches only if the full memo text (stripped) is the order ID, or the ID
    appears as a complete token — not as a substring of a longer identifier.
    """
    full_re, token_re = memo_patterns(prefix)
    insts = list(((tx.get("transaction") or {}).get("message") or {}).get("instructions", []))
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        insts += inner.get("instructions", [])
    found = []
    for ins in insts:
        text = None
        if ins.get("program") == "spl-memo" and isinstance(ins.get("parsed"), str):
            text = ins["parsed"]
        elif ins.get("programId") in MEMO_PROGRAMS and ins.get("data"):
            try:
                text = b58decode(ins["data"]).decode("utf-8", "ignore")
            except ValueError:
                pass
        if not text:
            continue
        stripped = text.strip()
        if full_re.fullmatch(stripped):
            found.append(stripped)
        else:
            found += token_re.findall(text)
    return found


def _keys(tx):
    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in msg.get("accountKeys", [])]
    la = (tx.get("meta") or {}).get("loadedAddresses") or {}
    extra = list(la.get("writable", [])) + list(la.get("readonly", []))
    meta = tx.get("meta") or {}
    if extra and len(keys) < len(meta.get("preBalances", [])):
        keys += extra
    return keys


def parse_payment(tx, cfg, currency):
    """Net amount (atomic units) received by cfg.recipient in this tx, or None. Pure function.

    SOL: lamport balance delta of the recipient. SPL (USDC or any configured mint): token-balance
    delta for owner == recipient and mint == cfg.spl_mint, including Token-2022 transferChecked.
    """
    if not tx or not tx.get("meta") or tx["meta"].get("err") is not None:
        return None
    meta, keys = tx["meta"], _keys(tx)
    payer = keys[0] if keys else None
    if currency == "SOL":
        if cfg.recipient not in keys:
            return None
        i = keys.index(cfg.recipient)
        delta = meta["postBalances"][i] - meta["preBalances"][i]
        mint = None
    else:
        def tot(entries):
            return sum(int(e["uiTokenAmount"]["amount"]) for e in entries or []
                       if e.get("owner") == cfg.recipient and e.get("mint") == cfg.spl_mint)
        delta = tot(meta.get("postTokenBalances")) - tot(meta.get("preTokenBalances"))
        mint = cfg.spl_mint
    if delta <= 0:
        return None
    return {"amount": delta, "payer": payer, "block_time": tx.get("blockTime"), "mint": mint, "keys": keys}


class Verifier:
    def __init__(self, cfg, store, rpc, on_paid=None, log=print, clock=time.time):
        self.cfg, self.store, self.rpc, self.log, self.clock = cfg, store, rpc, log, clock
        self.on_paid = on_paid or (lambda order: None)
        self._lock = threading.Lock()
        self._last_scan = 0.0

    def _accept(self, order, sig, p, method):
        now = int(self.clock())
        bt = p["block_time"]
        if bt is None or bt < order["created_at"] - self.cfg.skew:
            return False  # payment predates the order (or has no time): never match
        reasons = []
        late = bt > order["expires_at"]
        if late:
            reasons.append("paid after order expiry; manual review")
        status = amount_status(p["amount"], order["amount_atomic"])
        under = status == "underpaid"
        if under:
            reasons.append(
                f"underpaid: received {p['amount']} < {order['amount_atomic']} atomic; manual review")
        over = max(0, p["amount"] - order["amount_atomic"])
        if status == "overpaid":
            reasons.append(f"overpaid: received {p['amount']} > {order['amount_atomic']} atomic")
        review = late or under
        note = " | ".join(reasons) or None
        ok = self.store.settle(order["id"], sig, p["amount"], p["mint"], p["payer"], bt, method, now,
                               outcome="needs_review" if review else "paid",
                               note=note,
                               overpayment_atomic=over,
                               amount_status=status)
        if ok and not review:
            fresh = self.store.get_order(order["id"])
            self.log(f"PAID {order['id']} via {method} sig={sig[:12]}.. {status}")
            self.on_paid(fresh)
            return True
        if ok and review:
            why = "underpaid" if under else "LATE"
            self.log(f"{why} payment for {order['id']}; marked needs_review")
        return False

    def check_reference(self, order):
        """Path 1. Returns True if the order became paid."""
        self.store.touch(order["id"], self.clock())
        cur = order["currency"]
        for s in self.rpc.get_signatures_for_address(order["reference"], limit=10):
            sig = s["signature"]
            if s.get("err") is not None or not is_finalized(s):
                continue
            if self.store.signature_used(sig):
                continue
            tx = self.rpc.get_transaction(sig)
            if tx is None:
                continue
            p = parse_payment(tx, self.cfg, cur)
            if not p or order["reference"] not in p["keys"]:
                continue
            if self._accept(order, sig, p, "reference"):
                return True
            if self.store.get_order(order["id"])["status"] != "pending":
                return False  # underpaid/late already recorded as needs_review
        return False

    def _sources(self, currency):
        if currency == "SOL":
            return [self.cfg.recipient]
        key = "ata:" + self.cfg.spl_mint
        now = int(self.clock())
        ttl = int(getattr(self.cfg, "ata_cache_seconds", 3600))
        cached = self.store.kv_get(key)
        if cached and ttl > 0:
            try:
                data = json.loads(cached)
                if int(data.get("expires_at", 0)) > now and isinstance(data.get("accounts"), list):
                    return list(data["accounts"])
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        accts = self.rpc.get_token_accounts_by_owner(self.cfg.recipient, self.cfg.spl_mint)
        if accts and ttl > 0:
            self.store.kv_set(key, json.dumps({"expires_at": now + ttl, "accounts": accts}))
        return accts

    def scan_memo(self):
        """Scan incoming transfers to the receiving account(s) for a memo carrying the order ID."""
        paid = 0
        for cur in ("SOL", "USDC"):
            pend = [o for o in self.store.pending() if o["currency"] == cur]
            if not pend:
                continue
            by_id = {o["id"]: o for o in pend}
            t0 = min(o["created_at"] for o in pend) - self.cfg.skew
            for addr in self._sources(cur):
                paid += self._scan_address(addr, cur, by_id, t0)
        return paid

    def _scan_address(self, addr, cur, by_id, t0):
        ckey = "cursor:" + addr
        cursor = self.store.kv_get(ckey)
        newest, before, paid, hold_cursor = None, None, 0, False
        prefix = self.cfg.order_id_prefix
        for _page in range(5):
            sigs = self.rpc.get_signatures_for_address(addr, limit=50, before=before, until=cursor)
            if not sigs:
                break
            if newest is None:
                newest = sigs[0]["signature"]
            for s in sigs:
                if s.get("blockTime") and s["blockTime"] < t0:
                    continue
                if s.get("err") is not None:
                    continue
                if not is_finalized(s):
                    hold_cursor = True  # do not advance the cursor past a not-yet-finalized sig
                    continue
                if self.store.signature_used(s["signature"]):
                    continue
                tx = self.rpc.get_transaction(s["signature"])
                if tx is None:
                    raise RpcError("transaction not available yet; cursor not advanced")
                p = parse_payment(tx, self.cfg, cur)
                if not p:
                    continue
                order = None
                for oid in memo_order_ids(tx, prefix):
                    o = by_id.get(oid)
                    if o:
                        order = o
                        break
                if not order:
                    continue
                if self._accept(order, s["signature"], p, "memo"):
                    paid += 1
                by_id.pop(order["id"], None)
            if len(sigs) < 50 or (sigs[-1].get("blockTime") or 0) < t0:
                break
            before = sigs[-1]["signature"]
        if newest and not hold_cursor:
            self.store.kv_set(ckey, newest)
        return paid

    def run_once(self):
        """One full pass: expire stale orders, reference-check each pending order, memo scan."""
        self.store.expire_old(int(self.clock()), self.cfg.grace_seconds)
        n = 0
        with self._lock:
            for o in self.store.pending():
                try:
                    n += 1 if self.check_reference(o) else 0
                except RpcError as e:
                    self.log(f"rpc error checking {o['id']}: {e}")
            try:
                n += self.scan_memo()
            except RpcError as e:
                self.log(f"rpc error in memo scan: {e}")
            self._last_scan = self.clock()
        return n

    def refresh(self, order_id, min_interval=8, scan_interval=10):
        """Throttled on-demand check used by the check command."""
        o = self.store.get_order(order_id)
        if not o or o["status"] != "pending":
            return o
        with self._lock:
            now = self.clock()
            try:
                if now - (o["last_checked"] or 0) >= min_interval:
                    self.check_reference(o)
                if self.store.get_order(order_id)["status"] == "pending" and now - self._last_scan >= scan_interval:
                    self._last_scan = now
                    self.scan_memo()
            except RpcError as e:
                self.log(f"rpc error refreshing {order_id}: {e}")
        return self.store.get_order(order_id)

    def attach_signature(self, order_id, signature, operator_note=None):
        """Review a pasted transaction signature.

        If the tx carries this order's reference or memo, the usual amount rules apply
        (underpay -> needs_review, sufficient amount may be marked paid).
        If it has neither, the payment is recorded as needs_review and is never
        auto-accepted, even when the amount matches.
        The signature itself must be fetched with commitment finalized; a missing or
        non-finalized confirmationStatus on a signature listing is not used here
        because the caller already has a signature, but getTransaction uses finalized.
        """
        o = self.store.get_order(order_id)
        if not o or o["status"] != "pending":
            return {"ok": False, "error": "unknown or not pending"}
        if self.store.signature_used(signature):
            return {"ok": False, "error": "signature already used"}
        tx = self.rpc.get_transaction(signature)
        p = parse_payment(tx, self.cfg, o["currency"]) if tx else None
        if not p:
            return {"ok": False, "error": "transaction is not a matching payment to our recipient"}
        has_ref = o["reference"] in p["keys"]
        has_memo = o["id"] in memo_order_ids(tx, self.cfg.order_id_prefix)
        if has_ref or has_memo:
            paid = self._accept(o, signature, p, "reference" if has_ref else "memo")
            row = self.store.get_order(order_id)
            return {"ok": True, "status": row["status"], "auto_accepted": bool(paid),
                    "amount_status": row.get("amount_status")}
        now = int(self.clock())
        note = operator_note or (
            "pasted signature has no reference or memo; manual review; not auto-accepted")
        status = amount_status(p["amount"], o["amount_atomic"])
        ok = self.store.settle(o["id"], signature, p["amount"], p["mint"], p["payer"],
                               p["block_time"], "pasted_sig", now,
                               outcome="needs_review", note=note,
                               overpayment_atomic=max(0, p["amount"] - o["amount_atomic"]),
                               amount_status=status)
        row = self.store.get_order(order_id)
        return {"ok": bool(ok), "status": row["status"] if row else None, "auto_accepted": False,
                "amount_status": status,
                "error": None if ok else "could not record signature"}
