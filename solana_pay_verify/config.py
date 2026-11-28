"""Config loading and validation. The config file holds no secrets.

The recipient allowlist is read from the config file only. There is no environment
variable or runtime switch that bypasses it, and no env var that sets the recipient.
"""
import json
import os
from pathlib import Path

from .base58 import is_valid_pubkey

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "example.json"
SOL_DECIMALS = 9
CURRENCIES = ("USDC", "SOL")
# Bundled example merchant address (no private key). Refused on mainnet-beta.
EXAMPLE_RECIPIENT = "7Cnf8nk3mowRXJoMtsx1nRsvVdunS2aECYhk7vmzohZE"
EXAMPLE_RECIPIENTS = frozenset({EXAMPLE_RECIPIENT})


class ConfigError(Exception):
    pass


class Config:
    def __init__(self, raw: dict, root=None):
        self.raw = raw
        self.root = Path(root) if root else ROOT
        pay = raw.get("payment") or {}
        rec = pay.get("recipient", "")
        if not is_valid_pubkey(rec):
            raise ConfigError("payment.recipient is not a valid Solana address")
        self.recipient = rec
        allowed = pay.get("allowed_recipients")
        if not allowed or not isinstance(allowed, list):
            raise ConfigError("payment.allowed_recipients must be a non-empty list of addresses")
        bad = [a for a in allowed if not is_valid_pubkey(a)]
        if bad:
            raise ConfigError("payment.allowed_recipients contains an invalid Solana address")
        self.allowed_recipients = frozenset(allowed)
        self.spl_mint = pay.get("spl_mint") or pay.get("usdc_mint") or ""
        self.spl_decimals = int(pay.get("spl_decimals") or pay.get("usdc_decimals") or 6)
        self.usdc_mint = self.spl_mint
        self.usdc_decimals = self.spl_decimals
        self.ttl_seconds = int(pay.get("order_ttl_minutes", 1440)) * 60
        self.grace_seconds = int(pay.get("expiry_grace_minutes", 60)) * 60
        self.skew = int(pay.get("clock_skew_seconds", 120))
        prefix = str(pay.get("order_id_prefix") or "ORD")
        if not prefix.isalnum() or not (2 <= len(prefix) <= 8):
            raise ConfigError("payment.order_id_prefix must be 2-8 alphanumeric characters")
        self.order_id_prefix = prefix.upper()
        self.label = (raw.get("merchant") or {}).get("name") or pay.get("label") or ""
        self.cluster = (raw.get("network") or {}).get("cluster") or ""
        self.rpc_url = os.environ.get("SOLANA_RPC_URL") or (raw.get("network") or {}).get("rpc_url") or ""
        self.data_dir = Path(os.environ.get("SOLANA_PAY_VERIFY_DATA_DIR") or (self.root / "data"))
        self._check_recipient_allowlist()
        self.validate()

    def _check_recipient_allowlist(self):
        """Refuse to start unless the recipient is on the config allowlist.

        There is no environment variable or runtime switch that bypasses this check.
        Tests put fixture owners on payment.allowed_recipients in the test config.
        """
        if self.recipient not in self.allowed_recipients:
            raise ConfigError(
                "recipient is not on payment.allowed_recipients; refusing to start"
            )
        cluster = (self.cluster or "").lower()
        if cluster in ("mainnet", "mainnet-beta") and self.recipient in EXAMPLE_RECIPIENTS:
            raise ConfigError(
                "refusing to start: the bundled example recipient cannot be used on mainnet. "
                "Replace payment.recipient and payment.allowed_recipients with your own address."
            )

    def decimals(self, currency):
        return self.spl_decimals if currency == "USDC" else SOL_DECIMALS

    def mint_for(self, currency):
        return self.spl_mint if currency == "USDC" else None

    def validate(self):
        if not is_valid_pubkey(self.spl_mint):
            raise ConfigError("payment.spl_mint (or usdc_mint) is not a valid mint address")
        if self.spl_decimals < 0 or self.spl_decimals > 18:
            raise ConfigError("payment.spl_decimals is out of range")


def load(path=None) -> Config:
    p = Path(path or os.environ.get("SOLANA_PAY_VERIFY_CONFIG") or DEFAULT_CONFIG)
    with open(p) as f:
        root = p.parent.parent if p.parent.name == "config" else ROOT
        return Config(json.load(f), root=root)
