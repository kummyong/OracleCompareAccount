"""Oracle schema & PL/SQL comparison tool using python-oracledb."""

import argparse
import configparser
import os
import re
import sys

from compare_core import (
    assign_unique_keys,
    compare_common_metadata,
    compare_source_objects,
    compare_table_metadata,
    find_column_order_differences,
    format_oracle_data_type,
    is_identity_sequence_name,
    is_system_generated_name,
    normalize_source,
    strip_schema_prefix,
    write_reports,
)

# 실행 위치(CWD)와 무관하게 스크립트 기준 경로 사용
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPORT_FILE = os.path.join(BASE_DIR, "report.md")
LLM_REPORT_FILE = os.path.join(BASE_DIR, "report_llm.json")
CONFIG_FILE = os.path.join(BASE_DIR, "config.ini")

# --exit-code를 줬을 때의 종료 코드. 1은 접속 오류 등, 2는 잘못된 옵션(argparse)이 이미 쓴다.
EXIT_INCOMPLETE = 1
EXIT_DIFFERENT = 3


def load_config(config_path: str = CONFIG_FILE) -> configparser.ConfigParser:
    """Load INI config safely without '%' interpolation errors in passwords."""
    if not os.path.exists(config_path):
        print(f"오류: 설정 파일 '{config_path}'을 찾을 수 없습니다.")
        sys.exit(1)

    config = configparser.ConfigParser(interpolation=None)
    config.read(config_path, encoding="utf-8")
    return config


THICK_REQUIRED_CODES = ("DPY-3001", "DPY-3010", "DPY-3015", "ORA-12660")


def enable_thick_mode(oracledb, lib_dir: str):
    """lib_dir이 있으면 Thick 모드를 켭니다. 'auto'면 PATH에서 Oracle Client를 찾습니다."""
    lib_dir = (lib_dir or "").strip().strip('"')
    if not lib_dir:
        return
    # 같은 값으로 여러 번 불러도 처음 한 번만 적용됩니다.
    if lib_dir.lower() == "auto":
        oracledb.init_oracle_client()
    else:
        oracledb.init_oracle_client(lib_dir=lib_dir)


def get_connection(config: configparser.ConfigParser, section: str):
    """Connect to Oracle DB using python-oracledb (Thin mode by default)."""
    try:
        import oracledb
    except ImportError:
        print(
            "오류: 'oracledb' 패키지가 설치되어 있지 않습니다. "
            "'pip install oracledb'로 설치해 주세요."
        )
        sys.exit(1)

    lib_dir = os.environ.get("ORACLE_CLIENT_LIB_DIR") or config.get("ORACLE", "CLIENT_LIB_DIR", fallback="")
    try:
        enable_thick_mode(oracledb, lib_dir)
    except Exception as e:
        print(
            f"오류: Oracle Client를 불러오지 못했습니다 (CLIENT_LIB_DIR={lib_dir!r}). "
            "oci.dll이 들어 있는 폴더인지, 파이썬과 Oracle Client가 모두 64비트인지 확인하세요."
            f" 원인: {e}"
        )
        sys.exit(1)

    try:
        user = config.get(section, "USER")
        password = config.get(section, "PASSWORD")
        dsn = config.get(section, "DSN")

        conn = oracledb.connect(user=user, password=password, dsn=dsn)
        print(f"{section} DB에 성공적으로 연결되었습니다. (DSN: {dsn})")
        return conn
    except Exception as e:
        print(f"{section} DB 연결 오류: {e}")
        if oracledb.is_thin_mode() and any(code in str(e) for code in THICK_REQUIRED_CODES):
            print("  -> Thin 모드로는 접속할 수 없는 DB입니다. config.ini의 [ORACLE] CLIENT_LIB_DIR에 Oracle Client 폴더를 지정하세요.")
        sys.exit(1)


# Oracle이 자동으로 만드는 TYPE 이름 (SYS_PLSQL_12345_9_1, SYSTP...==)
_AUTO_TYPE_RE = re.compile(r"^(?:SYS_PLSQL_|SYSTP)")


def fetch_current_schema(cursor) -> str:
    """Return the schema the session resolves unqualified names against."""
    cursor.execute("SELECT SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') FROM dual")
    return cursor.fetchone()[0]


def fetch_table_metadata(cursor, schema=None) -> dict:
    """Fetch table column definitions excluding Recyclebin (BIN$) tables."""
    query = """
    SELECT
        c.table_name,
        c.column_name,
        c.data_type,
        c.data_length,
        c.data_precision,
        c.data_scale,
        c.char_length,
        c.char_used,
        c.nullable,
        c.data_default
    FROM user_tab_columns c
    INNER JOIN user_tables t ON t.table_name = c.table_name
    WHERE c.table_name NOT LIKE 'BIN$%'
      AND c.table_name NOT IN (SELECT mview_name FROM user_mviews)
    ORDER BY c.table_name, c.column_id
    """
    cursor.execute(query)
    tables = {}
    for row in cursor:
        (
            t_name,
            c_name,
            d_type,
            d_len,
            d_prec,
            d_scale,
            char_len,
            char_used,
            nullable,
            d_default,
        ) = row
        tables.setdefault(t_name, {})[c_name] = format_oracle_data_type(
            data_type=d_type,
            data_length=d_len,
            data_precision=d_prec,
            data_scale=d_scale,
            char_length=char_len,
            char_used=char_used,
            nullable=nullable,
            data_default=d_default,
            schema=schema,
        )
    return tables


def _normalize_search_condition(value, schema=None) -> str:
    if value is None:
        return ""
    return " ".join(strip_schema_prefix(str(value), schema).split())


def build_constraints_map(constraint_rows, col_rows, schema=None) -> dict:
    """Build comparable constraint map with column lists and normalized SYS_* names.

    constraint_rows: (constraint_name, table_name, constraint_type, status,
                      search_condition, r_owner, r_table_name, r_constraint_name, delete_rule)
    col_rows: (constraint_name, column_name, position)
    schema: 접속 스키마명. CHECK 조건/FK 대상의 자기 스키마 접두어를 제거하는 데 사용.
    """
    cols_by_cons = {}
    for c_name, col_name, _pos in col_rows:
        cols_by_cons.setdefault(c_name, []).append(col_name)

    entries = []
    for row in constraint_rows:
        (c_name, t_name, c_type, status, search_cond,
         r_owner, r_table, r_cons, delete_rule) = row
        cols = cols_by_cons.get(c_name, [])
        cols_str = ", ".join(cols) if cols else "-"
        cond_str = _normalize_search_condition(search_cond, schema)

        if is_system_generated_name(c_name):
            # DB마다 자동 생성 번호(SYS_C00xxx)가 달라 오탐되는 것을 방지하기 위해 의미 기반 키 사용
            sig = cond_str if cond_str else cols_str
            key = f"{t_name} [SYS:{c_type}] ({sig})"
        else:
            key = c_name

        parts = [f"{t_name} [{c_type}] ({cols_str})"]
        if cond_str:
            parts.append(f"CHECK({cond_str})")
        if c_type == "R" and (r_table or r_cons):
            if r_table:
                target = r_table
            elif r_cons and not is_system_generated_name(r_cons):
                target = r_cons
            else:
                # 참조 대상 조회 권한이 없고 이름도 자동 생성이면 DB마다 달라지므로 숨김
                target = "(unknown)"
            # 같은 스키마를 참조하면 소유자를 생략 (Source/Target 스키마명이 달라도 일치)
            if r_owner and schema and r_owner.upper() != schema.upper():
                target = f"{r_owner}.{target}"
            ref = f"REF {target}"
            if delete_rule and delete_rule != "NO ACTION":
                ref += f" ON DELETE {delete_rule}"
            parts.append(ref)
        parts.append(status)
        entries.append((key, " - ".join(parts)))

    return assign_unique_keys(entries)


def fetch_constraints(cursor, schema=None) -> dict:
    """Fetch constraints with column compositions, FK targets, and CHECK conditions."""
    cons_query = """
    SELECT
        c.constraint_name,
        c.table_name,
        c.constraint_type,
        c.status,
        c.search_condition,
        c.r_owner,
        rc.table_name AS r_table_name,
        c.r_constraint_name,
        c.delete_rule
    FROM user_constraints c
    LEFT JOIN all_constraints rc
           ON rc.owner = c.r_owner
          AND rc.constraint_name = c.r_constraint_name
    WHERE c.constraint_type IN ('P', 'R', 'U', 'C')
      AND c.table_name NOT LIKE 'BIN$%'
    ORDER BY c.table_name, c.constraint_name
    """
    cursor.execute(cons_query)
    constraint_rows = list(cursor)

    col_query = """
    SELECT constraint_name, column_name, position
    FROM user_cons_columns
    WHERE table_name NOT LIKE 'BIN$%'
    ORDER BY constraint_name, position
    """
    cursor.execute(col_query)
    col_rows = list(cursor)

    return build_constraints_map(constraint_rows, col_rows, schema)


def build_indexes_map(index_rows, col_rows, expr_rows=None, schema=None) -> dict:
    """Build comparable index map with column lists/expressions and normalized SYS_* names.

    index_rows: (index_name, table_name, index_type, uniqueness, status)
    col_rows: (index_name, column_name, column_position, descend)
    expr_rows: (index_name, column_position, column_expression)
    """
    expr_map = {}
    if expr_rows:
        for i_name, pos, expr in expr_rows:
            expr_map[(i_name, pos)] = _normalize_search_condition(expr, schema)

    cols_by_idx = {}
    for i_name, col_name, pos, descend in col_rows:
        label = expr_map.get((i_name, pos), col_name)
        if descend and descend.upper() == "DESC":
            label = f"{label} DESC"
        cols_by_idx.setdefault(i_name, []).append(label)

    entries = []
    for i_name, t_name, idx_type, uniqueness, status in index_rows:
        cols_str = ", ".join(cols_by_idx.get(i_name, [])) or "-"
        if is_system_generated_name(i_name):
            key = f"{t_name} [SYS:{uniqueness}] ({cols_str})"
        else:
            key = i_name
        entries.append((key, f"{t_name} [{uniqueness}/{idx_type}] ({cols_str}) - {status}"))

    return assign_unique_keys(entries)


def fetch_indexes(cursor, schema=None) -> dict:
    """Fetch indexes including column lists and function-based index expressions."""
    idx_query = """
    SELECT index_name, table_name, index_type, uniqueness, status
    FROM user_indexes
    WHERE table_name NOT LIKE 'BIN$%'
      AND index_type != 'LOB'
    ORDER BY table_name, index_name
    """
    cursor.execute(idx_query)
    index_rows = list(cursor)

    col_query = """
    SELECT index_name, column_name, column_position, descend
    FROM user_ind_columns
    WHERE table_name NOT LIKE 'BIN$%'
    ORDER BY index_name, column_position
    """
    cursor.execute(col_query)
    col_rows = list(cursor)

    expr_query = """
    SELECT index_name, column_position, column_expression
    FROM user_ind_expressions
    WHERE table_name NOT LIKE 'BIN$%'
    ORDER BY index_name, column_position
    """
    cursor.execute(expr_query)
    expr_rows = list(cursor)

    return build_indexes_map(index_rows, col_rows, expr_rows, schema)


def fetch_views(cursor, schema=None) -> dict:
    """Fetch view SQL definitions from USER_VIEWS."""
    query = """
    SELECT view_name, text
    FROM user_views
    ORDER BY view_name
    """
    cursor.execute(query)
    views = {}
    for view_name, text in cursor:
        source = strip_schema_prefix(str(text), schema) if text is not None else ""
        views[view_name] = {"type": "VIEW", "source": source}
    return views


def fetch_sequences(cursor) -> dict:
    """Fetch sequence attributes from USER_SEQUENCES."""
    query = """
    SELECT sequence_name, min_value, max_value, increment_by, cycle_flag, order_flag, cache_size
    FROM user_sequences
    ORDER BY sequence_name
    """
    cursor.execute(query)
    sequences = {}
    for name, min_v, max_v, inc_by, cycle_f, order_f, cache_sz in cursor:
        if is_identity_sequence_name(name):
            # IDENTITY 컬럼의 내부 시퀀스는 DB마다 번호가 달라 비교에서 제외 (컬럼 쪽에서 IDENTITY로 비교)
            continue
        sequences[name] = (
            f"MIN={min_v}, MAX={max_v}, INC={inc_by}, "
            f"CYCLE={cycle_f}, ORDER={order_f}, CACHE={cache_sz}"
        )
    return sequences


def fetch_sequence_positions(cursor) -> dict:
    """Fetch {sequence_name: (last_number, increment_by)}, without identity sequences."""
    cursor.execute("SELECT sequence_name, last_number, increment_by FROM user_sequences")
    return {n: (last, inc) for n, last, inc in cursor if not is_identity_sequence_name(n)}


def find_sequences_behind(src: dict, tgt: dict) -> list:
    """Return sequences whose Target position has not reached the Source position."""
    behind = []
    for name in sorted(set(src) & set(tgt)):
        (src_last, src_inc), (tgt_last, _) = src[name], tgt[name]
        if (tgt_last < src_last) if src_inc > 0 else (tgt_last > src_last):
            behind.append({"name": name, "source": src_last, "target": tgt_last})
    return behind


def fetch_mviews(cursor, schema=None) -> dict:
    """Fetch materialized view queries with their refresh settings."""
    cursor.execute("""
    SELECT mview_name, refresh_mode, refresh_method, build_mode, rewrite_enabled, query
    FROM user_mviews
    ORDER BY mview_name
    """)
    mviews = {}
    for name, mode, method, build, rewrite, query in cursor:
        header = f"-- REFRESH {method} ON {mode}, BUILD {build}, QUERY REWRITE {rewrite}\n"
        mviews[name] = {
            "type": "MATERIALIZED VIEW",
            "source": header + strip_schema_prefix(str(query or ""), schema),
        }
    return mviews


def fetch_synonyms(cursor, schema=None) -> dict:
    """Fetch private synonyms and what they point to."""
    cursor.execute("""
    SELECT synonym_name, table_owner, table_name, db_link
    FROM user_synonyms
    ORDER BY synonym_name
    """)
    synonyms = {}
    for name, owner, table, db_link in cursor:
        own = owner and schema and owner.upper() == schema.upper() and not db_link
        target = table if own or not owner else f"{owner}.{table}"
        synonyms[name] = f"FOR {target}" + (f"@{db_link}" if db_link else "")
    return synonyms


def fetch_partitions(cursor, schema=None) -> dict:
    """Fetch partitioning method, keys and partitions of partitioned tables."""
    cursor.execute("""
    SELECT name, column_name
    FROM user_part_key_columns
    WHERE object_type = 'TABLE' AND name NOT LIKE 'BIN$%'
    ORDER BY name, column_position
    """)
    keys = {}
    for table, column in cursor:
        keys.setdefault(table, []).append(column)

    # INTERVAL 파티션이 자동으로 만든 것은 데이터에 따라 달라지므로 제외
    cursor.execute("""
    SELECT table_name, partition_name, high_value
    FROM user_tab_partitions
    WHERE table_name NOT LIKE 'BIN$%' AND interval = 'NO'
    ORDER BY table_name, partition_position
    """)
    parts = {}
    for table, partition, high_value in cursor:
        label = "(자동 이름)" if re.match(r"SYS_P\d+$", partition) else partition
        if high_value:
            label += f" <{' '.join(str(high_value).split())}>"
        parts.setdefault(table, []).append(label)

    cursor.execute("""
    SELECT table_name, partitioning_type, subpartitioning_type, interval
    FROM user_part_tables
    WHERE table_name NOT LIKE 'BIN$%'
    ORDER BY table_name
    """)
    result = {}
    for table, method, sub_method, interval in cursor:
        text = f"{method} ({', '.join(keys.get(table, []))})"
        if interval:
            text += f" INTERVAL {strip_schema_prefix(str(interval), schema)}"
        if sub_method and sub_method != "NONE":
            text += f" SUBPARTITION BY {sub_method}"
        result[table] = f"{text}: {', '.join(parts.get(table, []))}"
    return result


def fetch_comments(cursor) -> dict:
    """Fetch table and column comments."""
    comments = {}
    cursor.execute("""
    SELECT table_name, comments
    FROM user_tab_comments
    WHERE comments IS NOT NULL AND table_name NOT LIKE 'BIN$%'
    """)
    for table, text in cursor:
        # Materialized View에 자동으로 붙는 주석에는 스키마명이 들어 있어 항상 달라지므로 제외
        if not text.startswith("snapshot table for snapshot "):
            comments[table] = normalize_source(text)
    cursor.execute("""
    SELECT table_name, column_name, comments
    FROM user_col_comments
    WHERE comments IS NOT NULL AND table_name NOT LIKE 'BIN$%'
    """)
    for table, column, text in cursor:
        comments[f"{table}.{column}"] = normalize_source(text)
    return comments


def fetch_grants(cursor) -> dict:
    """Fetch object privileges this schema granted to others."""
    cursor.execute("""
    SELECT table_name, privilege, grantee, grantable
    FROM user_tab_privs_made
    WHERE table_name NOT LIKE 'BIN$%' AND privilege != 'INHERIT PRIVILEGES'
    """)
    return assign_unique_keys(
        (f"{table}: {privilege} → {grantee}", "WITH GRANT OPTION" if grantable == "YES" else "GRANT")
        for table, privilege, grantee, grantable in cursor
    )


def fetch_plsql_source(cursor, schema=None) -> dict:
    """Fetch PL/SQL source code and attach trigger ENABLED/DISABLED status."""
    trigger_status = {}
    cursor.execute("SELECT trigger_name, status FROM user_triggers")
    for t_name, status in cursor:
        trigger_status[t_name] = status

    query = """
    SELECT name, type, text
    FROM user_source
    WHERE type IN ('PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY', 'TRIGGER', 'TYPE', 'TYPE BODY')
    ORDER BY name, type, line
    """
    cursor.execute(query)
    plsql_objects = {}
    for name, obj_type, text in cursor:
        if obj_type.startswith("TYPE") and _AUTO_TYPE_RE.match(name):
            continue
        key = f"{name} ({obj_type})"
        if key not in plsql_objects:
            header = ""
            if obj_type == "TRIGGER" and name in trigger_status:
                header = f"-- TRIGGER_STATUS: {trigger_status[name]}\n"
            plsql_objects[key] = {"type": obj_type, "source": header}
        plsql_objects[key]["source"] += text or ""
    # 여러 줄에 걸친 주석과 문자열을 구분하려면 줄을 모두 합친 뒤 처리해야 한다
    for obj in plsql_objects.values():
        obj["source"] = strip_schema_prefix(obj["source"], schema)
    return plsql_objects


def fetch_invalid_objects(cursor) -> list:
    query = """
    SELECT object_type, object_name
    FROM user_objects
    WHERE status = 'INVALID'
    ORDER BY object_type, object_name
    """
    cursor.execute(query)
    return [f"{row[0]}: {row[1]}" for row in cursor]


def run_compare(conn_src, conn_tgt) -> dict:
    """Compare both schemas, write the reports and return {"mismatches", "skipped"}."""
    skipped = []

    def optional(name, fetch, compare):
        """추가 항목은 조회에 실패해도 나머지 비교를 계속하고, 비교하지 못했다고 남긴다."""
        try:
            return compare(fetch(cur_src, schema_src), fetch(cur_tgt, schema_tgt))
        except Exception as e:
            print(f"  [경고] {name} 비교를 건너뜁니다: {e}")
            skipped.append({"name": name, "error": str(e)})
            return None

    with conn_src.cursor() as cur_src, conn_tgt.cursor() as cur_tgt:
        schema_src = fetch_current_schema(cur_src)
        schema_tgt = fetch_current_schema(cur_tgt)

        print("\n메타데이터를 추출 및 비교 중...")
        tables_src = fetch_table_metadata(cur_src, schema_src)
        tables_tgt = fetch_table_metadata(cur_tgt, schema_tgt)
        stat_tab, res_tab = compare_table_metadata(tables_src, tables_tgt)
        stat_cons, res_cons = compare_common_metadata(
            fetch_constraints(cur_src, schema_src), fetch_constraints(cur_tgt, schema_tgt)
        )
        stat_idx, res_idx = compare_common_metadata(
            fetch_indexes(cur_src, schema_src), fetch_indexes(cur_tgt, schema_tgt)
        )
        stat_views, res_views = compare_source_objects(
            fetch_views(cur_src, schema_src), fetch_views(cur_tgt, schema_tgt)
        )
        stat_seqs, res_seqs = compare_common_metadata(
            fetch_sequences(cur_src), fetch_sequences(cur_tgt)
        )
        stat_plsql, res_plsql = compare_source_objects(
            fetch_plsql_source(cur_src, schema_src), fetch_plsql_source(cur_tgt, schema_tgt)
        )
        invalid_objects = {
            "source": fetch_invalid_objects(cur_src),
            "target": fetch_invalid_objects(cur_tgt),
        }
        extra = [
            ("mviews", "8. Materialized View 비교", "source",
             optional("Materialized View", fetch_mviews, compare_source_objects)),
            ("synonyms", "9. 시노님 (Synonym) 비교", "metadata",
             optional("시노님", fetch_synonyms, compare_common_metadata)),
            ("partitions", "10. 파티션 (Partition) 비교", "metadata",
             optional("파티션", fetch_partitions, compare_common_metadata)),
            ("comments", "11. 주석 (Comment) 비교", "metadata",
             optional("주석", lambda cur, _schema: fetch_comments(cur), compare_common_metadata)),
            ("grants", "12. 권한 (Grant) 비교", "metadata",
             optional("권한", lambda cur, _schema: fetch_grants(cur), compare_common_metadata)),
        ]
        notes = {
            "column_order": find_column_order_differences(tables_src, tables_tgt),
            "sequence_behind": optional(
                "시퀀스 현재 번호", lambda cur, _schema: fetch_sequence_positions(cur), find_sequences_behind
            ) or [],
        }

    sections = [
        {"key": "tables", "title": "2. 테이블 (Table) 비교", "kind": "metadata", "stats": stat_tab, "results": res_tab},
        {"key": "constraints", "title": "3. 제약조건 (Constraint) 비교", "kind": "metadata", "stats": stat_cons, "results": res_cons},
        {"key": "indexes", "title": "4. 인덱스 (Index) 비교", "kind": "metadata", "stats": stat_idx, "results": res_idx},
        {"key": "views", "title": "5. 뷰 (View) 비교", "kind": "source", "stats": stat_views, "results": res_views},
        {"key": "sequences", "title": "6. 시퀀스 (Sequence) 비교", "kind": "metadata", "stats": stat_seqs, "results": res_seqs},
        {"key": "plsql", "title": "7. PL/SQL 소스 코드 비교", "kind": "source", "stats": stat_plsql, "results": res_plsql},
    ]
    for key, title, kind, compared in extra:
        if compared is not None:
            sections.append({"key": key, "title": title, "kind": kind, "stats": compared[0], "results": compared[1]})

    print("Markdown 및 JSON 리포트 생성 중...")
    write_reports(
        report_path=REPORT_FILE,
        llm_report_path=LLM_REPORT_FILE,
        source_label=conn_src.dsn,
        target_label=conn_tgt.dsn,
        sections=sections,
        invalid_objects=invalid_objects,
        notes=notes,
        skipped=skipped,
    )
    return {
        "mismatches": sum(s["stats"]["total"] - s["stats"]["match"] for s in sections),
        "skipped": skipped,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Oracle 스키마 및 PL/SQL 비교 도구")
    parser.add_argument(
        "--exit-code",
        action="store_true",
        help=f"불일치가 있으면 {EXIT_DIFFERENT}, 비교하지 못한 항목이 있으면 {EXIT_INCOMPLETE}로 끝냅니다 (기본은 0)",
    )
    args = parser.parse_args(argv)

    print("=== Oracle 스키마 및 PL/SQL 비교 도구 ===")
    config = load_config()

    conn_src = get_connection(config, "SOURCE")
    conn_tgt = None
    try:
        conn_tgt = get_connection(config, "TARGET")
        outcome = run_compare(conn_src, conn_tgt)
    finally:
        for conn in (conn_tgt, conn_src):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    print(f"\n✅ 비교 완료! 리포트가 생성되었습니다: {REPORT_FILE}")
    print(f"   LLM용 JSON 리포트: {LLM_REPORT_FILE}")
    print(f"   불일치 {outcome['mismatches']}건")
    if outcome["skipped"]:
        print(f"   ⚠️ 비교하지 못한 항목: {', '.join(s['name'] for s in outcome['skipped'])}")

    if not args.exit_code:
        return 0
    if outcome["skipped"]:
        return EXIT_INCOMPLETE
    return EXIT_DIFFERENT if outcome["mismatches"] else 0


if __name__ == "__main__":
    sys.exit(main())
