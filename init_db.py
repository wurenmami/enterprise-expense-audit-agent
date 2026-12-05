import os
import sqlite3
from contextlib import closing
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().with_name("enterprise_erp.db")
DB_PATH = Path(os.environ.get("ERP_DB_PATH") or DEFAULT_DB_PATH).expanduser().resolve()

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('FINANCE', 'AUDITOR', 'SUPERVISOR')),
    region TEXT CHECK (region IN ('北京', '广州')),
    CHECK (
        (role = 'SUPERVISOR' AND region IS NULL)
        OR (role IN ('FINANCE', 'AUDITOR') AND region IS NOT NULL)
    )
);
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
    nights INTEGER DEFAULT 1,
    region TEXT NOT NULL DEFAULT '北京' CHECK (region IN ('北京', '广州')),
    handler_id TEXT REFERENCES users(user_id),
    assigned_auditor_id TEXT REFERENCES users(user_id)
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
CREATE TABLE IF NOT EXISTS audit_access_logs (
    log_id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    claim_id TEXT NOT NULL REFERENCES sap_claims(claim_id),
    event_type TEXT NOT NULL CHECK (event_type IN ('VIEW', 'ACTION')),
    details TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

USERS = (
    ("finance-01", "普通财务", "FINANCE", "北京"),
    ("auditor-bj-01", "北京审计专员", "AUDITOR", "北京"),
    ("auditor-gz-01", "广州审计专员", "AUDITOR", "广州"),
    ("supervisor-01", "审计主管", "SUPERVISOR", None),  # NULL 表示北京和广州
)

CLAIMS = (
    ("EXP-20261201-089", "张伟", "P6", "差旅住宿费", "上海", 920.0,
     "2026-11-28", "携程个人垫付", "顺丰酒店管理有限公司", "PENDING", 1,
     "北京", "finance-01", "auditor-bj-01"),
    ("EXP-20261202-104", "李娜", "P8", "业务招待费", "北京", 3600.0,
     "2026-11-29", "线下餐厅开票", "京城御膳坊餐饮", "PENDING", 0,
     "北京", "finance-01", None),
    ("EXP-20261203-112", "王强", "P7", "办公用品采购", "上海", 4800.0,
     "2026-12-03", "对公转账", "上海晨光文具配送中心", "PENDING", 0,
     "广州", None, "auditor-gz-01"),
    ("EXP-20261204-201", "赵晨", "P6", "差旅住宿费", "北京", 620.0,
     "2026-12-04", "企业国旅差旅平台", "京北商务酒店", "PENDING", 1,
     "北京", "finance-01", None),
    ("EXP-20261204-202", "周敏", "P7", "差旅住宿费", "北京", 780.0,
     "2026-12-04", "企业国旅差旅平台", "京城旅行酒店", "PENDING", 1,
     "北京", None, None),
    ("EXP-20261203-203", "孙悦", "P8", "差旅住宿费", "北京", 1050.0,
     "2026-12-03", "企业国旅差旅平台", "北辰会议酒店", "PENDING", 1,
     "北京", None, None),
    ("EXP-20261204-301", "陈岚", "P6", "差旅住宿费", "广州", 1280.0,
     "2026-12-04", "企业国旅差旅平台", "穗城商务酒店", "PENDING", 2,
     "广州", None, None),
    ("EXP-20261203-302", "何璇", "P7", "差旅住宿费", "广州", 810.0,
     "2026-12-03", "企业国旅差旅平台", "岭南会展酒店", "PENDING", 1,
     "广州", None, None),
    ("EXP-20261129-303", "许鹏", "P6", "同城打车费", "广州", 96.0,
     "2026-11-29", "打车平台", "羊城出行", "PENDING", 0,
     "广州", None, None),
    ("EXP-20261202-304", "梁琪", "P7", "办公用品采购", "广州", 680.0,
     "2026-12-02", "对公转账", "越秀办公用品中心", "PENDING", 0,
     "广州", None, None),
)
APPROVALS = (("OA-9001", "张伟", "2026-11-28", "出差申请", "APPROVED"),)
INVOICES = (
    ("INV-881", "上海晨光文具配送中心", 4500.0, "2026-11-29", "APPROVED"),
    ("INV-882", "上海晨光文具配送中心", 3200.0, "2026-12-01", "APPROVED"),
)


def init_db(db_path=DB_PATH):
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)
        connection.executemany(
            """INSERT INTO users (user_id, display_name, role, region)
               VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO NOTHING""",
            USERS,
        )
        columns = {column[1] for column in connection.execute("PRAGMA table_info(sap_claims)")}
        if "nights" not in columns:
            connection.execute("ALTER TABLE sap_claims ADD COLUMN nights INTEGER DEFAULT 1")
            connection.execute("UPDATE sap_claims SET nights = 0 WHERE category NOT LIKE '%住宿%'")
        if "region" not in columns:
            connection.execute(
                """ALTER TABLE sap_claims ADD COLUMN region TEXT NOT NULL DEFAULT '北京'
                   CHECK (region IN ('北京', '广州'))"""
            )
            connection.execute("UPDATE sap_claims SET region = '广州' WHERE city IN ('广州', '广州市')")
            connection.executemany(
                "UPDATE sap_claims SET region = ? WHERE claim_id = ?",
                ((region, claim_id) for claim_id, *_, region, handler, auditor in CLAIMS),
            )
        if "handler_id" not in columns:
            connection.execute("ALTER TABLE sap_claims ADD COLUMN handler_id TEXT REFERENCES users(user_id)")
            connection.executemany(
                "UPDATE sap_claims SET handler_id = ? WHERE claim_id = ?",
                ((handler, claim_id) for claim_id, *_, handler, auditor in CLAIMS if handler is not None),
            )
        if "assigned_auditor_id" not in columns:
            connection.execute(
                "ALTER TABLE sap_claims ADD COLUMN assigned_auditor_id TEXT REFERENCES users(user_id)"
            )
            connection.executemany(
                "UPDATE sap_claims SET assigned_auditor_id = ? WHERE claim_id = ?",
                ((auditor, claim_id) for claim_id, *_, auditor in CLAIMS if auditor is not None),
            )
        connection.executemany(
            """INSERT INTO sap_claims
               (claim_id, applicant, grade, category, city, amount, invoice_date,
                payment_method, vendor_name, status, nights, region, handler_id, assigned_auditor_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
