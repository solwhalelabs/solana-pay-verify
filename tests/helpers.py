"""Fixture builders: synthetic transactions in getTransaction(jsonParsed) shape + a fake RPC.

Addresses below are generated example pubkeys (or well-known program/mint ids). They are
not a real merchant wallet. The example recipient is the same as config/example.json.
"""
import copy
import json

from solana_pay_verify import config as config_mod
from solana_pay_verify.base58 import b58encode
from solana_pay_verify.store import Store
from solana_pay_verify.verify import TOKEN_2022_PROGRAM, TOKEN_PROGRAM, Verifier

# EXAMPLE addresses only — no private key exists for the recipient.
RECIPIENT = config_mod.EXAMPLE_RECIPIENT
# Official Circle USDC mint on devnet, as used in config/example.json
MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
# Official Circle USDC mint on mainnet (used only when a test wants a mainnet-shaped mint)
MAINNET_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PAYER = "9zJiBY4H5LCg4XNBNz7VxPASPW3hHZyMjSu8FcydjZeH"
OTHER = "7gpWUE1Y3MavnN5Tr924ESyJUnyVQnX47ZkDQDw8TXkA"
RECIP_ATA = "5Pi6kwUtDHzcZXSMKZHMJbsRuT53x95687EwgtHCUp6o"
T0 = 1_800_000_000


def make_cfg(**over):
    """Build a Config from the bundled example, with optional overrides.

    To use a different recipient, pass payment.recipient and put the same
    address on payment.allowed_recipients. There is no env bypass.
    """
    with open(config_mod.DEFAULT_CONFIG) as f:
        raw = json.load(f)
    pay_over = over.pop("payment", None)
    raw.update(over)
    if pay_over:
        raw["payment"] = {**raw.get("payment", {}), **pay_over}
    return config_mod.Config(raw)


def keys(*pks):
    return [{"pubkey": p, "signer": i == 0, "writable": True, "source": "transaction"} for i, p in enumerate(pks)]


def sol_tx(amount, reference=None, memo=None, recipient=RECIPIENT, err=None, block_time=T0 + 100,
           memo_program="MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"):
    ks = [PAYER, recipient, "11111111111111111111111111111111"] + ([reference] if reference else [])
    insts = [{"program": "system", "programId": "11111111111111111111111111111111", "parsed": {"type": "transfer"}}]
    if memo:
        insts.append({"program": "spl-memo", "programId": memo_program, "parsed": memo})
    return {"slot": 1, "blockTime": block_time,
            "transaction": {"message": {"accountKeys": keys(*ks), "instructions": insts}, "signatures": ["x"]},
            "meta": {"err": err, "preBalances": [10**10, 5, 1] + ([0] if reference else []),
                     "postBalances": [10**10 - amount - 5000, 5 + amount, 1] + ([0] if reference else []),
                     "preTokenBalances": [], "postTokenBalances": [], "innerInstructions": []}}


def usdc_tx(amount, reference=None, memo=None, owner=RECIPIENT, mint=MINT, err=None, block_time=T0 + 100,
            token_program=TOKEN_PROGRAM,
            memo_program="MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"):
    ks = [PAYER, "PayerATA111111111111111111111111111111111", RECIP_ATA, token_program] + ([reference] if reference else [])
    parsed_type = "transferChecked"
    insts = [{"program": "spl-token" if token_program == TOKEN_PROGRAM else "spl-token-2022",
              "programId": token_program, "parsed": {"type": parsed_type}}]
    if memo:
        insts.append({"program": "spl-memo", "programId": memo_program, "parsed": memo})

    def tb(i, o, amt):
        return {"accountIndex": i, "mint": mint, "owner": o, "uiTokenAmount": {"amount": str(amt), "decimals": 6}}

    return {"slot": 1, "blockTime": block_time,
            "transaction": {"message": {"accountKeys": keys(*ks), "instructions": insts}, "signatures": ["x"]},
            "meta": {"err": err, "preBalances": [1] * len(ks), "postBalances": [1] * len(ks),
                     "preTokenBalances": [tb(1, PAYER, 10**9), tb(2, owner, 100)],
                     "postTokenBalances": [tb(1, PAYER, 10**9 - amount), tb(2, owner, 100 + amount)],
                     "innerInstructions": []}}


class FakeRpc:
    """addr -> list of signature entries (newest first); sig -> tx. Counts calls."""

    def __init__(self):
        self.sigs, self.txs, self.calls = {}, {}, []
        self.atas = [RECIP_ATA]
        self.ata_calls = 0

    def add(self, sig, tx, addrs, block_time=None, err=None, status="finalized"):
        self.txs[sig] = tx
        for a in addrs:
            entry = {"signature": sig, "blockTime": block_time or tx["blockTime"], "err": err}
            if status is not None:
                entry["confirmationStatus"] = status
            self.sigs.setdefault(a, []).insert(0, entry)

    def get_signatures_for_address(self, address, limit=20, before=None, until=None):
        self.calls.append(("sigs", address))
        lst = self.sigs.get(address, [])
        if before:
            lst = lst[[s["signature"] for s in lst].index(before) + 1:]
        if until:
            ids = [s["signature"] for s in lst]
            if until in ids:
                lst = lst[:ids.index(until)]
        return copy.deepcopy(lst[:limit])

    def get_transaction(self, sig):
        self.calls.append(("tx", sig))
        return copy.deepcopy(self.txs.get(sig))

    def get_token_accounts_by_owner(self, owner, mint):
        self.ata_calls += 1
        self.calls.append(("atas", owner))
        return list(self.atas)


class Env:
    def __init__(self, **cfg_over):
        self.cfg = make_cfg(**cfg_over)
        self.store = Store(":memory:")
        self.rpc = FakeRpc()
        self.now = T0 + 200
        self.paid = []
        self.v = Verifier(self.cfg, self.store, self.rpc, on_paid=lambda o: self.paid.append(o["id"]),
                          log=lambda m: None, clock=lambda: self.now)

    def order(self, amount=5_000_000, cur="USDC", **kw):
        from solana_pay_verify.orders import create_order
        return create_order(self.cfg, self.store, amount, cur, now=T0, **kw)


def fake_sig(n):
    return b58encode(n.to_bytes(64, "big"))
