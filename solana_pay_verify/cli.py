"""CLI: python3 -m solana_pay_verify <command>. Read-only on chain; there is no command that signs or sends funds."""
import argparse
import json
import sys
import time

from . import __version__, config as config_mod
from .orders import OrderError, create_order, payment_request
from .rpc import RpcClient
from .store import Store
from .verify import Verifier


def _setup(args):
    cfg = config_mod.load(args.config)
    store = Store(cfg.data_dir / "orders.db")
    verifier = Verifier(cfg, store, RpcClient(cfg.rpc_url), log=lambda m: print(m, file=sys.stderr, flush=True))
    return cfg, store, verifier


def poll_loop(verifier, interval, stop=None):
    while not (stop and stop.is_set()):
        try:
            verifier.run_once()
        except Exception as e:
            print(f"poll error: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        time.sleep(interval)


def _order_view(o):
    if not o:
        return {"error": "unknown order"}
    out = {
        "order_id": o["id"], "status": o["status"], "currency": o["currency"],
        "amount_atomic": o["amount_atomic"], "reference": o["reference"],
        "created_at": o["created_at"], "expires_at": o["expires_at"],
        "signature": o.get("signature"), "paid_atomic": o.get("paid_atomic"),
        "match_method": o.get("match_method"), "amount_status": o.get("amount_status"),
        "overpayment_atomic": o.get("overpayment_atomic"), "payer": o.get("payer"),
        "note": o.get("note"),
    }
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="solana_pay_verify", description=__doc__)
    ap.add_argument("--config", help="path to config JSON (default: config/example.json or $SOLANA_PAY_VERIFY_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new-order", help="create an order and print the Solana Pay request")
    n.add_argument("--amount", required=True, help="display-unit amount, e.g. 5 or 0.1")
    n.add_argument("--currency", required=True, choices=["USDC", "SOL"])
    n.add_argument("--label", help="optional Solana Pay label")
    n.add_argument("--message", help="optional Solana Pay message")
    c = sub.add_parser("check", help="one verification pass over all pending orders (or one order)")
    c.add_argument("order_id", nargs="?")
    p = sub.add_parser("poll", help="verification loop or a single cron-friendly pass")
    p.add_argument("--interval", type=int, default=20)
    p.add_argument("--once", action="store_true", help="run one pass and exit (for cron)")
    s = sub.add_parser("status", help="show one order")
    s.add_argument("order_id")
    ls = sub.add_parser("list", help="list orders")
    ls.add_argument("--status", help="pending|paid|needs_review|expired")
    att = sub.add_parser("attach-sig", help="attach a pasted tx signature (needs_review if no reference/memo; never amount-matches)")
    att.add_argument("order_id")
    att.add_argument("signature")
    sub.add_parser("version", help="print the package version")
    args = ap.parse_args(argv)

    if args.cmd == "version":
        print(__version__)
        return 0

    cfg, store, verifier = _setup(args)
    try:
        return _dispatch(args, cfg, store, verifier)
    finally:
        store.close()


def _dispatch(args, cfg, store, verifier):
    if args.cmd == "new-order":
        try:
            o = create_order(cfg, store, args.amount, args.currency, label=args.label, message=args.message)
        except OrderError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(json.dumps(payment_request(cfg, o), indent=2))
    elif args.cmd == "check":
        if args.order_id:
            o = verifier.refresh(args.order_id, min_interval=0, scan_interval=0)
            print(json.dumps(_order_view(o) if o else {"error": "unknown order"}, indent=2))
        else:
            print(f"newly paid: {verifier.run_once()}")
    elif args.cmd == "poll":
        if args.once:
            print(f"newly paid: {verifier.run_once()}")
        else:
            poll_loop(verifier, args.interval)
    elif args.cmd == "status":
        o = store.get_order(args.order_id)
        if not o:
            print(json.dumps({"error": "unknown order"}))
            return 1
        print(json.dumps(_order_view(o), indent=2))
    elif args.cmd == "list":
        for o in store.list_orders(status=args.status):
            print(o["id"], o["status"], o["currency"], o["amount_atomic"],
                  o.get("amount_status") or "-", o.get("signature") or "-")
    elif args.cmd == "attach-sig":
        res = verifier.attach_signature(args.order_id, args.signature)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return 0
