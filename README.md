# solana-pay-verify

A read-only Python library and CLI that builds [Solana Pay](https://docs.solanapay.com/spec) transfer-request URLs and verifies on-chain that a payment for an order has landed.

It never holds a private key, never signs, and never sends funds. It talks to a Solana RPC you configure. Python 3.9+, standard library only — no third-party package dependencies.

This software is not audited. See [docs/SECURITY.md](docs/SECURITY.md). Use it at your own risk.

## What it does

- Builds a `solana:` transfer-request URL (recipient, amount, optional SPL mint, reference, label, message, memo) as specified by Solana Pay.
- Creates a fresh reference pubkey for each order. The bytes are random and on the ed25519 curve, so they look like a normal public key. No private key is generated or stored.
- Verifies a payment by that reference (`getSignaturesForAddress` on the reference) or by an anchored memo. It never matches by amount alone, and there is no config switch that turns amount matching on.
- Uses finalized signatures only. If `confirmationStatus` is missing, the signature is treated as not finalized. Confirmed or processed signatures are ignored. `getTransaction` is requested with `commitment: "finalized"`.
- After a reference or memo match, checks that the transaction succeeded and that the recipient received a positive amount of the expected asset (SOL or the configured SPL mint, including Token-2022 `transferChecked`). It then reports whether the payment was underpaid, exact, or overpaid.
- Loads the recipient allowlist from the config file only. There is no environment variable that sets the recipient or skips the allowlist.
- Accepts both memo program ids: `MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr` and `Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo`.
- Uses an SQLite order store for the CLI and for `create_order` / `Verifier`. CLI commands: `new-order`, `check`, `poll`, `status`, `list`, `attach-sig`, and `version`.

## What it does not do

- It is not a hosted payment processor, and it does not hold or move funds.
- It does not quote FX rates. SOL amounts are whatever you put on the order at creation time.
- It cannot send a refund. Overpayment is recorded, never sent back.
- It does not auto-accept a transfer that has neither a reference nor a memo, even if the amount is exact.

## Install

Requires Python 3.9+.

From a clone of this repository you can run the module with no install:

```bash
git clone https://github.com/solwhalelabs/solana-pay-verify.git
cd solana-pay-verify
python3 -m solana_pay_verify version
```

Or install the package (this also provides the `solana-pay-verify` command):

```bash
python3 -m pip install .
```

The packaged install does not include `config/example.json`. Copy that file from the repository, point `--config` or `$SOLANA_PAY_VERIFY_CONFIG` at your copy, and set `$SOLANA_PAY_VERIFY_DATA_DIR` to a directory you control so the order database is not written next to the installed package.

## Quick start

`config/example.json` is a devnet example. Its recipient is a randomly generated public key with no known private key — not a real merchant wallet. Replace `payment.recipient` and `payment.allowed_recipients` with your own address (`<RECIPIENT_ADDRESS>`) before any real use. The bundled example recipient is refused if the cluster name (trimmed, case-insensitive) is `mainnet` or `mainnet-beta`, if the RPC URL host is an official mainnet Solana host such as `api.mainnet-beta.solana.com`, or if `network.genesis_hash` is the official mainnet genesis hash. A cluster typo, or a cluster of `devnet` pointed at a mainnet RPC, still trips this guard.

For SPL amounts, `payment.spl_mint` in the example is the official Circle USDC mint on **devnet** (`4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU`). On mainnet, USDC is `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v`. You can point `spl_mint` at another token; the CLI still uses `--currency USDC` for that configured mint.

```bash
# from the repo root, after you have copied and edited the example config
python3 -m solana_pay_verify --config path/to/your.json new-order --amount 5 --currency USDC --label "Example Shop"
# prints JSON including solana_pay_url; have the buyer pay that link

python3 -m solana_pay_verify --config path/to/your.json check                 # one pass over pending orders
python3 -m solana_pay_verify --config path/to/your.json check ORD-XXXXXXXX    # one order
python3 -m solana_pay_verify --config path/to/your.json poll --once           # one pass, then exit (for cron)
python3 -m solana_pay_verify --config path/to/your.json status ORD-XXXXXXXX
python3 -m solana_pay_verify --config path/to/your.json list
python3 -m solana_pay_verify --config path/to/your.json list --status pending

# if you already have a transaction signature: match by reference or memo if present;
# if the tx has neither, the order is recorded as needs_review and is never auto-accepted
python3 -m solana_pay_verify --config path/to/your.json attach-sig ORD-XXXXXXXX <TX_SIGNATURE>
```

`--config path/to/your.json` or `$SOLANA_PAY_VERIFY_CONFIG` selects the config (default from a checkout: `config/example.json`). `$SOLANA_RPC_URL` overrides the RPC URL. `$SOLANA_PAY_VERIFY_DATA_DIR` sets where the order database is written (default from a checkout: `data/`, which is gitignored; the file is `orders.db`). None of those environment variables can change the recipient. The RPC URL is required and must be HTTPS (HTTP is allowed only for loopback, such as a local validator). An empty URL is refused. There is no built-in default RPC, including no silent mainnet default.

`poll` without `--once` loops, sleeping `--interval` seconds between passes (default 20). `check` with no order id and `poll --once` both run one full verification pass and print `newly paid: N`. After install, `solana-pay-verify` is equivalent to `python3 -m solana_pay_verify`.

### CLI commands

| Command | Purpose |
| --- | --- |
| `new-order --amount <display units> --currency {USDC,SOL} [--label ...] [--message ...]` | Create a pending order and print the Solana Pay request as JSON. `--amount` is a display-unit amount such as `5` or `0.1`. |
| `check [order_id]` | One verification pass over all pending orders, or a single order if `order_id` is given. |
| `poll [--once] [--interval N]` | Verification loop, or one pass and exit with `--once`. |
| `status <order_id>` | Show one order as JSON. |
| `list [--status pending\|paid\|needs_review\|expired]` | List orders (up to 200, newest first). |
| `attach-sig <order_id> <signature>` | Attach a pasted transaction signature. If the transaction has this order's reference or memo, the usual amount rules apply. If it has neither, the order is recorded as `needs_review` and is never auto-accepted — including when the amount matches. |
| `version` | Print the package version (`0.1.0`). |

Global option: `--config PATH`. There is no CLI command that signs or sends funds.

## Matching rules

A payment is matched only by:

1. **Reference:** `getSignaturesForAddress(reference)` finds a finalized transaction that lists that reference in its account keys.
2. **Memo:** an SPL Memo whose text is the order ID, or contains the order ID as a complete token. The match is anchored, so `ORD-1` does not match `ORD-12`.

Then the amount and other checks run. The transaction must have succeeded (`meta.err` is null). The recipient must have received a positive amount of the expected asset. The block time must not be earlier than the order (minus `payment.clock_skew_seconds`); a payment that predates the order is not matched. The signature must not have already settled an order (enforced by the payments table primary key).

Underpayment is recorded as `needs_review` and is not auto-accepted. Exact and overpaid payments are accepted; overpayment is recorded, never sent back. A transfer with neither reference nor memo is never auto-matched, even if the amount is exact. Late payments (after the order expiry) also go to `needs_review`. Pending orders past expiry plus `payment.expiry_grace_minutes` are marked `expired`.

## Config reference

Keys in `config/example.json`:

| Key | Meaning |
| --- | --- |
| `merchant.name` | Default Solana Pay label (used if `new-order` has no `--label`). |
| `network.cluster` | Cluster name, for example `devnet`. The bundled example recipient is also refused when this is `mainnet` or `mainnet-beta` (trimmed, case-insensitive). |
| `network.rpc_url` | RPC URL, unless `$SOLANA_RPC_URL` is set. Required. Must be HTTPS, or HTTP only to a loopback host. There is no default. |
| `network.genesis_hash` | Optional. If this is the official mainnet genesis hash, the bundled example recipient is refused even when the cluster name says otherwise. |
| `payment.recipient` | Receiving address. Must also appear in `allowed_recipients`. |
| `payment.allowed_recipients` | Non-empty list of allowed receiving addresses. Config load refuses to start if `recipient` is not on this list. |
| `payment.spl_mint` | SPL mint used when the currency is `USDC`. Alias: `usdc_mint`. |
| `payment.spl_decimals` | Decimals for that mint (default 6). Alias: `usdc_decimals`. |
| `payment.order_ttl_minutes` | Order lifetime from creation (default 1440). |
| `payment.expiry_grace_minutes` | Extra time before a pending order is marked expired (default 60). |
| `payment.clock_skew_seconds` | Allowed skew when comparing block time to the order's created time (default 120). |
| `payment.order_id_prefix` | 2–8 alphanumeric characters, stored uppercase (default `ORD`). |

SOL always uses 9 decimals. There is no `payment.label` in the example file; if `merchant.name` is absent, `payment.label` is also accepted as the default label.

## Library usage

```python
from solana_pay_verify import (
    load, Store, create_order, payment_request, Verifier, RpcClient,
    build_url, random_pubkey, parse_payment, memo_order_ids, amount_status,
)

cfg = load("config/your.json")          # refuses to start if recipient is not allowlisted
store = Store(cfg.data_dir / "orders.db")
order = create_order(cfg, store, "5", "USDC", label="Example Shop")
req = payment_request(cfg, order)       # req["solana_pay_url"] is the link to pay
# later, with a read-only RPC client:
Verifier(cfg, store, RpcClient(cfg.rpc_url)).run_once()  # RpcClient requires an explicit URL
```

`RpcClient` has no default URL; you must pass one, usually `cfg.rpc_url`. `parse_payment` and `memo_order_ids` are pure functions over a `getTransaction(jsonParsed)` result. `amount_status(received, expected)` returns `"underpaid"`, `"exact"`, or `"overpaid"`. `build_url` can take one reference or a list of them; `create_order` / `payment_request` always use a single generated reference.

Other public names: `Config`, `ConfigError`, `OrderError`, `RpcError`, `MEMO_PROGRAMS`, `amount_to_str`, `str_to_atomic`, `is_finalized`, `is_valid_pubkey`, `validate_rpc_url`.

`Verifier.attach_signature(order_id, signature)` is the library form of `attach-sig`. If the transaction carries this order's reference or memo, the usual amount rules apply. If it has neither, the payment is recorded as `needs_review` and is never auto-accepted. The signature is fetched with `commitment: "finalized"`; this path does not consult a signature listing's `confirmationStatus`.

## Security and known limits

Full detail is in [docs/SECURITY.md](docs/SECURITY.md). In short:

- This software is not audited. An earlier automated static review of related code is not an audit of this library. Use it at your own risk. There is no security guarantee.
- Matching is by reference or anchored memo only. There is no amount-only matching path, on purpose, and no switch that turns it back on.
- Only signatures with `confirmationStatus` equal to `finalized` are used on the scan paths. A missing status is treated as not finalized. A memo-scan cursor is not advanced past unfinalized signatures.
- The recipient and allowlist come only from the config file. `$SOLANA_RPC_URL`, `$SOLANA_PAY_VERIFY_CONFIG`, and `$SOLANA_PAY_VERIFY_DATA_DIR` only choose an RPC URL, a config path, and a data directory.
- The RPC URL must be HTTPS (HTTP is allowed only on loopback). An empty URL is refused, and `RpcClient` has no silent mainnet default.
- The bundled example recipient is refused on official mainnet, detected from the cluster name, the RPC host, or an optional `network.genesis_hash` — not only from an exact cluster string.
- USDC/SPL memo scanning needs the recipient's token account to exist. The reference path works even if it does not yet.
- Public RPC endpoints are rate-limited. A busy shop should set `$SOLANA_RPC_URL` to a keyed endpoint. Do not commit that key.
- For Token-2022 transfers that charge a fee, the amount checked is what the recipient actually received, not what the sender paid.
- SOL amounts are whatever you put on the order at creation time. This library does not quote FX rates.
- The order database defaults to `data/orders.db` (gitignored) and is created mode `0600`. Never commit a keypair, a `.env` with a keyed RPC URL, or a production config that you consider private.
- This does not protect against a compromised RPC node, a config that allowlists the wrong address, an operator who marks an order paid by some other process, or physical or social attacks on the merchant's own wallet. A pasted signature with no reference or memo is recorded as `needs_review` and is never auto-accepted.
- The optional `scripts/devnet_demo.py` only reads. It never creates a key or sends a transaction.

## Devnet demo (read-only)

`python3 scripts/devnet_demo.py --help` explains how to inspect an existing devnet transfer (by `--signature` or `--reference`), or how to make one yourself with a throwaway keypair you create and keep out of this repository. The script never writes or commits a key, and it never sends a transaction.

## Development

Unit tests use no network:

```bash
python3 -m unittest discover -s tests -t .
```

## Support / Tip jar

Tips are voluntary and support open-source tools; no perks or returns.

SOL (Solana): `EswD7FenHrwKLHpfNkEXZctd1Luz5yLKEsUjFv1TCA4H`

<img src="assets/tip-sol-qr.png" alt="QR code for the SOL tip address" width="160">

Optional EVM: `0x672791c02ff009e8ba37A4C59ed9E2e0F67D201d`


Tip page: https://solwhalelabs.github.io/solwhale-watch/tip/

## Licence

MIT, Copyright (c) 2026 SolWhale Labs, see `LICENSE`.

This is not financial advice, and it is not a hosted payment processor. This software is provided with no warranty, as set out in the licence.
