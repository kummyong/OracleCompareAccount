import json
import os
import sys

import pytest

# Ensure repository root is importable
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from compare_core import (
    compare_common_metadata,
    compare_source_objects,
    compare_table_metadata,
    assign_unique_keys,
    format_oracle_data_type,
    is_identity_sequence_name,
    is_system_generated_name,
    normalize_default,
    normalize_source,
    strip_schema_prefix,
)
import oracle_compare
from oracle_compare import (
    build_constraints_map,
    build_indexes_map,
    fetch_sequences,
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
    assert is_system_generated_name("SYS_LOB0000012345C00003$$") is True
    assert is_system_generated_name("SYS_IOT_TOP_75012") is True
    assert is_system_generated_name("PK_USERS") is False
    # 사용자가 직접 SYS_ 접두어로 지은 이름은 자동 생성으로 보지 않음
    assert is_system_generated_name("SYS_CUSTOMER_PK") is False
    assert is_system_generated_name("SYS_CONFIG") is False
    assert is_system_generated_name("SYS_C_ORDERS_FK") is False
    assert is_system_generated_name("IDX_ORDERS_DT") is False


def test_build_constraints_map_normalizes_sys_names_and_detects_columns():
    src = build_constraints_map(
        constraint_rows=[
            ("SYS_C0011111", "USERS", "C", "ENABLED", '"EMAIL" IS NOT NULL', None, None, None, None),
            ("PK_USERS", "USERS", "P", "ENABLED", None, None, None, None, None),
            ("FK_ORD_USR", "ORDERS", "R", "ENABLED", None, None, "USERS", "PK_USERS", "CASCADE"),
        ],
        col_rows=[
            ("PK_USERS", "ID", 1),
            ("FK_ORD_USR", "USER_ID", 1),
        ],
    )
    tgt = build_constraints_map(
        constraint_rows=[
            ("SYS_C0099999", "USERS", "C", "ENABLED", '"EMAIL" IS NOT NULL', None, None, None, None),
            ("PK_USERS", "USERS", "P", "ENABLED", None, None, None, None, None),
            ("FK_ORD_USR", "ORDERS", "R", "ENABLED", None, None, "USERS", "PK_USERS", "NO ACTION"),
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


def test_identity_default_is_normalized():
    assert normalize_default('"SCOTT"."ISEQ$$_75839".nextval') == "IDENTITY"
    assert normalize_default('"SCOTT_DEV"."ISEQ$$_91234".nextval ') == "IDENTITY"
    assert normalize_default('ISEQ$$_1.NEXTVAL') == "IDENTITY"
    assert is_identity_sequence_name("ISEQ$$_75839") is True
    assert is_identity_sequence_name("SEQ_ORDERS") is False

    src = format_oracle_data_type("NUMBER", 22, None, None, nullable="N",
                                  data_default='"SCOTT"."ISEQ$$_75839".nextval', schema="SCOTT")
    tgt = format_oracle_data_type("NUMBER", 22, None, None, nullable="N",
                                  data_default='"SCOTT_DEV"."ISEQ$$_91234".nextval', schema="SCOTT_DEV")
    assert src == tgt == "NUMBER NOT NULL DEFAULT IDENTITY"


def test_schema_prefix_is_stripped_from_defaults():
    src = format_oracle_data_type("NUMBER", 22, nullable="Y",
                                  data_default='"SCOTT"."SEQ_ORDERS".nextval', schema="SCOTT")
    tgt = format_oracle_data_type("NUMBER", 22, nullable="Y",
                                  data_default="scott_dev.seq_orders.nextval", schema="SCOTT_DEV")
    assert src == 'NUMBER NULL DEFAULT "SEQ_ORDERS".nextval'
    assert tgt == "NUMBER NULL DEFAULT seq_orders.nextval"
    # 다른 스키마 참조나 이름 일부만 겹치는 경우는 건드리지 않음
    assert strip_schema_prefix("OTHER.SEQ_A.nextval", "SCOTT") == "OTHER.SEQ_A.nextval"
    assert strip_schema_prefix("XSCOTT.SEQ_A.nextval", "SCOTT") == "XSCOTT.SEQ_A.nextval"
    assert strip_schema_prefix("'A'", "SCOTT") == "'A'"


def test_fk_to_own_schema_matches_across_schema_names():
    src = build_constraints_map(
        [("FK_ORD_USR", "ORDERS", "R", "ENABLED", None, "SCOTT", "USERS", "PK_USERS", "NO ACTION")],
        [("FK_ORD_USR", "USER_ID", 1)],
        schema="SCOTT",
    )
    tgt = build_constraints_map(
        [("FK_ORD_USR", "ORDERS", "R", "ENABLED", None, "SCOTT_DEV", "USERS", "PK_USERS", "NO ACTION")],
        [("FK_ORD_USR", "USER_ID", 1)],
        schema="SCOTT_DEV",
    )
    assert src == tgt
    assert "REF USERS" in src["FK_ORD_USR"]


def test_fk_to_other_schema_keeps_owner_and_hides_sys_name():
    cons = build_constraints_map(
        [
            ("FK_A", "ORDERS", "R", "ENABLED", None, "COMMON", "CODES", "PK_CODES", "NO ACTION"),
            # 참조 대상 조회 권한이 없어 테이블명이 NULL이고, 제약조건명도 자동 생성인 경우
            ("FK_B", "ORDERS", "R", "ENABLED", None, "COMMON", None, "SYS_C0055555", "NO ACTION"),
        ],
        [("FK_A", "CODE", 1), ("FK_B", "TYPE_CD", 1)],
        schema="SCOTT",
    )
    assert "REF COMMON.CODES" in cons["FK_A"]
    assert "REF COMMON.(unknown)" in cons["FK_B"]
    assert "SYS_C0055555" not in cons["FK_B"]


def test_sys_key_collisions_keep_every_constraint():
    rows = [
        ("SYS_C0000001", "T1", "C", "ENABLED", "COL1 > 0", None, None, None, None),
        ("SYS_C0000002", "T1", "C", "DISABLED", "COL1 > 0", None, None, None, None),
    ]
    cons = build_constraints_map(rows, [], schema="SCOTT")
    assert len(cons) == 2
    assert set(cons) == {"T1 [SYS:C] (COL1 > 0)", "T1 [SYS:C] (COL1 > 0) #2"}

    # 행 순서(=SYS 번호 순서)가 달라도 같은 키 배정 결과
    cons_rev = build_constraints_map(list(reversed(rows)), [], schema="SCOTT")
    assert cons == cons_rev


def test_assign_unique_keys_is_deterministic():
    assert assign_unique_keys([("K", "b"), ("K", "a"), ("J", "x")]) == {"K": "a", "K #2": "b", "J": "x"}


def test_build_indexes_map_collisions_and_schema_in_expressions():
    src = build_indexes_map(
        index_rows=[
            ("SYS_C0010001", "T1", "NORMAL", "UNIQUE", "VALID"),
            ("SYS_C0010002", "T1", "NORMAL", "UNIQUE", "UNUSABLE"),
            ("IDX_FN", "T1", "FUNCTION-BASED NORMAL", "NONUNIQUE", "VALID"),
        ],
        col_rows=[
            ("SYS_C0010001", "ID", 1, "ASC"),
            ("SYS_C0010002", "ID", 1, "ASC"),
            ("IDX_FN", "SYS_NC00005$", 1, "ASC"),
        ],
        expr_rows=[("IDX_FN", 1, '"SCOTT"."MY_FUNC"("NAME")')],
        schema="SCOTT",
    )
    assert len(src) == 3
    assert '"MY_FUNC"("NAME")' in src["IDX_FN"]
    assert "SCOTT" not in src["IDX_FN"]


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, _query):
        pass

    def __iter__(self):
        return iter(self._rows)


def test_fetch_sequences_skips_identity_sequences():
    cur = _FakeCursor([
        ("ISEQ$$_75839", 1, 999, 1, "N", "N", 20),
        ("SEQ_ORDERS", 1, 999, 1, "N", "N", 20),
    ])
    seqs = fetch_sequences(cur)
    assert list(seqs) == ["SEQ_ORDERS"]


class _FakeDriver:
    """oracledb 대신 넣어 어떤 순서로 불리는지 기록합니다."""

    def __init__(self, init_error=None, connect_error=None):
        import types

        self.calls = []
        self.defaults = types.SimpleNamespace()
        self._init_error = init_error
        self._connect_error = connect_error

    def init_oracle_client(self, **kwargs):
        self.calls.append(("init", kwargs))
        if self._init_error:
            raise self._init_error

    def is_thin_mode(self):
        return not any(c[0] == "init" for c in self.calls)

    def connect(self, **kwargs):
        self.calls.append(("connect", kwargs["dsn"]))
        if self._connect_error:
            raise self._connect_error
        return "conn"


def _oracle_config(lib_dir=None):
    import configparser

    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_dict({"SOURCE": {"USER": "u", "PASSWORD": "p", "DSN": "d"}})
    if lib_dir is not None:
        cfg.read_dict({"ORACLE": {"CLIENT_LIB_DIR": lib_dir}})
    return cfg


@pytest.mark.parametrize(
    "lib_dir, expected",
    [
        (None, [("connect", "d")]),  # [ORACLE] 구역이 없는 기존 config.ini
        ("", [("connect", "d")]),
        ("C:/client", [("init", {"lib_dir": "C:/client"}), ("connect", "d")]),
        ("auto", [("init", {}), ("connect", "d")]),
    ],
)
def test_thick_mode_is_optional(monkeypatch, lib_dir, expected):
    driver = _FakeDriver()
    monkeypatch.setitem(sys.modules, "oracledb", driver)
    monkeypatch.delenv("ORACLE_CLIENT_LIB_DIR", raising=False)
    assert oracle_compare.get_connection(_oracle_config(lib_dir), "SOURCE") == "conn"
    assert driver.calls == expected


def test_thick_mode_errors_are_explained(monkeypatch, capsys):
    monkeypatch.delenv("ORACLE_CLIENT_LIB_DIR", raising=False)
    driver = _FakeDriver(init_error=Exception("DPI-1047: not found"))
    monkeypatch.setitem(sys.modules, "oracledb", driver)
    with pytest.raises(SystemExit):
        oracle_compare.get_connection(_oracle_config("C:/wrong"), "SOURCE")
    assert "C:/wrong" in capsys.readouterr().out
    assert ("connect", "d") not in driver.calls  # Thin 모드로 넘어가지 않음

    monkeypatch.setitem(sys.modules, "oracledb", _FakeDriver(connect_error=Exception("DPY-3010: old server")))
    with pytest.raises(SystemExit):
        oracle_compare.get_connection(_oracle_config(), "SOURCE")
    assert "CLIENT_LIB_DIR" in capsys.readouterr().out
