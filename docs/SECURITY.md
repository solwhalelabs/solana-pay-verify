# Security model

This library verifies Solana Pay transfers by reading public chain data. It does not hold keys, does not sign, and does not send funds.

This software has **not been formally audited**. An internal automated static review was done on the merchant payment verifier this library was extracted from. That review is not a formal security audit of this library or of the source, and it must not be described as one.

## Threat model (what the verifier is built to resist)

### No amount-only matching

A payment is matched only by a Solana Pay reference key or by an anchored order-ID memo. A transfer of the expected amount, on its own, never settles an order. There is no config switch that turns amount matching back on.

Memo matching is anchored so a short id cannot hit a longer look-alike (`ORD-1` does not match a memo of `ORD-12`).

### Finalized signatures only

The verifier looks at `confirmationStatus` on each signature. The value must be the string `finalized`. A missing `confirmationStatus` is treated as **not** finalized. Confirmed or processed signatures are ignored, and a memo-scan cursor is not advanced past them.

`getTransaction` is also requested with `commitment: "finalized"`.

### Recipient allowlist

The receiving address and the allowlist both come from the config file (`payment.recipient` and `payment.allowed_recipients`). Config load refuses to start if the recipient is not on that list.

There is no environment variable that sets the recipient, and no environment variable or runtime switch that bypasses the allowlist. `SOLANA_RPC_URL`, `SOLANA_PAY_VERIFY_CONFIG`, and `SOLANA_PAY_VERIFY_DATA_DIR` only choose an RPC URL, a config path, and a data directory.

The bundled example recipient is a generated public key with no known private key. It is refused if `network.cluster` is `mainnet` or `mainnet-beta`. Replace it with your own address before any real use.

### Recipient, mint, and amount checks

After a reference or memo match, the verifier checks:

- the transaction succeeded (`meta.err` is null);
- the recipient actually received a positive amount of the expected asset (SOL lamport delta, or SPL token-balance delta for `owner == recipient` and `mint ==` the configured mint, including Token-2022 `transferChecked`);
- the block time is not earlier than the order (minus a small clock-skew window);
- the signature has not already settled an order (payments table, signature primary key).

Underpayment or a payment after expiry is recorded as `needs_review` and is not auto-accepted. Overpayment is accepted and recorded; this tool cannot send a refund.

## What this does not protect against

- A compromised RPC node returning false data. Use an RPC you trust, especially in production.
- A merchant config that allowlists the wrong address. The allowlist only enforces what you put in the file.
- Operators who mark an order paid by some other process, or who paste a signature with no reference or memo (that path is recorded as `needs_review` and is never auto-accepted).
- Physical or social attacks on the merchant's own wallet.

## Operational notes

- Runtime data (the order database) defaults to `data/`, which is gitignored, and the file is created mode `0600`.
- Never commit a keypair, a `.env` with a keyed RPC URL, or a production config that you consider private.
- The optional `scripts/devnet_demo.py` only reads. Do not add signing or key generation to it.
