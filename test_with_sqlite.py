import sqlite3
import hashlib
import difflib
import os
import sys
import json
from datetime import datetime

# 설정
OUTPUT_DIR = "."
REPORT_FILE = os.path.join(OUTPUT_DIR, "report_sqlite.md")
LLM_REPORT_FILE = os.path.join(OUTPUT_DIR, "report_sqlite_llm.json")
SOURCE_DB = "source.db"
TARGET_DB = "target.db"

def setup_databases():
    """테스트를 위한 임시 SQLite DB 생성 및 데이터 주입"""
    print("1. 테스트용 임시 DB(Source/Target) 생성 중...")

    if os.path.exists(SOURCE_DB): os.remove(SOURCE_DB)
    conn_src = sqlite3.connect(SOURCE_DB)
    cur_src = conn_src.cursor()
    cur_src.execute("CREATE TABLE USERS (id INTEGER PRIMARY KEY, name TEXT, email TEXT)")
    cur_src.execute("CREATE TABLE ORDERS (id INTEGER PRIMARY KEY, user_id INTEGER, amount REAL)")
    cur_src.execute("CREATE VIEW V_USER_SUMMARY AS SELECT id, name FROM USERS")
    cur_src.execute("CREATE INDEX IDX_USERS_NAME ON USERS(name)")
    conn_src.commit()
    conn_src.close()

    if os.path.exists(TARGET_DB): os.remove(TARGET_DB)
    conn_tgt = sqlite3.connect(TARGET_DB)
    cur_tgt = conn_tgt.cursor()
    cur_tgt.execute("CREATE TABLE USERS (id INTEGER PRIMARY KEY, name TEXT, phone TEXT)") 
    cur_tgt.execute("CREATE TABLE PRODUCTS (id INTEGER PRIMARY KEY, name TEXT)")
    cur_tgt.execute("CREATE VIEW V_USER_SUMMARY AS SELECT id, name, phone FROM USERS")
    cur_tgt.execute("CREATE INDEX IDX_USERS_PHONE ON USERS(phone)")
    conn_tgt.commit()
    conn_tgt.close()
    print("   -> 생성 완료.")

def get_connection(db_file):
    return sqlite3.connect(db_file)

def fetch_table_metadata(cursor):
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    tables = {}
    table_names = [row[0] for row in cursor.fetchall()]
    for t_name in table_names:
        cursor.execute(f"PRAGMA table_info({t_name})")
        for row in cursor.fetchall():
            if t_name not in tables: tables[t_name] = {}
            col_name = row[1]
            col_def = f"{row[2]} {'NOT NULL' if row[3] else 'NULL'}"
            tables[t_name][col_name] = col_def
    return tables

def fetch_indexes(cursor):
    cursor.execute("SELECT name, tbl_name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%' ORDER BY name")
    return {row[0]: f"Table: {row[1]}" for row in cursor.fetchall()}

def fetch_views_as_source(cursor):
    cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='view' ORDER BY name")
    return {row[0]: {'type': 'VIEW', 'source': row[1]} for row in cursor.fetchall() if row[1]}

def compare_common_metadata(src_dict, tgt_dict):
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
            item['detail'] = f"Source: {src_dict[key]} <br> Target: {tgt_dict[key]}"
            stats['diff'] += 1
        else:
            item['status'] = 'MATCH'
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
            src_code_fmt = src_code.replace(" SELECT", "\nSELECT").replace(" FROM", "\nFROM")
            tgt_code_fmt = tgt_code.replace(" SELECT", "\nSELECT").replace(" FROM", "\nFROM")
            
            if hashlib.md5(src_code.encode('utf-8')).hexdigest() != hashlib.md5(tgt_code.encode('utf-8')).hexdigest():
                item['status'] = 'DIFF'
                diff = difflib.unified_diff(src_code_fmt.splitlines(), tgt_code_fmt.splitlines(), fromfile='Source', tofile='Target', lineterm='')
                item['diff_text'] = "\n".join(diff)
                stats['diff'] += 1
            else:
                item['status'] = 'MATCH'
                stats['match'] += 1
        results.append(item)
    return stats, results

def write_section_metadata(f, title, stats, results):
    f.write(f"## {title}\n\n")
    f.write(f"> **📊 요약**: 전체 **{stats['total']}**건 | ✅ 일치 **{stats['match']}** | 🔴 불일치 **{stats['diff'] + stats['src_only'] + stats['tgt_only']}**\n\n")
    
    diff_items = [r for r in results if r['status'] != 'MATCH']
    if diff_items:
        f.write("### 🔴 불일치 항목\n")
        f.write("| 객체명 | 상태 | 상세 |\n| :--- | :--- | :--- |\n")
        for item in diff_items:
            status_icon = "Target Only" if item['status'] == 'TARGET_ONLY' else "Source Only" if item['status'] == 'SOURCE_ONLY' else "정의 불일치"
            f.write(f"| {item['name']} | {status_icon} | {item['detail']} |\n")
        f.write("\n")
    
    match_items = [r for r in results if r['status'] == 'MATCH']
    if match_items:
        f.write(f"<details><summary><b>✅ 일치하는 항목 ({len(match_items)}건) - 클릭하여 펼치기</b></summary>\n\n")
        for item in match_items:
            f.write(f"- {item['name']}\n")
        f.write("\n</details>\n\n")
    f.write("---\n\n")

def write_section_plsql(f, stats, results):
    f.write("## 3. View (PL/SQL) 비교\n\n")
    f.write(f"> **📊 요약**: 전체 **{stats['total']}**건 | ✅ 일치 **{stats['match']}** | 🔴 불일치 **{stats['diff'] + stats['src_only'] + stats['tgt_only']}**\n\n")
    
    diff_items = [r for r in results if r['status'] != 'MATCH']
    for item in diff_items:
        if item['status'] == 'SOURCE_ONLY': f.write(f"### 🔴 {item['name']}\n- **결과:** Source에만 존재\n\n")
        elif item['status'] == 'TARGET_ONLY': f.write(f"### 🔴 {item['name']}\n- **결과:** Target에만 존재\n\n")
        elif item['status'] == 'DIFF':
             f.write(f"### 🟡 {item['name']}\n- **결과:** 소스 코드 불일치\n")
             f.write(f"<details><summary><b>코드 차이점 보기 (Diff)</b></summary>\n\n```diff\n{item['diff_text']}\n```\n</details>\n\n")
             
    match_items = [r for r in results if r['status'] == 'MATCH']
    if match_items:
        f.write(f"<details><summary><b>✅ 일치하는 객체 ({len(match_items)}건)</b></summary>\n\n")
        for item in match_items: f.write(f"- {item['name']}\n")
        f.write("\n</details>\n\n")

def main():
    print("=== SQLite 테스트 모드: Oracle 비교 로직 검증 ===")
    setup_databases()
    conn_src, conn_tgt = get_connection(SOURCE_DB), get_connection(TARGET_DB)
    cur_src, cur_tgt = conn_src.cursor(), conn_tgt.cursor()
    
    print("\n2. 메타데이터 비교 수행 중...")
    src_tables, tgt_tables = fetch_table_metadata(cur_src), fetch_table_metadata(cur_tgt)
    stat_tab, res_tab = compare_common_metadata(src_tables, tgt_tables)
    
    src_indexes, tgt_indexes = fetch_indexes(cur_src), fetch_indexes(cur_tgt)
    stat_idx, res_idx = compare_common_metadata(src_indexes, tgt_indexes)
    
    src_views, tgt_views = fetch_views_as_source(cur_src), fetch_views_as_source(cur_tgt)
    stat_plsql, res_plsql = compare_plsql_objects(src_views, tgt_views)

    # --- LLM용 JSON 생성 ---
    llm_data = {
        "metadata": {
            "timestamp": datetime.now().isoformat(),
            "source": "Source DB",
            "target": "Target DB"
        },
        "summary_stats": {
            "tables": stat_tab,
            "indexes": stat_idx,
            "views": stat_plsql
        },
        "details": {
            "tables": [r for r in res_tab if r['status'] != 'MATCH'],
            "indexes": [r for r in res_idx if r['status'] != 'MATCH'],
            "views": [r for r in res_plsql if r['status'] != 'MATCH']
        }
    }
    with open(LLM_REPORT_FILE, 'w', encoding='utf-8') as f_json:
        json.dump(llm_data, f_json, indent=2, ensure_ascii=False)

    print("3. 리포트 생성 중...")
    with open(REPORT_FILE, 'w', encoding='utf-8') as f:
        f.write(f"# 🔍 SQLite 테스트 비교 리포트\n\n")
        f.write(f"- **실행 일시:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        
        f.write("## 0. 종합 요약\n\n")
        f.write("| 구분 | 전체 | ✅ 일치 | 🔴 불일치 |\n| :--- | :---: | :---: | :---: |\n")
        f.write(f"| Tables | {stat_tab['total']} | {stat_tab['match']} | {stat_tab['total'] - stat_tab['match']} |\n")
        f.write(f"| Indexes | {stat_idx['total']} | {stat_idx['match']} | {stat_idx['total'] - stat_idx['match']} |\n")
        f.write(f"| Views | {stat_plsql['total']} | {stat_plsql['match']} | {stat_plsql['total'] - stat_plsql['match']} |\n\n---\n\n")

        write_section_metadata(f, "1. 테이블 비교", stat_tab, res_tab)
        write_section_metadata(f, "2. 인덱스 비교", stat_idx, res_idx)
        write_section_plsql(f, stat_plsql, res_plsql)

    conn_src.close(); conn_tgt.close()
    print(f"\n완료되었습니다. 결과 파일: {REPORT_FILE}")

if __name__ == "__main__":
    main()
