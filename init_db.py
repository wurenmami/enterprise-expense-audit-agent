import os
import sqlite3
from contextlib import closing
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().with_name("enterprise_erp.db")
DB_PATH = Path(os.environ.get("ERP_DB_PATH") or DEFAULT_DB_PATH).expanduser().resolve()

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS sap_claims (
    claim_id TEXT PRIMARY KEY,
    applicant TEXT NOT NULL,
    grade TEXT NOT NULL,
    category TEXT NOT NULL,
    city TEXT NOT NULL,
    amount REAL NOT NULL,
    invoice_date TEXT NOT NULL,
    payment_method TEXT NOT NULL,
    vendor_name TEXT NOT NULL,
    status TEXT NOT NULL,
    nights INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS oa_approvals (
    approval_id TEXT PRIMARY KEY,
    applicant TEXT NOT NULL,
    approval_date TEXT NOT NULL,
    approval_type TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invoice_history (
    invoice_id TEXT PRIMARY KEY,
    vendor_name TEXT NOT NULL,
    amount REAL NOT NULL,
    invoice_date TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_logs (
    log_id INTEGER PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES sap_claims(claim_id),
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

CLAIMS = (
    ("EXP-20261201-089", "张伟", "P6", "差旅住宿费", "上海", 920.0,
     "2026-11-28", "携程个人垫付", "顺丰酒店管理有限公司", "PENDING", 1),
    ("EXP-20261202-104", "李娜", "P8", "业务招待费", "北京", 3600.0,
     "2026-11-29", "线下餐厅开票", "京城御膳坊餐饮", "PENDING", 0),
    ("EXP-20261203-112", "王强", "P7", "办公用品采购", "上海", 4800.0,
     "2026-12-03", "对公转账", "上海晨光文具配送中心", "PENDING", 0),
)
APPROVALS = (("OA-9001", "张伟", "2026-11-28", "出差申请", "APPROVED"),)
INVOICES = (
    ("INV-881", "上海晨光文具配送中心", 4500.0, "2026-11-29", "APPROVED"),
    ("INV-882", "上海晨光文具配送中心", 3200.0, "2026-12-01", "APPROVED"),
)


def init_db(db_path=DB_PATH):
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.executescript(SCHEMA)
        columns = {column[1] for column in connection.execute("PRAGMA table_info(sap_claims)")}
        if "nights" not in columns:
            connection.execute("ALTER TABLE sap_claims ADD COLUMN nights INTEGER DEFAULT 1")
            connection.execute("UPDATE sap_claims SET nights = 0 WHERE category NOT LIKE '%住宿%'")
        connection.executemany(
            """INSERT INTO sap_claims
               (claim_id, applicant, grade, category, city, amount, invoice_date,
                payment_method, vendor_name, status, nights)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(claim_id) DO NOTHING""", CLAIMS,
        )
        connection.executemany(
            """INSERT INTO oa_approvals VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(approval_id) DO NOTHING""", APPROVALS,
        )
        connection.executemany(
            """INSERT INTO invoice_history VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(invoice_id) DO NOTHING""", INVOICES,
        )


if __name__ == "__main__":
    init_db()
    print(f"数据库已初始化：{DB_PATH}")
