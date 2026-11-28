"""Optional SQLite order store. Lives under data/ (gitignored), never in the repo."""
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, currency TEXT NOT NULL,
  amount_atomic INTEGER NOT NULL, reference TEXT NOT NULL UNIQUE,
  label TEXT, message TEXT, status TEXT NOT NULL,
  created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
  paid_at INTEGER, signature TEXT, paid_atomic INTEGER, match_method TEXT,
  last_checked INTEGER DEFAULT 0, note TEXT,
  overpayment_atomic INTEGER, amount_status TEXT, payer TEXT, mint TEXT
);
CREATE TABLE IF NOT EXISTS payments(
  signature TEXT PRIMARY KEY, order_id TEXT NOT NULL, amount_atomic INTEGER, mint TEXT,
  payer TEXT, block_time INTEGER, recorded_at INTEGER NOT NULL, outcome TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if self.path != ":memory:":
            os.chmod(self.path, 0o600)

    def q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def get_order(self, order_id):
        r = self.q("SELECT * FROM orders WHERE id=?", (order_id,))
        return dict(r[0]) if r else None

    def pending(self):
        return [dict(r) for r in self.q("SELECT * FROM orders WHERE status='pending' ORDER BY created_at")]

    def list_orders(self, limit=200, status=None):
        if status:
            return [dict(r) for r in self.q(
                "SELECT * FROM orders WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit))]
        return [dict(r) for r in self.q("SELECT * FROM orders ORDER BY created_at DESC LIMIT ?", (limit,))]

    def signature_used(self, sig):
        return bool(self.q("SELECT 1 FROM payments WHERE signature=?", (sig,)))

    def kv_get(self, k):
        r = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return r[0]["v"] if r else None

    def kv_set(self, k, v):
        with self.lock:
            self.db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def insert_order(self, o):
        row = {"label": None, "message": None, **o}
        with self.lock:
            self.db.execute(
                "INSERT INTO orders(id,currency,amount_atomic,reference,label,message,"
                "status,created_at,expires_at)"
                " VALUES(:id,:currency,:amount_atomic,:reference,:label,:message,"
                "'pending',:created_at,:expires_at)",
                row)

    def touch(self, order_id, now=None):
        with self.lock:
            self.db.execute("UPDATE orders SET last_checked=? WHERE id=?",
                            (int(time.time() if now is None else now), order_id))

    def settle(self, order_id, sig, paid_atomic, mint, payer, block_time, method, now,
               outcome="paid", note=None, overpayment_atomic=0, amount_status=None):
        """Atomically record a payment signature and update the order. Returns True if this call recorded the signature."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                try:
                    self.db.execute(
                        "INSERT INTO payments(signature,order_id,amount_atomic,mint,payer,block_time,recorded_at,outcome)"
                        " VALUES(?,?,?,?,?,?,?,?)",
                        (sig, order_id, paid_atomic, mint, payer, block_time, now, outcome))
                except sqlite3.IntegrityError:
                    self.db.execute("ROLLBACK")
                    return False
                if outcome == "paid":
                    cur = self.db.execute(
                        "UPDATE orders SET status='paid', paid_at=?, signature=?, paid_atomic=?, match_method=?, "
                        "payer=?, mint=?, overpayment_atomic=?, amount_status=?, note=? "
                        "WHERE id=? AND status='pending'",
                        (now, sig, paid_atomic, method, payer, mint, overpayment_atomic, amount_status, note, order_id))
                    if cur.rowcount != 1:
                        self.db.execute("ROLLBACK")
                        return False
                else:
                    self.db.execute(
                        "UPDATE orders SET status='needs_review', signature=?, paid_atomic=?, match_method=?, "
                        "payer=?, mint=?, overpayment_atomic=?, amount_status=?, note=? "
                        "WHERE id=? AND status='pending'",
                        (sig, paid_atomic, method, payer, mint, overpayment_atomic, amount_status, note, order_id))
                self.db.execute("COMMIT")
                return True
            except Exception:
                try:
                    self.db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def expire_old(self, now, grace):
        with self.lock:
            cur = self.db.execute(
                "UPDATE orders SET status='expired' WHERE status='pending' AND expires_at + ? < ?",
                (grace, now))
            return cur.rowcount

    def close(self):
        with self.lock:
            self.db.close()
