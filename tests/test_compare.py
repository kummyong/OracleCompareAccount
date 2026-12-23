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


def test_schema_prefix_in_string_literals_is_data():
    strip = strip_schema_prefix
    assert strip("x := 'HR.A' || HR.f(1)", "HR") == "x := 'HR.A' || f(1)"
    assert strip("x := 'it''s HR.A'; HR.p;", "HR") == "x := 'it''s HR.A'; p;"
    assert strip("x := q'[don't HR.A]'; HR.p;", "HR") == "x := q'[don't HR.A]'; p;"
    assert strip("x := nq'!don't HR.A!'; HR.p;", "HR") == "x := nq'!don't HR.A!'; p;"
    # 주석 안의 작은따옴표가 문자열 시작으로 읽히면 뒤의 접두어가 남는다
    assert strip("-- don't\nHR.p;", "HR") == "-- don't\np;"
    assert strip("/* don't\n HR.x */ \"HR\".\"P\"", "HR") == "/* don't\n x */ \"P\""
    assert strip('OTHER.HR.X "MY HR.X" OTHER."HR"."X"', "HR") == 'OTHER.HR.X "MY HR.X" OTHER."HR"."X"'


class _FakeDb:
    """조회 대상 뷰 이름으로 행을 돌려주는 가짜 연결."""

    def __init__(self, schema, rows, fail=()):
        self.dsn, self.schema, self.rows, self.fail = schema, schema, rows, fail
        self._result = []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def close(self):
        pass

    def execute(self, query):
        import re

        if "CURRENT_SCHEMA" in query:
            self._result = [(self.schema,)]
            return
        view = re.search(r"FROM (\w+)", query).group(1)
        if view in self.fail:
            raise RuntimeError(f"ORA-00942: {view}")
        rows = self.rows.get(view, [])
        if "last_number" in query:
            rows = self.rows.get("last_number", [])
        self._result = rows

    def fetchone(self):
        return self._result[0]

    def __iter__(self):
        return iter(self._result)


def _rows(schema, **changes):
    col = lambda t, c: (t, c, "DATE", 7, None, None, None, None, "Y", None)
    rows = {
        "user_tab_columns": [col("T1", "A"), col("T1", "B")],
        "user_source": [
            ("P1", "PROCEDURE", f"PROCEDURE {schema}.P1 IS /* it's\n"),
            ("P1", "PROCEDURE", f" ok */ BEGIN {schema}.p2; END;\n"),
            ("TY1", "TYPE", f"TYPE {schema}.TY1 AS OBJECT (A NUMBER)"),
            (f"SYS_PLSQL_{len(schema)}_1_1", "TYPE", "TYPE auto"),
        ],
        "user_mviews": [("MV1", "DEMAND", "FORCE", "IMMEDIATE", "N", f"SELECT * FROM {schema}.T1")],
        "user_synonyms": [("S1", schema, "T1", None), ("S2", "COMMON", "C", None), ("S3", "X", "Y", "LNK")],
        "user_part_key_columns": [("T1", "A")],
        "user_tab_partitions": [("T1", "P1", "10"), ("T1", f"SYS_P{len(schema)}", "20")],
        "user_part_tables": [("T1", "RANGE", "NONE", None)],
        "user_tab_comments": [("T1", "테이블 설명"), ("MV1", f"snapshot table for snapshot {schema}.MV1")],
        "user_col_comments": [("T1", "A", "컬럼 설명")],
        "user_tab_privs_made": [("T1", "SELECT", "APP", "NO")],
        "last_number": [("SEQ1", 100, 1), ("SEQ_DOWN", -5, -1), ("ISEQ$$_1", 9, 1)],
    }
    rows.update(changes)
    return rows


@pytest.fixture
def run_main(monkeypatch, tmp_path):
    def run(src, tgt, *argv):
        dbs = {"SOURCE": src, "TARGET": tgt}
        monkeypatch.setattr(oracle_compare, "load_config", lambda: None)
        monkeypatch.setattr(oracle_compare, "get_connection", lambda _cfg, section: dbs[section])
        monkeypatch.setattr(oracle_compare, "REPORT_FILE", str(tmp_path / "r.md"))
        monkeypatch.setattr(oracle_compare, "LLM_REPORT_FILE", str(tmp_path / "r.json"))
        code = oracle_compare.main(list(argv))
        return code, json.loads((tmp_path / "r.json").read_text("utf-8")), (tmp_path / "r.md").read_text("utf-8")

    return run


def test_same_objects_in_differently_named_schemas_match(run_main):
    code, data, _md = run_main(_FakeDb("HR", _rows("HR")), _FakeDb("HR_DEV", _rows("HR_DEV")), "--exit-code")
    assert not any(data["details"].values()), data["details"]
    assert code == 0
    assert data["summary_stats"]["plsql"]["total"] == 2  # 자동 생성 TYPE은 제외
    for key in ("mviews", "partitions", "grants"):
        assert data["summary_stats"][key]["match"] == 1
    assert data["summary_stats"]["synonyms"]["match"] == 3
    assert data["summary_stats"]["comments"]["match"] == 2
    assert data["notes"] == {"column_order": [], "sequence_behind": []}


def test_report_has_definitions_needed_to_write_ddl(run_main):
    tgt = _rows("HR_DEV", user_tab_columns=[], user_source=[("P1", "PROCEDURE", "PROCEDURE P1 IS BEGIN NULL; END;")])
    code, data, md = run_main(_FakeDb("HR", _rows("HR")), _FakeDb("HR_DEV", tgt), "--exit-code")
    assert code == oracle_compare.EXIT_DIFFERENT
    assert list(data["details"]["tables"][0]["columns"]) == ["A", "B"]
    plsql = {i["name"]: i for i in data["details"]["plsql"]}
    assert "BEGIN p2; END;" in plsql["P1 (PROCEDURE)"]["source_definition"]
    assert plsql["TY1 (TYPE)"]["source_definition"] == "TYPE TY1 AS OBJECT (A NUMBER)"
    assert "TYPE TY1 AS OBJECT" in md
    # 옵션이 없으면 차이가 있어도 전처럼 0
    assert run_main(_FakeDb("HR", _rows("HR")), _FakeDb("HR_DEV", tgt))[0] == 0


def test_new_sections_report_differences(run_main):
    tgt = _rows(
        "HR_DEV",
        user_mviews=[("MV1", "COMMIT", "FAST", "IMMEDIATE", "N", "SELECT * FROM T1")],
        user_synonyms=[("S1", "HR", "T1", None)],
        user_tab_partitions=[("T1", "P1", "10")],
        user_col_comments=[("T1", "A", "다른 설명")],
        user_tab_privs_made=[("T1", "SELECT", "APP", "YES")],
    )
    _code, data, _md = run_main(_FakeDb("HR", _rows("HR")), _FakeDb("HR_DEV", tgt))
    for key in ("mviews", "partitions", "comments", "grants"):
        assert data["summary_stats"][key]["diff"] == 1, key
    # Target 시노님이 Source 스키마를 직접 가리키면 차이로 보여야 함
    assert next(i for i in data["details"]["synonyms"] if i["name"] == "S1")["status"] == "DIFF"


def test_column_order_and_sequence_position_are_notes_only(run_main):
    base = _rows("HR_DEV")
    tgt = _rows(
        "HR_DEV",
        user_tab_columns=list(reversed(base["user_tab_columns"])),
        last_number=[("SEQ1", 50, 1), ("SEQ_DOWN", -1, -1)],
    )
    code, data, md = run_main(_FakeDb("HR", _rows("HR")), _FakeDb("HR_DEV", tgt), "--exit-code")
    assert code == 0
    assert data["notes"]["column_order"] == [{"name": "T1", "source": ["A", "B"], "target": ["B", "A"]}]
    assert [n["name"] for n in data["notes"]["sequence_behind"]] == ["SEQ1", "SEQ_DOWN"]
    assert "| SEQ1 | 100 | 50 |" in md


def test_failed_optional_query_is_reported_not_hidden(run_main):
    src = _FakeDb("HR", _rows("HR"))
    tgt = _FakeDb("HR_DEV", _rows("HR_DEV"), fail=("user_synonyms",))
    code, data, md = run_main(src, tgt, "--exit-code")
    assert code == oracle_compare.EXIT_INCOMPLETE
    assert "synonyms" not in data["summary_stats"]
    assert data["skipped"][0]["name"] == "시노님"
    assert "비교하지 못한 항목" in md and "ORA-00942" in md
    assert data["summary_stats"]["grants"]["match"] == 1  # 나머지는 계속 비교
