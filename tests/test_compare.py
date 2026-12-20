import json
import os
import sys

# Ensure repository root is importable
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from compare_core import (
    compare_common_metadata,
    compare_source_objects,
    compare_table_metadata,
    format_oracle_data_type,
    is_system_generated_name,
    normalize_source,
)
from oracle_compare import (
    build_constraints_map,
    build_indexes_map,
    load_config,
)
import test_with_sqlite


def test_format_oracle_data_type_precision_and_defaults():
    assert format_oracle_data_type("NUMBER", 22, 10, 2, nullable="N") == "NUMBER(10,2) NOT NULL"
    assert format_oracle_data_type("NUMBER", 22, 10, 0, nullable="Y") == "NUMBER(10) NULL"
    assert format_oracle_data_type("NUMBER", 22, None, 0, nullable="N") == "INTEGER NOT NULL"
    assert format_oracle_data_type("NUMBER", 22, None, None, nullable="Y") == "NUMBER NULL"
    assert (
        format_oracle_data_type("VARCHAR2", 100, char_length=50, char_used="C", nullable="N", data_default="'A' ")
        == "VARCHAR2(50 CHAR) NOT NULL DEFAULT 'A'"
    )
    assert format_oracle_data_type("VARCHAR2", 20, char_length=20, char_used="B", nullable="Y") == "VARCHAR2(20 BYTE) NULL"
    assert format_oracle_data_type("DATE", 7, nullable="N") == "DATE NOT NULL"
    assert format_oracle_data_type("CLOB", 4000, nullable="Y") == "CLOB NULL"
    assert format_oracle_data_type("TIMESTAMP(6)", 11, nullable="N") == "TIMESTAMP(6) NOT NULL"


def test_is_system_generated_name():
    assert is_system_generated_name("SYS_C0012345") is True
    assert is_system_generated_name("SYS_IL000012345C00001$$") is True
    assert is_system_generated_name("PK_USERS") is False
    assert is_system_generated_name("IDX_ORDERS_DT") is False


def test_build_constraints_map_normalizes_sys_names_and_detects_columns():
    src = build_constraints_map(
        constraint_rows=[
            ("SYS_C0011111", "USERS", "C", "ENABLED", '"EMAIL" IS NOT NULL', None, None, None),
            ("PK_USERS", "USERS", "P", "ENABLED", None, None, None, None),
            ("FK_ORD_USR", "ORDERS", "R", "ENABLED", None, "USERS", "PK_USERS", "CASCADE"),
        ],
        col_rows=[
            ("PK_USERS", "ID", 1),
            ("FK_ORD_USR", "USER_ID", 1),
        ],
    )
    tgt = build_constraints_map(
        constraint_rows=[
            ("SYS_C0099999", "USERS", "C", "ENABLED", '"EMAIL" IS NOT NULL', None, None, None),
            ("PK_USERS", "USERS", "P", "ENABLED", None, None, None, None),
            ("FK_ORD_USR", "ORDERS", "R", "ENABLED", None, "USERS", "PK_USERS", "NO ACTION"),
        ],
        col_rows=[
            ("PK_USERS", "ID", 1),
            ("FK_ORD_USR", "USER_ID", 1),
        ],
    )
    stats, results = compare_common_metadata(src, tgt)
    assert stats["match"] == 2
    assert stats["diff"] == 1
    assert stats["src_only"] == 0
    assert stats["tgt_only"] == 0
    diff_item = next(r for r in results if r["status"] == "DIFF")
    assert diff_item["name"] == "FK_ORD_USR"


def test_build_indexes_map_includes_columns_and_expressions():
    src = build_indexes_map(
        index_rows=[("IDX_USER_EMAIL", "USERS", "FUNCTION-BASED NORMAL", "NONUNIQUE", "VALID")],
        col_rows=[("IDX_USER_EMAIL", "SYS_NC00001$", 1, "ASC")],
        expr_rows=[("IDX_USER_EMAIL", 1, 'LOWER("EMAIL")')],
    )
    tgt = build_indexes_map(
        index_rows=[("IDX_USER_EMAIL", "USERS", "NORMAL", "NONUNIQUE", "VALID")],
        col_rows=[("IDX_USER_EMAIL", "EMAIL", 1, "ASC")],
        expr_rows=[],
    )
    stats, results = compare_common_metadata(src, tgt)
    assert stats["diff"] == 1
    assert 'LOWER("EMAIL")' in results[0]["detail"]


def test_compare_table_metadata_column_level_diff():
    src_tables = {
        "USERS": {"ID": "NUMBER(10) NOT NULL", "NAME": "VARCHAR2(50 CHAR) NOT NULL", "EMAIL": "VARCHAR2(100 BYTE) NULL"},
        "SAME": {"ID": "NUMBER(10) NOT NULL"},
    }
    tgt_tables = {
        "USERS": {"ID": "NUMBER(10) NOT NULL", "NAME": "VARCHAR2(100 CHAR) NOT NULL", "PHONE": "VARCHAR2(20 BYTE) NULL"},
        "SAME": {"ID": "NUMBER(10) NOT NULL"},
    }
    stats, results = compare_table_metadata(src_tables, tgt_tables)
    assert stats == {"total": 2, "match": 1, "diff": 1, "src_only": 0, "tgt_only": 0}
    diff = next(r for r in results if r["name"] == "USERS")
    assert diff["column_diff"]["source_only"] == {"EMAIL": "VARCHAR2(100 BYTE) NULL"}
    assert diff["column_diff"]["target_only"] == {"PHONE": "VARCHAR2(20 BYTE) NULL"}
    assert diff["column_diff"]["modified"] == {
        "NAME": {"source": "VARCHAR2(50 CHAR) NOT NULL", "target": "VARCHAR2(100 CHAR) NOT NULL"}
    }


def test_compare_source_objects_normalizes_whitespace():
    src = {"P_TEST (PROCEDURE)": {"type": "PROCEDURE", "source": "CREATE OR REPLACE PROCEDURE p_test AS  \r\nBEGIN\r\n  NULL;  \r\nEND;\r\n"}}
    tgt = {"P_TEST (PROCEDURE)": {"type": "PROCEDURE", "source": "CREATE OR REPLACE PROCEDURE p_test AS\nBEGIN\n  NULL;\nEND;"}}
    assert normalize_source(src["P_TEST (PROCEDURE)"]["source"]) == normalize_source(tgt["P_TEST (PROCEDURE)"]["source"])
    stats, _ = compare_source_objects(src, tgt)
    assert stats["match"] == 1
    assert stats["diff"] == 0


def test_load_config_allows_percent_in_password(tmp_path):
    cfg_file = tmp_path / "config.ini"
    cfg_file.write_text(
        "[SOURCE]\nUSER = scott\nPASSWORD = p@ss%100%word\nDSN = localhost:1521/orcl\n",
        encoding="utf-8",
    )
    cfg = load_config(str(cfg_file))
    assert cfg.get("SOURCE", "PASSWORD") == "p@ss%100%word"


def test_sqlite_end_to_end_reuses_core(tmp_path):
    src_db = str(tmp_path / "source.db")
    tgt_db = str(tmp_path / "target.db")
    md_path = str(tmp_path / "report.md")
    json_path = str(tmp_path / "report.json")

    test_with_sqlite.setup_databases(src_db, tgt_db)
    test_with_sqlite.run_sqlite_compare(src_db, tgt_db, md_path, json_path)

    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)
    assert data["summary_stats"]["tables"]["diff"] == 1
    users_diff = next(t for t in data["details"]["tables"] if t["name"] == "USERS")
    assert "email" in users_diff["column_diff"]["source_only"]
    assert "phone" in users_diff["column_diff"]["target_only"]

    with open(md_path, encoding="utf-8") as f:
        md = f.read()
    assert "Source Only: email" in md
    assert "Target Only: phone" in md
