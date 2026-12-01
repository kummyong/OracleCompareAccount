import cx_Oracle
import hashlib
import difflib
import sys
import os
import configparser
import json
from datetime import datetime

# 설정 및 경로
OUTPUT_DIR = "."
REPORT_FILE = os.path.join(OUTPUT_DIR, "report.md")
LLM_REPORT_FILE = os.path.join(OUTPUT_DIR, "report_llm.json")
CONFIG_FILE = os.path.join(OUTPUT_DIR, "config.ini")

def load_config():
    if not os.path.exists(CONFIG_FILE):
        print(f"오류: 설정 파일 '{CONFIG_FILE}'을 찾을 수 없습니다.")
        sys.exit(1)
    
    config = configparser.ConfigParser()
    config.read(CONFIG_FILE, encoding='utf-8')
    return config

def get_connection(config, section):
    try:
        user = config.get(section, 'USER')
        password = config.get(section, 'PASSWORD')
        dsn = config.get(section, 'DSN')
        
        conn = cx_Oracle.connect(user, password, dsn)
        print(f"{section} DB에 성공적으로 연결되었습니다. (DSN: {dsn})")
        return conn
    except Exception as e:
        print(f"{section} DB 연결 오류: {e}")
        sys.exit(1)

def fetch_table_metadata(cursor):
    query = """
    SELECT table_name, column_name, data_type, data_length, nullable
    FROM user_tab_columns
    ORDER BY table_name, column_id
    """
    cursor.execute(query)
    tables = {}
    for row in cursor:
        t_name, c_name, d_type, d_len, nullable = row
        if t_name not in tables:
            tables[t_name] = {}
        tables[t_name][c_name] = f"{d_type}({d_len}) {'NULL' if nullable == 'Y' else 'NOT NULL'}"
    return tables

def fetch_constraints(cursor):
    query = """
    SELECT constraint_name, table_name, constraint_type, status
    FROM user_constraints
    WHERE constraint_type IN ('P', 'R', 'U', 'C')
    ORDER BY constraint_name
    """
    cursor.execute(query)
    return {row[0]: f"{row[1]} [{row[2]}] - {row[3]}" for row in cursor}

def fetch_indexes(cursor):
    query = """
    SELECT index_name, table_name, uniqueness, status
    FROM user_indexes
    ORDER BY index_name
    """
    cursor.execute(query)
    return {row[0]: f"{row[1]} [{row[2]}] - {row[3]}" for row in cursor}

def fetch_plsql_source(cursor):
    query = """
    SELECT name, type, text
    FROM user_source
    WHERE type IN ('PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY', 'TRIGGER')
    ORDER BY name, type, line
    """
    cursor.execute(query)
    plsql_objects = {}
    for name, obj_type, text in cursor:
        key = f"{name} ({obj_type})"
        if key not in plsql_objects:
            plsql_objects[key] = {'type': obj_type, 'source': ''}
        plsql_objects[key]['source'] += text
    return plsql_objects

def fetch_invalid_objects(cursor):
    query = """
    SELECT object_type, object_name
    FROM user_objects
    WHERE status = 'INVALID'
    ORDER BY object_type, object_name
    """
    cursor.execute(query)
    return [f"{row[0]}: {row[1]}" for row in cursor]

def compare_common_metadata(src_dict, tgt_dict):
    """
    공통 메타데이터 비교 로직 (테이블, 인덱스, 제약조건)
    반환: 통계(dict), 결과 리스트(list of dict)
    """
    results = []
    stats = {'total': 0, 'match': 0, 'diff': 0, 'src_only': 0, 'tgt_only': 0}
    all_keys = sorted(set(src_dict.keys()) | set(tgt_dict.keys()))
    
    stats['total'] = len(all_keys)
    
    for key in all_keys:
        item = {'name': key, 'status': '', 'detail': ''}
        
        if key not in src_dict:
            item['status'] = 'TARGET_ONLY'
            item['detail'] = 'Target에만 존재'
            stats['tgt_only'] += 1
        elif key not in tgt_dict:
            item['status'] = 'SOURCE_ONLY'
            item['detail'] = 'Source에만 존재'
            stats['src_only'] += 1
        elif src_dict[key] != tgt_dict[key]:
            item['status'] = 'DIFF'
            # 간단한 차이점 포맷팅 (테이블의 경우 컬럼 비교 결과 등을 여기에 넣을 수 있음)
            item['detail'] = f"Source: {src_dict[key]} <br> Target: {tgt_dict[key]}"
            stats['diff'] += 1
        else:
            item['status'] = 'MATCH'
            item['detail'] = '일치'
            stats['match'] += 1
            
        results.append(item)
        
    return stats, results

def compare_plsql_objects(src_plsql, tgt_plsql):
    results = []
    stats = {'total': 0, 'match': 0, 'diff': 0, 'src_only': 0, 'tgt_only': 0}
    all_keys = sorted(set(src_plsql.keys()) | set(tgt_plsql.keys()))
    
    stats['total'] = len(all_keys)
    
    for key in all_keys:
        item = {'name': key, 'status': '', 'diff_text': ''}
        
        if key not in src_plsql:
            item['status'] = 'TARGET_ONLY'
            stats['tgt_only'] += 1
        elif key not in tgt_plsql:
            item['status'] = 'SOURCE_ONLY'
            stats['src_only'] += 1
        else:
            src_code = src_plsql[key]['source']
            tgt_code = tgt_plsql[key]['source']
            
            if hashlib.md5(src_code.encode('utf-8')).hexdigest() != hashlib.md5(tgt_code.encode('utf-8')).hexdigest():
                item['status'] = 'DIFF'
                diff = difflib.unified_diff(
                    src_code.splitlines(),
                    tgt_code.splitlines(),
                    fromfile='Source',
                    tofile='Target',
                    lineterm=''
                )
                item['diff_text'] = "\n".join(diff)
                stats['diff'] += 1
            else:
                item['status'] = 'MATCH'
                stats['match'] += 1
        
        results.append(item)
        
    return stats, results

def write_section_metadata(f, title, stats, results):
    """메타데이터 섹션 출력 (접기/펼치기 적용)"""
    f.write(f"## {title}\n\n")
    
    # 요약 통계
    f.write(f"> **📊 요약**: 전체 **{stats['total']}**건 | ✅ 일치 **{stats['match']}** | 🔴 불일치 **{stats['diff'] + stats['src_only'] + stats['tgt_only']}** "
            f"(Source Only: {stats['src_only']}, Target Only: {stats['tgt_only']}, Diff: {stats['diff']})\n\n")

    # 불일치 항목 (항상 표시)
    diff_items = [r for r in results if r['status'] != 'MATCH']
    if diff_items:
        f.write("### 🔴 불일치 항목\n")
        f.write("| 객체명 | 상태 | 상세 |\n| :--- | :--- | :--- |\n")
        for item in diff_items:
            status_icon = "Target Only" if item['status'] == 'TARGET_ONLY' else "Source Only" if item['status'] == 'SOURCE_ONLY' else "정의 불일치"
            f.write(f"| {item['name']} | {status_icon} | {item['detail']} |\n")
        f.write("\n")
    else:
        f.write("모든 항목이 일치하거나 불일치 항목이 없습니다.\n\n")

    # 일치 항목 (접기)
    match_items = [r for r in results if r['status'] == 'MATCH']
    if match_items:
        f.write(f"<details><summary><b>✅ 일치하는 항목 ({len(match_items)}건) - 클릭하여 펼치기</b></summary>\n\n")
        f.write("| 객체명 | 상태 |\n| :--- | :--- |\n")
        for item in match_items:
            f.write(f"| {item['name']} | 일치 |\n")
        f.write("\n</details>\n\n")
    
    f.write("---\n\n")

def write_section_plsql(f, stats, results):
    """PL/SQL 섹션 출력"""
    f.write("## 5. PL/SQL 소스 코드 비교\n\n")
    f.write(f"> **📊 요약**: 전체 **{stats['total']}**건 | ✅ 일치 **{stats['match']}** | 🔴 불일치 **{stats['diff'] + stats['src_only'] + stats['tgt_only']}**\n\n")

    # 불일치 항목 상세
    diff_items = [r for r in results if r['status'] != 'MATCH']
    for item in diff_items:
        if item['status'] == 'SOURCE_ONLY':
             f.write(f"### 🔴 {item['name']}\n- **결과:** Source에만 존재함\n\n")
        elif item['status'] == 'TARGET_ONLY':
             f.write(f"### 🔴 {item['name']}\n- **결과:** Target에만 존재함\n\n")
        elif item['status'] == 'DIFF':
             f.write(f"### 🟡 {item['name']}\n- **결과:** 소스 코드 불일치\n")
             f.write("<details><summary><b>코드 차이점 보기 (Diff)</b></summary>\n\n")
             f.write("```diff\n")
             f.write(item['diff_text'])
             f.write("\n```\n</details>\n\n")

    # 일치 항목
    match_items = [r for r in results if r['status'] == 'MATCH']
    if match_items:
        f.write(f"<details><summary><b>✅ 일치하는 PL/SQL 객체 ({len(match_items)}건)</b></summary>\n\n")
        for item in match_items:
            f.write(f"- {item['name']}\n")
        f.write("\n</details>\n\n")

def main():
    print("=== Oracle 스키마 및 PL/SQL 비교 도구 ===")

    config = load_config()

    conn_src = get_connection(config, "SOURCE")
    conn_tgt = None
    try:
        conn_tgt = get_connection(config, "TARGET")
        run_compare(conn_src, conn_tgt)
    finally:
        # 예외 발생 시에도 커넥션 정리 (커넥션 종료 시 하위 커서도 함께 정리됨)
        for conn in (conn_tgt, conn_src):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    print(f"\n✅ 비교 완료! 리포트가 생성되었습니다: {REPORT_FILE}")

def run_compare(conn_src, conn_tgt):
    cur_src = conn_src.cursor()
    cur_tgt = conn_tgt.cursor()

    print("\n메타데이터를 추출 및 비교 중...")
    src_tables = fetch_table_metadata(cur_src)
    tgt_tables = fetch_table_metadata(cur_tgt)
    stat_tab, res_tab = compare_common_metadata(src_tables, tgt_tables)
    
    src_constraints = fetch_constraints(cur_src)
    tgt_constraints = fetch_constraints(cur_tgt)
    stat_cons, res_cons = compare_common_metadata(src_constraints, tgt_constraints)

    src_indexes = fetch_indexes(cur_src)
    tgt_indexes = fetch_indexes(cur_tgt)
    stat_idx, res_idx = compare_common_metadata(src_indexes, tgt_indexes)

    src_plsql = fetch_plsql_source(cur_src)
    tgt_plsql = fetch_plsql_source(cur_tgt)
    stat_plsql, res_plsql = compare_plsql_objects(src_plsql, tgt_plsql)

    src_invalid = fetch_invalid_objects(cur_src)
    tgt_invalid = fetch_invalid_objects(cur_tgt)

    # --- LLM용 JSON 데이터 구성 ---
    llm_data = {
        "metadata": {
            "timestamp": datetime.now().isoformat(),
            "source_dsn": conn_src.dsn,
            "target_dsn": conn_tgt.dsn
        },
        "summary_stats": {
            "tables": stat_tab,
            "constraints": stat_cons,
            "indexes": stat_idx,
            "plsql": stat_plsql
        },
        "invalid_objects": {
            "source": src_invalid,
            "target": tgt_invalid
        },
        "details": {
            "tables": [r for r in res_tab if r['status'] != 'MATCH'],  # 차이점만 저장 (토큰 절약)
            "constraints": [r for r in res_cons if r['status'] != 'MATCH'],
            "indexes": [r for r in res_idx if r['status'] != 'MATCH'],
            "plsql": [r for r in res_plsql if r['status'] != 'MATCH']
        }
    }
    
    with open(LLM_REPORT_FILE, 'w', encoding='utf-8') as f_json:
        json.dump(llm_data, f_json, indent=2, ensure_ascii=False)

    print("Markdown 레포트 생성 중...")
    
    with open(REPORT_FILE, 'w', encoding='utf-8') as f:
        f.write(f"# 🔍 Oracle DB 비교 리포트\n\n")
        f.write(f"- **생성 일시:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"- **Source:** `{conn_src.dsn}`\n")
        f.write(f"- **Target:** `{conn_tgt.dsn}`\n\n")

        # 종합 요약 (대시보드)
        f.write("## 0. 종합 요약\n\n")
        f.write("| 구분 | 전체 | ✅ 일치 | 🔴 불일치 (누락/변경) |\n| :--- | :---: | :---: | :---: |\n")
        f.write(f"| Tables | {stat_tab['total']} | {stat_tab['match']} | {stat_tab['total'] - stat_tab['match']} |\n")
        f.write(f"| Constraints | {stat_cons['total']} | {stat_cons['match']} | {stat_cons['total'] - stat_cons['match']} |\n")
        f.write(f"| Indexes | {stat_idx['total']} | {stat_idx['match']} | {stat_idx['total'] - stat_idx['match']} |\n")
        f.write(f"| PL/SQL | {stat_plsql['total']} | {stat_plsql['match']} | {stat_plsql['total'] - stat_plsql['match']} |\n\n")
        
        # 1. Invalid 객체
        f.write("## 1. Invalid 객체 현황\n\n")
        if src_invalid or tgt_invalid:
            f.write("| DB | Invalid 객체 목록 |\n| :--- | :--- |\n")
            f.write(f"| Source | {'<br>'.join(src_invalid) if src_invalid else '없음'} |\n")
            f.write(f"| Target | {'<br>'.join(tgt_invalid) if tgt_invalid else '없음'} |\n\n")
        else:
            f.write("✅ Source와 Target 모두 Invalid 객체가 없습니다.\n\n")
        
        f.write("---\n\n")

        # 2. 상세 섹션들
        write_section_metadata(f, "2. 테이블 (Table) 비교", stat_tab, res_tab)
        write_section_metadata(f, "3. 제약조건 (Constraint) 비교", stat_cons, res_cons)
        write_section_metadata(f, "4. 인덱스 (Index) 비교", stat_idx, res_idx)
        
        # 5. PL/SQL
        write_section_plsql(f, stat_plsql, res_plsql)

    cur_src.close()
    cur_tgt.close()

if __name__ == "__main__":
    main()
