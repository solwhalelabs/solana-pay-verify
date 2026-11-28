"""Order creation. Generates a random reference pubkey (no private key is ever stored or known)."""
import secrets
import sqlite3
import time

from .base58 import random_pubkey
from .config import CURRENCIES
from .solanapay import amount_to_str, build_url, str_to_atomic

_ID_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


class OrderError(Exception):
    pass


def _rand(n):
    return "".join(secrets.choice(_ID_CHARS) for _ in range(n))


def create_order(cfg, store, amount, currency, label=None, message=None, now=None, order_id=None):
    """Create a pending order.

    `amount` is a decimal string or int atomic amount? Decimal string in display units
    (e.g. "5" for 5 USDC) or an int of already-scaled atomic units when `amount` is int.
    """
    if currency not in CURRENCIES:
        raise OrderError("currency must be USDC or SOL")
    dec = cfg.decimals(currency)
    if isinstance(amount, int):
        if amount <= 0:
            raise OrderError("amount must be positive")
        price = amount
    else:
        try:
            price = str_to_atomic(str(amount), dec)
        except (ValueError, Exception) as e:
            raise OrderError(f"bad amount: {e}") from e
    now = int(now or time.time())
    expires = now + cfg.ttl_seconds
    label = label if label is not None else (cfg.label or None)
    prefix = cfg.order_id_prefix
    for _ in range(60):
        oid = order_id or (prefix + "-" + _rand(8))
        order = {
            "id": oid, "currency": currency, "amount_atomic": price,
            "reference": random_pubkey(), "label": label, "message": message,
            "created_at": now, "expires_at": expires,
        }
        try:
            store.insert_order(order)
            return order
        except sqlite3.IntegrityError:
            if order_id:
                raise OrderError("order id or reference already exists")
            continue
    raise OrderError("could not allocate an order; try again")


def payment_request(cfg, order):
    """Everything the buyer needs: a Solana Pay transfer-request URL and its fields."""
    cur = order["currency"]
    dec = cfg.decimals(cur)
    mint = cfg.mint_for(cur)
    url = build_url(cfg.recipient, order["amount_atomic"], dec, order["reference"],
                    spl_token=mint, label=order.get("label") or cfg.label or None,
                    message=order.get("message"), memo=order["id"])
    out = {
        "order_id": order["id"], "currency": cur,
        "recipient": cfg.recipient, "amount": amount_to_str(order["amount_atomic"], dec),
        "reference": order["reference"], "solana_pay_url": url,
        "expires_at": order["expires_at"], "memo": order["id"],
    }
    if mint:
        out["mint"] = mint
    return out
