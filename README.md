# Oracle Schema & PL/SQL Comparison Tool

Oracle DB의 두 스키마(Source vs Target)를 비교하여 차이점(Diff) 리포트를 생성하는 파이썬 도구입니다.
수백 개의 테이블과 PL/SQL 코드를 빠르게 비교하고, 결과를 **Markdown 보고서**와 **LLM 분석용 JSON**으로 출력합니다.

## 🚀 주요 기능
*   **스키마 비교:** 테이블 컬럼, 데이터 타입, Nullable 여부 비교
*   **객체 비교:** 제약조건(PK/FK), 인덱스 상태 및 구성 비교
*   **PL/SQL 비교:** Procedure, Function, Package, Trigger 소스 코드의 Hash 비교 및 Line-by-Line Diff 추출
*   **가독성 높은 리포트:**
    *   `report.md`: 요약 대시보드, 접기/펼치기 기능이 적용된 상세 리포트
    *   `report_llm.json`: ChatGPT, Gemini 등 LLM이 분석하기 좋은 구조화된 데이터
*   **SQLite 테스트 모드:** Oracle 없이 로컬에서 즉시 동작 확인 가능

## 📦 설치 방법

### 1. 필수 요구 사항
*   Python 3.x
*   Oracle Instant Client (cx_Oracle 사용 시 필수)

### 2. 라이브러리 설치
```bash
pip install cx_Oracle
```

## ⚙️ 설정 방법

1. `config_sample.ini` 파일을 복사하여 `config.ini` 파일을 생성합니다.
2. 접속 정보를 입력합니다. (TNS Alias 사용 가능)

```ini
[SOURCE]
USER = my_user
PASSWORD = my_password
DSN = localhost:1521/orcl  ; 또는 TNS_ALIAS

[TARGET]
USER = target_user
PASSWORD = target_password
DSN = 192.168.0.2:1521/dev
```

## ▶️ 실행 방법

### Oracle 비교 실행
```bash
python oracle_compare.py
```
실행이 완료되면 다음 파일이 생성됩니다:
*   `report.md`: 사람이 보기 편한 상세 보고서
*   `report_llm.json`: LLM 분석용 데이터

### 테스트 모드 (SQLite)
Oracle DB 접속 없이 도구의 기능을 체험해볼 수 있습니다.
```bash
python test_with_sqlite.py
```

## 🤖 LLM 활용 팁
생성된 `report_llm.json` 파일의 내용을 복사하여 LLM에게 다음과 같이 질문해보세요:

> "이 JSON 파일은 Source DB와 Target DB의 비교 결과야. Target DB를 Source DB와 똑같이 맞추기 위한 마이그레이션 DDL 스크립트를 작성해줘."
