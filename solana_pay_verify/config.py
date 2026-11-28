"""Config loading and validation. The config file holds no secrets.

The recipient allowlist is read from the config file only. There is no environment
variable or runtime switch that bypasses it, and no env var that sets the recipient.
"""
import json
import os
from pathlib import Path

from urllib.parse import urlparse

from .base58 import is_valid_pubkey
from .rpc import RpcError, validate_rpc_url

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "example.json"
SOL_DECIMALS = 9
CURRENCIES = ("USDC", "SOL")
# Bundled example merchant address (no private key). Refused on mainnet.
EXAMPLE_RECIPIENT = "7Cnf8nk3mowRXJoMtsx1nRsvVdunS2aECYhk7vmzohZE"
EXAMPLE_RECIPIENTS = frozenset({EXAMPLE_RECIPIENT})
# Official Solana mainnet genesis hash (public, well-known).
MAINNET_GENESIS_HASH = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
MAINNET_RPC_HOSTS = frozenset({"api.mainnet-beta.solana.com", "mainnet-beta.solana.com"})
DEFAULT_ATA_CACHE_SECONDS = 3600


class ConfigError(Exception):
    pass


def _cluster_is_mainnet(cluster):
    return (cluster or "").strip().lower() in {"mainnet", "mainnet-beta"}


def _rpc_host_is_mainnet(url):
    host = (urlparse(url or "").hostname or "").lower()
    if host in MAINNET_RPC_HOSTS:
        return True
    return host.endswith(".mainnet-beta.solana.com")


def _genesis_is_mainnet(genesis_hash):
    return bool(genesis_hash) and genesis_hash.strip() == MAINNET_GENESIS_HASH


def is_mainnet_context(cluster, rpc_url, genesis_hash=None):
    """True if cluster, RPC host, or genesis hash indicates official Solana mainnet."""
    return (
        _cluster_is_mainnet(cluster)
        or _rpc_host_is_mainnet(rpc_url)
        or _genesis_is_mainnet(genesis_hash)
    )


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
        net = raw.get("network") or {}
        self.cluster = net.get("cluster") or ""
        raw_rpc = os.environ.get("SOLANA_RPC_URL") or net.get("rpc_url") or ""
        self.rpc_url = raw_rpc.strip() if isinstance(raw_rpc, str) else ""
        self.genesis_hash = net.get("genesis_hash") or None
        self.ata_cache_seconds = int(pay.get("ata_cache_seconds", DEFAULT_ATA_CACHE_SECONDS))
        self.data_dir = Path(os.environ.get("SOLANA_PAY_VERIFY_DATA_DIR") or (self.root / "data"))
        self.validate()
        self._check_recipient_allowlist()

    def _check_recipient_allowlist(self):
        """Refuse to start unless the recipient is on the config allowlist.

        There is no environment variable or runtime switch that bypasses this check.
        Tests put fixture owners on payment.allowed_recipients in the test config.
        """
        if self.recipient not in self.allowed_recipients:
            raise ConfigError(
                "recipient is not on payment.allowed_recipients; refusing to start"
            )
        if self.recipient in EXAMPLE_RECIPIENTS and is_mainnet_context(
                self.cluster, self.rpc_url, self.genesis_hash):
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
        if self.ata_cache_seconds < 0:
            raise ConfigError("payment.ata_cache_seconds must be >= 0")
        try:
            self.rpc_url = validate_rpc_url(self.rpc_url)
        except RpcError as e:
            raise ConfigError(str(e)) from e


def load(path=None) -> Config:
    p = Path(path or os.environ.get("SOLANA_PAY_VERIFY_CONFIG") or DEFAULT_CONFIG)
    with open(p) as f:
        root = p.parent.parent if p.parent.name == "config" else ROOT
        return Config(json.load(f), root=root)
