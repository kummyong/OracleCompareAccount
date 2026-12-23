# Oracle Schema & PL/SQL Comparison Tool

Oracle DB의 두 스키마(Source vs Target)를 비교하여 차이점(Diff) 리포트를 생성하는 파이썬 도구입니다.
테이블, 제약조건, 인덱스, 뷰, 시퀀스, PL/SQL, Materialized View, 시노님, 파티션, 주석, 권한을 비교하고, 결과를 **Markdown 보고서**와 **LLM 분석용 JSON**으로 출력합니다.

## 🚀 주요 기능
*   **테이블 컬럼 단위 Diff:** `NUMBER(p,s)`, `VARCHAR2(n CHAR/BYTE)`, `DATE`, `CLOB`, `DEFAULT` 값을 정확히 포맷하고 `BIN$` 휴지통 테이블을 제외한 뒤 추가/삭제/변경 컬럼만 추출
*   **제약조건 & 인덱스 정밀 비교:** 컬럼 구성(`USER_CONS_COLUMNS`, `USER_IND_COLUMNS`), FK 참조 대상/DELETE_RULE, CHECK 조건식, 함수 기반 인덱스 표현식 포함 및 `SYS_C00...` 자동 생성 이름 정규화
*   **뷰 & 시퀀스 비교:** `USER_VIEWS` 소스 Diff 및 `USER_SEQUENCES` 속성 비교
*   **스키마명이 달라도 정확한 비교:** 기본값·CHECK 조건·인덱스 표현식·뷰·PL/SQL·FK 대상에서 접속 스키마 접두어(`"SCOTT".`)를 제거하고, IDENTITY 컬럼의 내부 시퀀스(`ISEQ$$_nnn`)는 `DEFAULT IDENTITY`로 정규화하여 비교 (시퀀스 비교에서는 제외). 문자열 값(`'SCOTT.A'`)은 바꾸지 않고 그대로 비교
*   **PL/SQL 비교:** Procedure, Function, Package, Type, Trigger(활성 상태 포함) 소스 코드를 공백/개행 정규화 후 SHA-256 해시 및 Unified Diff로 비교
*   **참고 정보:** 컬럼 순서가 다른 테이블과 Target의 현재 번호가 뒤처진 시퀀스를 불일치로 세지 않고 따로 표시
*   **가독성 높은 리포트:**
    *   `report.md`: 요약 대시보드, 접기/펼치기 기능이 적용된 상세 리포트
    *   `report_llm.json`: LLM 분석에 최적화된 차이점 전용 JSON 데이터. Source에만 있는 테이블의 컬럼과, 없거나 다른 뷰·PL/SQL의 Source 정의 포함
*   **SQLite 테스트 모드 & 단위 테스트:** Oracle 없이 로컬에서 즉시 핵심 로직(`compare_core.py`) 검증 가능

## 📁 파일 구성
*   `compare_core.py`: DB 드라이버에 독립적인 공통 비교/리포트 생성 모듈
*   `oracle_compare.py`: `python-oracledb` 기반 Oracle 스키마 비교 실행 파일
*   `test_with_sqlite.py`: `compare_core.py`를 재사용하는 SQLite 로컬 테스트 스크립트
*   `tests/test_compare.py`: `pytest` 단위/통합 테스트 스위트

## 📦 설치 방법

### 1. 필수 요구 사항
*   Python 3.10+
*   기본은 Oracle Client가 필요 없는 Thin 모드 (접속할 수 없는 DB라면 [Thick 모드](#thin-모드로-접속할-수-없을-때-thick-모드) 사용)

### 2. 라이브러리 설치
```bash
pip install -r requirements.txt
```

## ⚙️ 설정 방법

1. `config_sample.ini` 파일을 복사하여 `config.ini` 파일을 생성합니다.
2. 접속 정보를 입력합니다. (`%` 등 특수문자 포함 비밀번호 안전 처리 지원)

```ini
[SOURCE]
USER = my_user
PASSWORD = my_password
DSN = localhost:1521/orcl

[TARGET]
USER = target_user
PASSWORD = target_password
DSN = 192.168.0.2:1521/dev
```

### Thin 모드로 접속할 수 없을 때 (Thick 모드)
`DPY-3010`(12.1보다 오래된 DB), `DPY-3015`(오래된 비밀번호 방식), `DPY-3001`·`ORA-12660`(네트워크 암호화) 오류가 나면 Oracle Client를 쓰는 Thick 모드로 바꿔야 합니다. `config.ini`에 `oci.dll`이 들어 있는 폴더를 적습니다. 환경 변수 `ORACLE_CLIENT_LIB_DIR`로 지정해도 됩니다.

```ini
[ORACLE]
CLIENT_LIB_DIR = C:\oracle\instantclient_19_28
```

*   설치형 Oracle Client는 보통 설치 폴더 아래의 `bin`입니다. Windows에서는 `where.exe oci.dll`로 찾을 수 있습니다.
*   `PATH`에 등록된 Oracle Client를 그대로 쓰려면 `auto`로 지정합니다.
*   파이썬과 Oracle Client가 모두 64비트여야 합니다. 11.2 DB에는 19 버전 Client를 쓰세요. (21은 12.1 이상, 23은 19 이상만 접속)

## ▶️ 실행 방법

### Oracle 비교 실행
```bash
python oracle_compare.py
```
실행 위치와 무관하게 스크립트 디렉토리의 `config.ini`를 읽고 같은 위치에 다음 파일을 생성합니다:
*   `report.md`: 사람이 보기 편한 상세 보고서
*   `report_llm.json`: LLM 분석용 데이터

두 파일에는 PL/SQL 소스가 그대로 들어갑니다. 외부에 공유하거나 LLM에 붙여 넣기 전에 비밀번호 같은 값이 없는지 확인하세요.

자동화에서 결과를 구분하려면 `--exit-code`를 붙입니다. 붙이지 않으면 차이가 있어도 0으로 끝납니다.

| 종료 코드 | 의미 (`--exit-code` 사용 시) |
|---|---|
| 0 | 모두 일치 |
| 1 | 접속 오류, 또는 비교하지 못한 항목이 있음 |
| 2 | 잘못된 옵션 |
| 3 | 불일치가 있음 |

### 비교 범위와 한계
*   Materialized View는 테이블 비교에서 빼고 따로 비교합니다. INTERVAL 파티션이 자동으로 만든 파티션은 비교하지 않습니다.
*   권한은 이 스키마가 다른 계정에 준 객체 권한만 비교합니다. 시스템 권한, 롤, public 시노님, DB 링크, 작업(Job), 서브파티션 목록은 비교하지 않습니다.
*   쿼리의 테이블 별칭이 스키마명과 같으면 접두어로 보고 지우므로 불일치로 나올 수 있습니다.

### 테스트 모드 (SQLite) & 단위 테스트
```bash
python test_with_sqlite.py
pytest -v
```

## 🤖 LLM 활용 팁
생성된 `report_llm.json` 파일의 내용을 복사하여 LLM에게 다음과 같이 질문해보세요:

> "이 JSON 파일은 Source DB와 Target DB의 비교 결과야. Target DB를 Source DB와 똑같이 맞추기 위한 마이그레이션 DDL 스크립트를 작성해줘."
