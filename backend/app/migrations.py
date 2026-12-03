"""Additive, idempotent upgrade of a V0.1 database to the V1 release candidate."""
from datetime import datetime, timedelta
import uuid


def migrate(conn, now: str) -> None:
    def add_column(table: str, name: str, definition: str):
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if name not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    conn.execute("BEGIN IMMEDIATE")
    try:
        add_column("files", "deleted_at", "TEXT")
        add_column("files", "converted_to_pdf", "INTEGER NOT NULL DEFAULT 0")
        for name, definition in {
            "expires_at": "TEXT", "parent_order_id": "TEXT", "reprint_reason": "TEXT",
            "reprint_key": "TEXT", "charged_amount_cents": "INTEGER", "payment_provider": "TEXT NOT NULL DEFAULT 'simulated'",
            "physical_agent_id": "TEXT", "physical_printer_name": "TEXT",
            "trial_request": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            add_column("orders", name, definition)
        for name, definition in {
            "active_execution_id": "TEXT", "last_phase": "TEXT", "last_error": "TEXT",
            "outbox_pending": "INTEGER NOT NULL DEFAULT 0",
            "physical_ready": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            add_column("devices", name, definition)
        conn.execute("""CREATE TABLE IF NOT EXISTS app_settings (
            id INTEGER PRIMARY KEY CHECK(id=1), quote_minutes INTEGER NOT NULL DEFAULT 30,
            unpaid_minutes INTEGER NOT NULL DEFAULT 30, held_hours INTEGER NOT NULL DEFAULT 24,
            updated_at TEXT NOT NULL)""")
        conn.execute("INSERT OR IGNORE INTO app_settings VALUES (1,30,30,24,?)", (now,))
        conn.execute("""CREATE TABLE IF NOT EXISTS guests (
            id TEXT PRIMARY KEY, owner TEXT UNIQUE NOT NULL, recovery_hash TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL, last_seen TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS guest_sessions (
            token_hash TEXT PRIMARY KEY, guest_id TEXT NOT NULL REFERENCES guests(id),
            created_at TEXT NOT NULL, last_seen TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tickets (
            id TEXT PRIMARY KEY, order_id TEXT NOT NULL, owner TEXT NOT NULL, category TEXT NOT NULL,
            description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', resolution TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS tickets_owner ON tickets(owner,created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS tickets_order ON tickets(order_id,created_at)")
        add_column("tickets", "print_issue", "TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS tickets_print_issue_order ON tickets(order_id) WHERE print_issue IS NOT NULL")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS orders_reprint_key ON orders(reprint_key) WHERE reprint_key IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS orders_parent ON orders(parent_order_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS sessions_guest ON guest_sessions(guest_id)")
        conn.execute("""CREATE TABLE IF NOT EXISTS deployment_settings (
            id INTEGER PRIMARY KEY CHECK(id=1), public_base_url TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL)""")
        conn.execute("INSERT OR IGNORE INTO deployment_settings VALUES (1,'',?)", (now,))
        conn.execute("""CREATE TABLE IF NOT EXISTS checkout_sessions (
            id TEXT PRIMARY KEY, order_id TEXT NOT NULL, owner TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            revoked_at TEXT, paid_at TEXT, last_used_at TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS checkout_order ON checkout_sessions(order_id,created_at)")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_decisions (
            order_id TEXT PRIMARY KEY REFERENCES orders(id), decision TEXT NOT NULL CHECK(decision IN ('approve','reject')),
            reason TEXT NOT NULL, decided_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS checkout_receipts (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, order_id TEXT UNIQUE NOT NULL,
            idempotency_key TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS refunds (
            id TEXT PRIMARY KEY, order_id TEXT UNIQUE NOT NULL, provider TEXT NOT NULL,
            status TEXT NOT NULL, amount_cents INTEGER NOT NULL, reason TEXT NOT NULL,
            source TEXT NOT NULL, idempotency_key TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""UPDATE orders SET charged_amount_cents=(SELECT amount_cents FROM quotes WHERE quotes.id=orders.quote_id)
            WHERE charged_amount_cents IS NULL""")
        settings = conn.execute("SELECT * FROM app_settings WHERE id=1").fetchone()
        # Preserve the creation timestamp of legacy unpaid/held orders; an upgrade
        # must not silently grant an old paid hold another day of retention.
        for row in conn.execute("SELECT id,created_at,print_status FROM orders WHERE expires_at IS NULL AND print_status IN ('awaiting_payment','held')").fetchall():
            delta = timedelta(minutes=settings["unpaid_minutes"]) if row["print_status"] == "awaiting_payment" else timedelta(hours=settings["held_hours"])
            expiry = (datetime.fromisoformat(row["created_at"]) + delta).isoformat(timespec="seconds")
            conn.execute("UPDATE orders SET expires_at=? WHERE id=?", (expiry, row["id"]))
        for row in conn.execute("""SELECT id,charged_amount_cents,updated_at FROM orders
            WHERE payment_provider='simulated' AND payment_status='simulated_refunded' AND charged_amount_cents>0
            AND id NOT IN (SELECT order_id FROM refunds)""").fetchall():
            conn.execute("INSERT INTO refunds VALUES (?,?,?,'simulated_refunded',?,?,?,?,?)",
                (uuid.uuid4().hex, row["id"], "simulated", row["charged_amount_cents"], "升级前已记录模拟退款，仅补全历史账务记录",
                 "legacy", "legacy-refund-" + row["id"], row["updated_at"]))
        conn.execute("PRAGMA user_version=3")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
