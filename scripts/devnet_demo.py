#!/usr/bin/env python3
"""Read-only devnet demo for solana-pay-verify.

This script NEVER creates a keypair, NEVER signs, and NEVER sends a transaction.
It only reads an existing devnet transfer and runs the verifier against it.

Usage:
  python3 scripts/devnet_demo.py --signature <DEVNET_TX_SIGNATURE>
  python3 scripts/devnet_demo.py --reference <REFERENCE_PUBKEY>
  python3 scripts/devnet_demo.py --help

If you do not already have a transfer to inspect, create a throwaway devnet
keypair yourself (keep it out of this repository) and send a transfer with the
Solana CLI. A typical sequence, which you run yourself:

  solana-keygen new --no-bip39-passphrase --outfile /tmp/devnet-throwaway.json
  solana config set --url https://api.devnet.solana.com
  solana airdrop 1 /tmp/devnet-throwaway.json
  # Send a small SOL transfer that includes a memo and a reference account.
  # See: https://docs.solanapay.com/spec
  # Then re-run this script with the resulting signature.
  # Delete the throwaway keypair when you are done. Never commit it.

The public devnet faucet often rate-limits airdrops. That is a Solana/devnet
issue, not something this script can fix.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from solana_pay_verify.config import Config, ConfigError
from solana_pay_verify.rpc import RpcClient, RpcError
from solana_pay_verify.verify import is_finalized, memo_order_ids, parse_payment


DEVNET = os.environ.get("SOLANA_RPC_URL") or "https://api.devnet.solana.com"
HOW_TO = __doc__


def _cfg_for(recipient, mint=None):
    raw = json.load(open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "example.json")))
    raw["network"] = {"cluster": "devnet", "rpc_url": DEVNET}
    if recipient:
        raw["payment"]["recipient"] = recipient
        raw["payment"]["allowed_recipients"] = [recipient]
    if mint:
        raw["payment"]["spl_mint"] = mint
    return Config(raw)


def inspect_tx(rpc, sig, cfg):
    entry = {"signature": sig, "confirmationStatus": None}
    # Fetch signature status so missing confirmationStatus is visible.
    try:
        st = rpc.call("getSignatureStatuses", [[sig], {"searchTransactionHistory": True}])
        val = (st or {}).get("value") or [None]
        if val[0]:
            entry["confirmationStatus"] = val[0].get("confirmationStatus")
            entry["err"] = val[0].get("err")
    except RpcError as e:
        print(f"warning: could not read signature status: {e}", file=sys.stderr)
    print("confirmationStatus:", entry.get("confirmationStatus") or "(missing — treated as not finalized)")
    print("finalized:", is_finalized(entry))
    tx = rpc.get_transaction(sig)
    if tx is None:
        print("getTransaction returned no transaction (wrong cluster, or not finalized yet).")
        return 1
    print("blockTime:", tx.get("blockTime"), "err:", (tx.get("meta") or {}).get("err"))
    for cur in ("SOL", "USDC"):
        p = parse_payment(tx, cfg, cur)
        if p:
            print(f"parse_payment[{cur}]: amount={p['amount']} mint={p['mint']} payer={p['payer']}")
        else:
            print(f"parse_payment[{cur}]: no matching credit to recipient {cfg.recipient}")
    ids = memo_order_ids(tx, cfg.order_id_prefix)
    print("memo order ids:", ids or "(none)")
    keys = p["keys"] if p else []
    print("account keys (first 8):", keys[:8])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--signature", help="existing devnet transaction signature to inspect")
    ap.add_argument("--reference", help="reference pubkey; lists finalized signatures for that address")
    ap.add_argument("--recipient", help="recipient to parse as (default: the example config address, for demos only)")
    ap.add_argument("--mint", help="SPL mint to parse as (default: example config, devnet USDC)")
    ap.add_argument("--rpc", default=DEVNET, help="RPC URL (default: Solana devnet RPC, or $SOLANA_RPC_URL)")
    args = ap.parse_args(argv)

    if not args.signature and not args.reference:
        print(HOW_TO)
        return 2

    try:
        cfg = _cfg_for(args.recipient, args.mint)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 1
    rpc = RpcClient(args.rpc)
    print("rpc:", args.rpc)
    print("recipient (demo):", cfg.recipient)
    if args.reference:
        sigs = rpc.get_signatures_for_address(args.reference, limit=10)
        print(f"signatures for reference ({len(sigs)}):")
        for s in sigs:
            print(" ", s.get("signature"), "status=", s.get("confirmationStatus"), "err=", s.get("err"))
        if not args.signature and sigs:
            args.signature = sigs[0]["signature"]
            print("inspecting newest:", args.signature)
    if args.signature:
        return inspect_tx(rpc, args.signature, cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
