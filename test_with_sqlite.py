"""SQLite demo/test mode that directly reuses compare_core.py."""

import os
import sqlite3

from compare_core import (
    compare_common_metadata,
    compare_source_objects,
    compare_table_metadata,
    normalize_source,
    write_reports,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPORT_FILE = os.path.join(BASE_DIR, "report_sqlite.md")
LLM_REPORT_FILE = os.path.join(BASE_DIR, "report_sqlite_llm.json")
SOURCE_DB = os.path.join(BASE_DIR, "source.db")
TARGET_DB = os.path.join(BASE_DIR, "target.db")


def setup_databases(source_db: str = SOURCE_DB, target_db: str = TARGET_DB):
    """Create temporary SQLite Source/Target DBs for comparison testing."""
    print("1. 테스트용 임시 DB(Source/Target) 생성 중...")

    if os.path.exists(source_db):
        os.remove(source_db)
    with sqlite3.connect(source_db) as conn_src:
        cur_src = conn_src.cursor()
        cur_src.execute("CREATE TABLE USERS (id INTEGER PRIMARY KEY, name TEXT, email TEXT)")
        cur_src.execute("CREATE TABLE ORDERS (id INTEGER PRIMARY KEY, user_id INTEGER, amount REAL)")
        cur_src.execute("CREATE VIEW V_USER_SUMMARY AS SELECT id, name FROM USERS")
        cur_src.execute("CREATE INDEX IDX_USERS_NAME ON USERS(name)")
        conn_src.commit()

    if os.path.exists(target_db):
        os.remove(target_db)
    with sqlite3.connect(target_db) as conn_tgt:
        cur_tgt = conn_tgt.cursor()
        cur_tgt.execute("CREATE TABLE USERS (id INTEGER PRIMARY KEY, name TEXT, phone TEXT)")
        cur_tgt.execute("CREATE TABLE PRODUCTS (id INTEGER PRIMARY KEY, name TEXT)")
        cur_tgt.execute("CREATE VIEW V_USER_SUMMARY AS SELECT id, name, phone FROM USERS")
        cur_tgt.execute("CREATE INDEX IDX_USERS_PHONE ON USERS(phone)")
        conn_tgt.commit()
    print("   -> 생성 완료.")


def fetch_table_metadata(cursor) -> dict:
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    tables = {}
    for (t_name,) in cursor.fetchall():
        safe_name = t_name.replace('"', '""')
        cursor.execute(f'PRAGMA table_info("{safe_name}")')
        for row in cursor.fetchall():
            col_name = row[1]
            col_def = f"{row[2]} {'NOT NULL' if row[3] else 'NULL'}"
            tables.setdefault(t_name, {})[col_name] = col_def
    return tables


def fetch_indexes(cursor) -> dict:
    cursor.execute(
        "SELECT name, tbl_name FROM sqlite_master "
        "WHERE type='index' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    return {row[0]: f"Table: {row[1]}" for row in cursor.fetchall()}


def fetch_views_as_source(cursor) -> dict:
    cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='view' ORDER BY name")
    return {row[0]: {"type": "VIEW", "source": row[1]} for row in cursor.fetchall() if row[1]}


def _normalize_sqlite_view(code: str) -> str:
    formatted = code.replace(" SELECT", "\nSELECT").replace(" FROM", "\nFROM")
    return normalize_source(formatted)


def run_sqlite_compare(
    source_db: str = SOURCE_DB,
    target_db: str = TARGET_DB,
    report_path: str = REPORT_FILE,
    llm_report_path: str = LLM_REPORT_FILE,
):
    """Run comparison using the real compare_core module."""
    conn_src = sqlite3.connect(source_db)
    conn_tgt = sqlite3.connect(target_db)
    try:
        cur_src, cur_tgt = conn_src.cursor(), conn_tgt.cursor()
        stat_tab, res_tab = compare_table_metadata(
            fetch_table_metadata(cur_src), fetch_table_metadata(cur_tgt)
        )
        stat_idx, res_idx = compare_common_metadata(
            fetch_indexes(cur_src), fetch_indexes(cur_tgt)
        )
        stat_views, res_views = compare_source_objects(
            fetch_views_as_source(cur_src),
            fetch_views_as_source(cur_tgt),
            normalize_fn=_normalize_sqlite_view,
        )
    finally:
        conn_tgt.close()
        conn_src.close()

    sections = [
        {"key": "tables", "title": "1. 테이블 비교", "kind": "metadata", "stats": stat_tab, "results": res_tab},
        {"key": "indexes", "title": "2. 인덱스 비교", "kind": "metadata", "stats": stat_idx, "results": res_idx},
        {"key": "views", "title": "3. View (PL/SQL) 비교", "kind": "source", "stats": stat_views, "results": res_views},
    ]

    write_reports(
        report_path=report_path,
        llm_report_path=llm_report_path,
        source_label=source_db,
        target_label=target_db,
        sections=sections,
        title="🔍 SQLite 테스트 비교 리포트",
    )


def main():
    print("=== SQLite 테스트 모드: Oracle 비교 로직 검증 ===")
    setup_databases()
    print("\n2. 메타데이터 비교 수행 중...")
    run_sqlite_compare()
    print(f"\n완료되었습니다. 결과 파일: {REPORT_FILE}")
    print(f"LLM용 JSON 리포트: {LLM_REPORT_FILE}")


if __name__ == "__main__":
    main()
