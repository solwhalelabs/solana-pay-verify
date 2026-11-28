import json
import os
import tempfile
import unittest
from pathlib import Path

from solana_pay_verify import config as config_mod
from solana_pay_verify.base58 import b58decode, b58encode, is_on_curve, is_valid_pubkey, random_pubkey
from solana_pay_verify.orders import OrderError, create_order, payment_request
from solana_pay_verify.rpc import RpcClient, RpcError, validate_rpc_url
from solana_pay_verify.solanapay import amount_to_str, build_url, str_to_atomic
from solana_pay_verify.store import Store
from tests.helpers import MINT, OTHER, RECIPIENT, make_cfg


class Base58(unittest.TestCase):
    def test_roundtrip_and_known(self):
        self.assertEqual(len(b58decode(RECIPIENT)), 32)
        self.assertEqual(b58encode(b58decode(RECIPIENT)), RECIPIENT)
        self.assertEqual(b58encode(b"\0\0ab"), "11" + b58encode(b"ab"))
        with self.assertRaises(ValueError):
            b58decode("0OIl")

    def test_curve_check(self):
        self.assertTrue(is_on_curve(b58decode(RECIPIENT)))
        self.assertTrue(is_on_curve(b58decode(MINT)))
        self.assertFalse(is_on_curve(b"\xff" * 32))

    def test_random_pubkey(self):
        a, b = random_pubkey(), random_pubkey()
        self.assertNotEqual(a, b)
        self.assertTrue(is_valid_pubkey(a) and is_on_curve(b58decode(a)))


class SolanaPay(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(amount_to_str(15_770_000, 6), "15.77")
        self.assertEqual(amount_to_str(100_000_000, 9), "0.1")
        self.assertEqual(amount_to_str(15_000_000, 6), "15")
        self.assertEqual(str_to_atomic("0.10", 9), 100_000_000)
        with self.assertRaises(ValueError):
            str_to_atomic("0.0000000001", 9)
        with self.assertRaises(ValueError):
            str_to_atomic("-1", 6)

    def test_url(self):
        u = build_url(RECIPIENT, 15_000_000, 6, "REF", spl_token=MINT, label="A B", message="m&n", memo="ORD-1")
        self.assertEqual(
            u,
            f"solana:{RECIPIENT}?amount=15&spl-token={MINT}&reference=REF&label=A%20B&message=m%26n&memo=ORD-1",
        )
        u = build_url(RECIPIENT, 1, 9, "REF")
        self.assertIn("amount=0.000000001", u)
        self.assertNotIn("spl-token", u)

    def test_url_multiple_references(self):
        u = build_url(RECIPIENT, 1_000_000, 6, ["REF1", "REF2"], spl_token=MINT)
        self.assertIn("reference=REF1", u)
        self.assertIn("reference=REF2", u)
        self.assertEqual(u.count("reference="), 2)


class Orders(unittest.TestCase):
    def setUp(self):
        self.cfg, self.store = make_cfg(), Store(":memory:")
        self.addCleanup(self.store.db.close)

    def test_create_and_request(self):
        o = create_order(self.cfg, self.store, "5", "USDC", label="Example Shop", now=1000)
        self.assertTrue(o["id"].startswith("ORD-"))
        self.assertEqual(len(o["id"]), 12)
        req = payment_request(self.cfg, o)
        self.assertIn("reference=" + o["reference"], req["solana_pay_url"])
        self.assertIn("memo=" + o["id"], req["solana_pay_url"])
        self.assertEqual(req["amount"], "5")
        self.assertEqual(req["mint"], MINT)
        self.assertEqual(self.store.get_order(o["id"])["status"], "pending")
        self.assertTrue(is_valid_pubkey(o["reference"]))
        self.assertTrue(is_on_curve(b58decode(o["reference"])))

    def test_sol_order_has_no_mint(self):
        o = create_order(self.cfg, self.store, "0.1", "SOL", now=1000)
        req = payment_request(self.cfg, o)
        self.assertEqual(req["amount"], "0.1")
        self.assertNotIn("mint", req)
        self.assertNotIn("spl-token", req["solana_pay_url"])

    def test_validation(self):
        with self.assertRaises(OrderError):
            create_order(self.cfg, self.store, "5", "BTC")
        with self.assertRaises(OrderError):
            create_order(self.cfg, self.store, "0", "USDC")
        with self.assertRaises(OrderError):
            create_order(self.cfg, self.store, "-1", "USDC")

    def test_references_unique(self):
        refs = {create_order(self.cfg, self.store, 5_000_000, "USDC")["reference"] for _ in range(20)}
        self.assertEqual(len(refs), 20)

    def test_atomic_int_amount(self):
        o = create_order(self.cfg, self.store, 3_000_000, "USDC")
        self.assertEqual(o["amount_atomic"], 3_000_000)


class ConfigTests(unittest.TestCase):
    def test_default_example_config_loads(self):
        cfg = config_mod.load()
        self.assertEqual(cfg.recipient, RECIPIENT)
        self.assertEqual(cfg.cluster, "devnet")
        self.assertEqual(cfg.order_id_prefix, "ORD")
        self.assertIn(cfg.recipient, cfg.allowed_recipients)

    def test_bad_recipient_rejected(self):
        with self.assertRaises(config_mod.ConfigError):
            make_cfg(payment={"recipient": "nope", "allowed_recipients": ["nope"], "spl_mint": MINT})

    def test_recipient_allowlist_refuses_other_addresses(self):
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(payment={"recipient": OTHER, "allowed_recipients": [RECIPIENT], "spl_mint": MINT})
        self.assertIn("allowed_recipients", str(ctx.exception))
        ok = make_cfg(payment={"recipient": OTHER, "allowed_recipients": [OTHER], "spl_mint": MINT})
        self.assertEqual(ok.recipient, OTHER)

    def test_missing_allowlist_refused(self):
        with open(config_mod.DEFAULT_CONFIG) as f:
            raw = json.load(f)
        del raw["payment"]["allowed_recipients"]
        with self.assertRaises(config_mod.ConfigError):
            config_mod.Config(raw)

    def test_unapproved_recipient_env_var_does_not_bypass_allowlist(self):
        prev = os.environ.get("SOLANA_PAY_VERIFY_ALLOW_UNAPPROVED")
        os.environ["SOLANA_PAY_VERIFY_ALLOW_UNAPPROVED"] = "1"
        try:
            with self.assertRaises(config_mod.ConfigError):
                make_cfg(payment={"recipient": OTHER, "allowed_recipients": [RECIPIENT], "spl_mint": MINT})
        finally:
            if prev is None:
                os.environ.pop("SOLANA_PAY_VERIFY_ALLOW_UNAPPROVED", None)
            else:
                os.environ["SOLANA_PAY_VERIFY_ALLOW_UNAPPROVED"] = prev
        src = (Path(config_mod.ROOT) / "solana_pay_verify" / "config.py").read_text()
        self.assertNotIn("ALLOW_UNAPPROVED", src)
        # Recipient comes only from the config file; env is used for RPC, config path and data dir.
        self.assertNotIn("os.environ.get(\"SOLANA_PAY_VERIFY_RECIPIENT\")", src)
        env_uses = [line.strip() for line in src.splitlines() if "os.environ" in line]
        for line in env_uses:
            self.assertTrue(
                any(k in line for k in ("SOLANA_RPC_URL", "SOLANA_PAY_VERIFY_CONFIG", "SOLANA_PAY_VERIFY_DATA_DIR")),
                msg=line,
            )

    def test_example_recipient_refused_on_mainnet(self):
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(network={"cluster": "mainnet-beta", "rpc_url": "https://api.mainnet-beta.solana.com"})
        self.assertIn("example recipient", str(ctx.exception).lower())

    def test_example_recipient_refused_on_cluster_whitespace(self):
        with self.assertRaises(config_mod.ConfigError):
            make_cfg(network={"cluster": "  MAINNET-BETA  ", "rpc_url": "https://api.devnet.solana.com"})

    def test_example_recipient_refused_on_mainnet_rpc_host(self):
        # cluster says devnet, but the RPC host is official mainnet
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(network={"cluster": "devnet", "rpc_url": "https://api.mainnet-beta.solana.com"})
        self.assertIn("example recipient", str(ctx.exception).lower())

    def test_example_recipient_refused_on_padded_mainnet_rpc_url(self):
        # Leading whitespace must be stripped before the host check, or urlparse
        # would see no hostname and skip the official-mainnet host guard.
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(network={"cluster": "devnet", "rpc_url": "  https://api.mainnet-beta.solana.com"})
        self.assertIn("example recipient", str(ctx.exception).lower())
        prev = os.environ.get("SOLANA_RPC_URL")
        os.environ["SOLANA_RPC_URL"] = "  https://api.mainnet-beta.solana.com"
        try:
            with self.assertRaises(config_mod.ConfigError) as ctx:
                make_cfg(network={"cluster": "devnet", "rpc_url": "https://api.devnet.solana.com"})
            self.assertIn("example recipient", str(ctx.exception).lower())
        finally:
            if prev is None:
                os.environ.pop("SOLANA_RPC_URL", None)
            else:
                os.environ["SOLANA_RPC_URL"] = prev
        cfg = make_cfg(network={"cluster": "devnet", "rpc_url": "  https://api.devnet.solana.com  "})
        self.assertEqual(cfg.rpc_url, "https://api.devnet.solana.com")

    def test_example_recipient_refused_on_mainnet_genesis_hash(self):
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(network={
                "cluster": "devnet",
                "rpc_url": "https://api.devnet.solana.com",
                "genesis_hash": config_mod.MAINNET_GENESIS_HASH,
            })
        self.assertIn("example recipient", str(ctx.exception).lower())

    def test_example_recipient_allowed_with_devnet_genesis_hash(self):
        cfg = make_cfg(network={
            "cluster": "devnet",
            "rpc_url": "https://api.devnet.solana.com",
            "genesis_hash": "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZCG",
        })
        self.assertEqual(cfg.recipient, RECIPIENT)

    def test_non_example_recipient_allowed_on_mainnet(self):
        cfg = make_cfg(
            payment={"recipient": OTHER, "allowed_recipients": [OTHER], "spl_mint": MINT},
            network={"cluster": "mainnet-beta", "rpc_url": "https://api.mainnet-beta.solana.com"},
        )
        self.assertEqual(cfg.recipient, OTHER)

    def test_empty_rpc_url_refused(self):
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(network={"cluster": "devnet", "rpc_url": ""})
        self.assertIn("required", str(ctx.exception).lower())

    def test_http_rpc_refused_except_loopback(self):
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(network={"cluster": "devnet", "rpc_url": "http://example.invalid/rpc"})
        self.assertIn("https", str(ctx.exception).lower())
        cfg = make_cfg(network={"cluster": "devnet", "rpc_url": "http://127.0.0.1:8899"})
        self.assertEqual(cfg.rpc_url, "http://127.0.0.1:8899")
        cfg = make_cfg(network={"cluster": "devnet", "rpc_url": "http://localhost:8899"})
        self.assertIn("localhost", cfg.rpc_url)

    def test_rpc_client_requires_explicit_https_url(self):
        with self.assertRaises(TypeError):
            RpcClient()
        with self.assertRaises(RpcError):
            RpcClient("")
        with self.assertRaises(RpcError):
            RpcClient("http://example.invalid/rpc")
        self.assertIsNone(getattr(RpcClient, "DEFAULT_RPC", None))
        import solana_pay_verify.rpc as rpc_mod
        self.assertFalse(hasattr(rpc_mod, "DEFAULT_RPC"))
        c = RpcClient("https://api.devnet.solana.com")
        self.assertEqual(c.url, "https://api.devnet.solana.com")
        self.assertEqual(validate_rpc_url("  https://api.devnet.solana.com  "), "https://api.devnet.solana.com")

    def test_no_recipient_env_override(self):
        os.environ["SOLANA_PAY_VERIFY_RECIPIENT"] = OTHER
        try:
            cfg = make_cfg()
            self.assertEqual(cfg.recipient, RECIPIENT)
        finally:
            os.environ.pop("SOLANA_PAY_VERIFY_RECIPIENT", None)


class CliSmoke(unittest.TestCase):
    def test_new_order_and_poll_once_empty(self):
        from solana_pay_verify.cli import main
        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "cfg.json"
            raw = json.loads(Path(config_mod.DEFAULT_CONFIG).read_text())
            os.environ["SOLANA_PAY_VERIFY_DATA_DIR"] = d
            try:
                cfg_path.write_text(json.dumps(raw))
                # poll/check on an empty store must not touch the network
                rc = main(["--config", str(cfg_path), "poll", "--once"])
                self.assertEqual(rc, 0)
                rc = main(["--config", str(cfg_path), "check"])
                self.assertEqual(rc, 0)
                rc = main(["--config", str(cfg_path), "new-order", "--amount", "5", "--currency", "USDC"])
                self.assertEqual(rc, 0)
                rc = main(["--config", str(cfg_path), "list"])
                self.assertEqual(rc, 0)
            finally:
                os.environ.pop("SOLANA_PAY_VERIFY_DATA_DIR", None)


if __name__ == "__main__":
    unittest.main()
