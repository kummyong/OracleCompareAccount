"""Shared schema comparison and report generation logic (DB-driver agnostic)."""

import difflib
import hashlib
import json
import re
from datetime import datetime

# Oracle이 자동 생성하는 이름 패턴만 정확히 매칭 (SYS_CUSTOMER_PK 같은 사용자 정의 이름 오인 방지)
#   SYS_C0012345, SYS_IL0000012345C00003$$, SYS_LOB0000012345C00003$$,
#   SYS_IOT_TOP_12345, SYS_IOT_OVER_12345
_SYS_NAME_RE = re.compile(
    r"^SYS_(?:C\d+|IL\d+C\d+\$\$|LOB\d+C\d+\$\$|IOT_(?:TOP|OVER)_\d+)$",
    re.IGNORECASE,
)

# 12c+ IDENTITY 컬럼용 내부 시퀀스 (ISEQ$$_75839)
_IDENTITY_SEQ_RE = re.compile(r"^ISEQ\$\$_\d+$", re.IGNORECASE)

# IDENTITY 컬럼의 DATA_DEFAULT: "SCOTT"."ISEQ$$_75839".nextval (스키마 접두어는 선택)
_IDENTITY_DEFAULT_RE = re.compile(
    r'^(?:(?:"[^"]+"|[A-Za-z0-9_$#]+)\.)?"?ISEQ\$\$_\d+"?\.nextval$',
    re.IGNORECASE,
)


def is_system_generated_name(name: str) -> bool:
    """Return True if an Oracle object name looks system-generated (e.g. SYS_C0012345)."""
    return bool(name and _SYS_NAME_RE.match(name))


def is_identity_sequence_name(name: str) -> bool:
    """Return True for internal IDENTITY-column sequences (ISEQ$$_nnnn)."""
    return bool(name and _IDENTITY_SEQ_RE.match(name))


# 주석, 문자열(q'[...]' 포함), 큰따옴표 이름. 주석 안의 작은따옴표를 문자열 시작으로 오인하지 않도록 함께 찾는다.
_SQL_TOKEN = (
    r"(?P<comment>--[^\n]*|/\*.*?\*/)"
    r"|(?P<literal>(?<![A-Za-z0-9_$#])n?q'(?:\[.*?\]|\{.*?\}|<.*?>|\(.*?\)|(?P<q>[^\s\[{<(]).*?(?P=q))'"
    r"|'(?:[^']|'')*')"
)


def strip_schema_prefix(text, schema):
    """Remove references to the connected schema ("SCOTT". / SCOTT.) from text.

    Source와 Target의 스키마명이 다르면(scott vs scott_dev) 정의가 같아도 불일치로
    판정되므로, 비교 전에 자기 스키마 접두어를 제거한다.
    문자열 값('SCOTT.A')은 데이터이므로 바꾸지 않는다.
    """
    if not text or not schema:
        return text
    escaped = re.escape(schema)
    prefix = rf'(?<![A-Za-z0-9_$#".])(?:"{escaped}"|{escaped})\s*\.\s*'
    pattern = re.compile(
        rf'{_SQL_TOKEN}|(?P<prefix>{prefix})|(?P<quoted>"[^"]*")', re.IGNORECASE | re.DOTALL
    )

    def replace(match):
        if match.lastgroup == "prefix":
            return ""
        if match.group("comment"):
            return re.sub(prefix, "", match.group(0), flags=re.IGNORECASE)
        return match.group(0)

    return pattern.sub(replace, text)


def normalize_default(data_default, schema=None):
    """Normalize a column DEFAULT expression for comparison.

    - IDENTITY 컬럼의 내부 시퀀스 참조는 'IDENTITY'로 치환 (DB마다 번호가 다름)
    - 접속 스키마 접두어 제거
    """
    if data_default is None:
        return None
    text = str(data_default).strip()
    if not text:
        return None
    if _IDENTITY_DEFAULT_RE.match(text):
        return "IDENTITY"
    return strip_schema_prefix(text, schema)


def assign_unique_keys(entries):
    """Build a dict from (key, value) pairs without silently dropping duplicates.

    의미 기반 키(SYS_* 정규화 키)가 겹치면 값 기준으로 정렬한 뒤 ' #2', ' #3' 접미어를
    붙여 모든 항목을 보존한다 (Source/Target 양쪽에서 같은 순서가 되도록 결정적으로 처리).
    """
    grouped = {}
    for key, value in entries:
        grouped.setdefault(key, []).append(value)

    result = {}
    for key, values in grouped.items():
        values = sorted(values)
        result[key] = values[0]
        for i, value in enumerate(values[1:], start=2):
            result[f"{key} #{i}"] = value
    return result


def normalize_source(code: str) -> str:
    """Normalize line endings and trailing whitespace for reliable source comparison."""
    if not code:
        return ""
    lines = code.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


def format_oracle_data_type(
    data_type: str,
    data_length=None,
    data_precision=None,
    data_scale=None,
    char_length=None,
    char_used=None,
    nullable: str = "Y",
    data_default=None,
    schema=None,
) -> str:
    """Format Oracle column metadata into accurate SQL-like type definitions."""
    dtype = (data_type or "").upper()

    if dtype == "NUMBER":
        if data_precision is not None:
            if data_scale is not None and data_scale != 0:
                type_str = f"NUMBER({data_precision},{data_scale})"
            elif data_scale == 0:
                type_str = f"NUMBER({data_precision})"
            else:
                type_str = f"NUMBER({data_precision})"
        elif data_scale == 0:
            type_str = "INTEGER"
        else:
            type_str = "NUMBER"
    elif dtype in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR"):
        if dtype in ("NVARCHAR2", "NCHAR"):
            size = char_length if char_length is not None else data_length
            type_str = f"{dtype}({size})" if size is not None else dtype
        else:
            unit = "CHAR" if char_used == "C" else "BYTE"
            size = char_length if (char_used == "C" and char_length is not None) else data_length
            type_str = f"{dtype}({size} {unit})" if size is not None else dtype
    elif dtype in ("RAW",):
        type_str = f"{dtype}({data_length})" if data_length is not None else dtype
    elif dtype in ("FLOAT",):
        type_str = f"FLOAT({data_precision})" if data_precision is not None else "FLOAT"
    elif dtype in ("DATE", "CLOB", "NCLOB", "BLOB", "LONG", "LONG RAW", "XMLTYPE", "BFILE", "ROWID"):
        type_str = dtype
    elif dtype.startswith("TIMESTAMP") or dtype.startswith("INTERVAL"):
        type_str = dtype
    else:
        type_str = f"{dtype}({data_length})" if data_length is not None else dtype

    null_str = "NULL" if nullable == "Y" else "NOT NULL"
    parts = [type_str, null_str]

    default_str = normalize_default(data_default, schema)
    if default_str:
        parts.append(f"DEFAULT {default_str}")

    return " ".join(parts)


def compare_common_metadata(src_dict: dict, tgt_dict: dict):
    """Compare flat dict metadata (constraints, indexes, sequences, etc.)."""
    results = []
    stats = {"total": 0, "match": 0, "diff": 0, "src_only": 0, "tgt_only": 0}
    all_keys = sorted(set(src_dict.keys()) | set(tgt_dict.keys()))
    stats["total"] = len(all_keys)

    for key in all_keys:
        item = {"name": key, "status": "", "detail": ""}
        if key not in src_dict:
            item["status"] = "TARGET_ONLY"
            item["detail"] = f"Target에만 존재 ({tgt_dict[key]})"
            stats["tgt_only"] += 1
        elif key not in tgt_dict:
            item["status"] = "SOURCE_ONLY"
            item["detail"] = f"Source에만 존재 ({src_dict[key]})"
            stats["src_only"] += 1
        elif src_dict[key] != tgt_dict[key]:
            item["status"] = "DIFF"
            item["detail"] = f"Source: {src_dict[key]} <br> Target: {tgt_dict[key]}"
            stats["diff"] += 1
        else:
            item["status"] = "MATCH"
            item["detail"] = "일치"
            stats["match"] += 1
        results.append(item)

    return stats, results


def compare_table_metadata(src_tables: dict, tgt_tables: dict):
    """Compare table metadata at the column level (added / removed / modified)."""
    results = []
    stats = {"total": 0, "match": 0, "diff": 0, "src_only": 0, "tgt_only": 0}
    all_tables = sorted(set(src_tables.keys()) | set(tgt_tables.keys()))
    stats["total"] = len(all_tables)

    for table in all_tables:
        item = {"name": table, "status": "", "detail": ""}
        if table not in src_tables:
            item["status"] = "TARGET_ONLY"
            item["detail"] = f"Target에만 존재 ({len(tgt_tables[table])}개 컬럼)"
            item["columns"] = tgt_tables[table]
            stats["tgt_only"] += 1
        elif table not in tgt_tables:
            item["status"] = "SOURCE_ONLY"
            item["detail"] = f"Source에만 존재 ({len(src_tables[table])}개 컬럼)"
            item["columns"] = src_tables[table]  # 컬럼 순서대로 (CREATE TABLE 작성용)
            stats["src_only"] += 1
        else:
            src_cols = src_tables[table]
            tgt_cols = tgt_tables[table]
            all_cols = sorted(set(src_cols.keys()) | set(tgt_cols.keys()))

            added = {}
            removed = {}
            modified = {}
            for col in all_cols:
                if col not in src_cols:
                    added[col] = tgt_cols[col]
                elif col not in tgt_cols:
                    removed[col] = src_cols[col]
                elif src_cols[col] != tgt_cols[col]:
                    modified[col] = {"source": src_cols[col], "target": tgt_cols[col]}

            if not added and not removed and not modified:
                item["status"] = "MATCH"
                item["detail"] = "일치"
                stats["match"] += 1
            else:
                item["status"] = "DIFF"
                diff_parts = []
                column_diff = {}
                if removed:
                    column_diff["source_only"] = removed
                    diff_parts.append(
                        "Source Only: " + ", ".join(f"{k} ({v})" for k, v in removed.items())
                    )
                if added:
                    column_diff["target_only"] = added
                    diff_parts.append(
                        "Target Only: " + ", ".join(f"{k} ({v})" for k, v in added.items())
                    )
                if modified:
                    column_diff["modified"] = modified
                    diff_parts.append(
                        "Modified: "
                        + ", ".join(
                            f"{k} [{v['source']} → {v['target']}]" for k, v in modified.items()
                        )
                    )
                item["detail"] = " <br> ".join(diff_parts)
                item["column_diff"] = column_diff
                stats["diff"] += 1

        results.append(item)

    return stats, results


def find_column_order_differences(src_tables: dict, tgt_tables: dict) -> list:
    """Return tables whose shared columns are laid out in a different order."""
    notes = []
    for table in sorted(set(src_tables) & set(tgt_tables)):
        src_order = [c for c in src_tables[table] if c in tgt_tables[table]]
        tgt_order = [c for c in tgt_tables[table] if c in src_tables[table]]
        if src_order != tgt_order:
            notes.append({"name": table, "source": src_order, "target": tgt_order})
    return notes


def compare_source_objects(src_objs: dict, tgt_objs: dict, normalize_fn=normalize_source):
    """Compare source-based objects (PL/SQL, Views, etc.) with whitespace normalization."""
    results = []
    stats = {"total": 0, "match": 0, "diff": 0, "src_only": 0, "tgt_only": 0}
    all_keys = sorted(set(src_objs.keys()) | set(tgt_objs.keys()))
    stats["total"] = len(all_keys)

    for key in all_keys:
        item = {"name": key, "status": "", "diff_text": ""}
        if key not in src_objs:
            item["status"] = "TARGET_ONLY"
            stats["tgt_only"] += 1
        elif key not in tgt_objs:
            item["status"] = "SOURCE_ONLY"
            item["source_definition"] = src_objs[key]["source"]
            stats["src_only"] += 1
        else:
            src_code = normalize_fn(src_objs[key]["source"])
            tgt_code = normalize_fn(tgt_objs[key]["source"])
            src_hash = hashlib.sha256(src_code.encode("utf-8")).hexdigest()
            tgt_hash = hashlib.sha256(tgt_code.encode("utf-8")).hexdigest()

            if src_hash != tgt_hash:
                item["status"] = "DIFF"
                diff = difflib.unified_diff(
                    src_code.splitlines(),
                    tgt_code.splitlines(),
                    fromfile="Source",
                    tofile="Target",
                    lineterm="",
                )
                item["diff_text"] = "\n".join(diff)
                item["source_definition"] = src_objs[key]["source"]
                stats["diff"] += 1
            else:
                item["status"] = "MATCH"
                stats["match"] += 1

        results.append(item)

    return stats, results


def _escape_md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def write_section_metadata(f, title: str, stats: dict, results: list):
    """Write a metadata comparison section to Markdown with collapsible matches."""
    f.write(f"## {title}\n\n")
    mismatch_total = stats["diff"] + stats["src_only"] + stats["tgt_only"]
    f.write(
        f"> **📊 요약**: 전체 **{stats['total']}**건 | ✅ 일치 **{stats['match']}** | "
        f"🔴 불일치 **{mismatch_total}** "
        f"(Source Only: {stats['src_only']}, Target Only: {stats['tgt_only']}, Diff: {stats['diff']})\n\n"
    )

    diff_items = [r for r in results if r["status"] != "MATCH"]
    if diff_items:
        f.write("### 🔴 불일치 항목\n")
        f.write("| 객체명 | 상태 | 상세 |\n| :--- | :--- | :--- |\n")
        for item in diff_items:
            status_label = (
                "Target Only"
                if item["status"] == "TARGET_ONLY"
                else "Source Only"
                if item["status"] == "SOURCE_ONLY"
                else "정의 불일치"
            )
            f.write(
                f"| {_escape_md_cell(item['name'])} | {status_label} | {_escape_md_cell(item['detail'])} |\n"
            )
        f.write("\n")
    else:
        f.write("모든 항목이 일치하거나 불일치 항목이 없습니다.\n\n")

    match_items = [r for r in results if r["status"] == "MATCH"]
    if match_items:
        f.write(
            f"<details><summary><b>✅ 일치하는 항목 ({len(match_items)}건) - 클릭하여 펼치기</b></summary>\n\n"
        )
        f.write("| 객체명 | 상태 |\n| :--- | :--- |\n")
        for item in match_items:
            f.write(f"| {_escape_md_cell(item['name'])} | 일치 |\n")
        f.write("\n</details>\n\n")

    f.write("---\n\n")


def write_section_source(f, title: str, stats: dict, results: list):
    """Write a source-code comparison section (PL/SQL, Views) to Markdown."""
    f.write(f"## {title}\n\n")
    mismatch_total = stats["diff"] + stats["src_only"] + stats["tgt_only"]
    f.write(
        f"> **📊 요약**: 전체 **{stats['total']}**건 | ✅ 일치 **{stats['match']}** | "
        f"🔴 불일치 **{mismatch_total}**\n\n"
    )

    diff_items = [r for r in results if r["status"] != "MATCH"]
    if not diff_items:
        f.write("모든 항목이 일치하거나 불일치 항목이 없습니다.\n\n")

    for item in diff_items:
        if item["status"] == "SOURCE_ONLY":
            f.write(f"### 🔴 {item['name']}\n- **결과:** Source에만 존재함\n\n")
            f.write("<details><summary><b>Source 정의 보기</b></summary>\n\n```sql\n")
            f.write(normalize_source(item.get("source_definition", "")))
            f.write("\n```\n</details>\n\n")
        elif item["status"] == "TARGET_ONLY":
            f.write(f"### 🔴 {item['name']}\n- **결과:** Target에만 존재함\n\n")
        elif item["status"] == "DIFF":
            f.write(f"### 🟡 {item['name']}\n- **결과:** 소스 코드 불일치\n")
            f.write("<details><summary><b>코드 차이점 보기 (Diff)</b></summary>\n\n")
            f.write("```diff\n")
            f.write(item["diff_text"])
            f.write("\n```\n</details>\n\n")

    match_items = [r for r in results if r["status"] == "MATCH"]
    if match_items:
        f.write(
            f"<details><summary><b>✅ 일치하는 객체 ({len(match_items)}건)</b></summary>\n\n"
        )
        for item in match_items:
            f.write(f"- {item['name']}\n")
        f.write("\n</details>\n\n")

    f.write("---\n\n")


def write_section_notes(f, notes: dict):
    """Write informational differences that are not counted as mismatches."""
    f.write("## 참고 (불일치로 세지 않음)\n\n")
    order = notes.get("column_order", [])
    f.write("### 컬럼 순서가 다른 테이블\n\n")
    if order:
        f.write("컬럼명을 적지 않은 `INSERT`나 `SELECT *`를 쓰면 값이 뒤바뀔 수 있습니다.\n\n")
        f.write("| 테이블 | Source 순서 | Target 순서 |\n| :--- | :--- | :--- |\n")
        for n in order:
            f.write(
                f"| {_escape_md_cell(n['name'])} | {_escape_md_cell(', '.join(n['source']))} "
                f"| {_escape_md_cell(', '.join(n['target']))} |\n"
            )
    else:
        f.write("없음\n")
    seqs = notes.get("sequence_behind", [])
    f.write("\n### Target의 현재 번호가 뒤처진 시퀀스\n\n")
    if seqs:
        f.write("데이터를 옮긴 뒤 그대로 쓰면 이미 있는 번호가 다시 나와 키가 중복될 수 있습니다.\n\n")
        f.write("| 시퀀스 | Source LAST_NUMBER | Target LAST_NUMBER |\n| :--- | ---: | ---: |\n")
        for n in seqs:
            f.write(f"| {_escape_md_cell(n['name'])} | {n['source']} | {n['target']} |\n")
    else:
        f.write("없음\n")
    f.write("\n")


def write_reports(
    report_path: str,
    llm_report_path: str,
    source_label: str,
    target_label: str,
    sections: list,
    invalid_objects=None,
    title: str = "🔍 Oracle DB 비교 리포트",
    notes=None,
    skipped=None,
):
    """Write both LLM-friendly JSON report and human-readable Markdown report.

    sections: list of dicts with keys:
      - key: JSON key (e.g. 'tables')
      - title: Markdown section title (e.g. '2. 테이블 (Table) 비교')
      - kind: 'metadata' or 'source'
      - stats: stats dict
      - results: results list
    notes: 불일치로 세지 않는 참고 정보 (column_order, sequence_behind)
    skipped: 조회 오류로 비교하지 못한 항목 [{"name", "error"}]
    """
    timestamp = datetime.now()
    summary_stats = {s["key"]: s["stats"] for s in sections}
    details = {
        s["key"]: [r for r in s["results"] if r["status"] != "MATCH"] for s in sections
    }

    llm_data = {
        "metadata": {
            "timestamp": timestamp.isoformat(),
            "source_dsn": source_label,
            "target_dsn": target_label,
        },
        "summary_stats": summary_stats,
        "details": details,
    }
    if invalid_objects is not None:
        llm_data["invalid_objects"] = invalid_objects
    if notes is not None:
        llm_data["notes"] = notes
    if skipped:
        llm_data["skipped"] = skipped

    with open(llm_report_path, "w", encoding="utf-8") as f_json:
        json.dump(llm_data, f_json, indent=2, ensure_ascii=False)

    with open(report_path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n")
        f.write(f"- **생성 일시:** {timestamp.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"- **Source:** `{source_label}`\n")
        f.write(f"- **Target:** `{target_label}`\n\n")

        f.write("## 0. 종합 요약\n\n")
        if skipped:
            f.write("> ⚠️ **조회 오류로 비교하지 못한 항목이 있습니다.** 아래 표에는 들어 있지 않습니다.\n>\n")
            for s in skipped:
                f.write(f"> - {s['name']}: {_escape_md_cell(s['error'])}\n")
            f.write("\n")
        f.write("| 구분 | 전체 | ✅ 일치 | 🔴 불일치 (누락/변경) |\n| :--- | :---: | :---: | :---: |\n")
        for s in sections:
            st = s["stats"]
            f.write(
                f"| {s['key'].upper()} | {st['total']} | {st['match']} | {st['total'] - st['match']} |\n"
            )
        f.write("\n")

        if invalid_objects is not None:
            src_invalid = invalid_objects.get("source", [])
            tgt_invalid = invalid_objects.get("target", [])
            f.write("## 1. Invalid 객체 현황\n\n")
            if src_invalid or tgt_invalid:
                f.write("| DB | Invalid 객체 목록 |\n| :--- | :--- |\n")
                f.write(f"| Source | {'<br>'.join(src_invalid) if src_invalid else '없음'} |\n")
                f.write(f"| Target | {'<br>'.join(tgt_invalid) if tgt_invalid else '없음'} |\n\n")
            else:
                f.write("✅ Source와 Target 모두 Invalid 객체가 없습니다.\n\n")
            f.write("---\n\n")

        for s in sections:
            if s["kind"] == "source":
                write_section_source(f, s["title"], s["stats"], s["results"])
            else:
                write_section_metadata(f, s["title"], s["stats"], s["results"])

        if notes is not None:
            write_section_notes(f, notes)
