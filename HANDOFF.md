# market-intel-agent Runbook

시스템 구조, 배포/운영 절차, 트러블슈팅 기록. 발행 규칙 및 가드레일 상세는 `RULES.md` 참고.

- 상태판: https://programmerson717.github.io/market-intel-agent/
- 텔레그램: `@CryptoNewsKing_bot` / CryptoNews 슈퍼그룹 (토픽 16개)
- 영문판 리포: `programmerSon717/crypto-news-bot-en`
- 로컬 시크릿: `HANDOFF.local.md` (`.gitignore` 제외)

## 0. 운영 원칙

- 푸시 묶음 처리: 푸시마다 Actions가 새로 뜨면서 기존 실행을 취소시켜 폴링이 밀림 (30분 내 7회 푸시 시 지연 사례). 변경사항은 모아서 푸시.
- 문서 커밋: 로직 변경 없는 문서 수정은 메시지에 `[skip ci]` 포함.
- 코드 즉시 반영: 실행 중인 Actions 잡은 시작 시점 코드로 5시간 30분 동안 동작. 즉시 반영 시 실행 중 잡 수동 취소 (배포 / 백업 / 롤백 참고).

### 영문판(`crypto-news-bot-en`) 동기화
한국어판 안정성 확보를 위해 2026-08-30 리포 분리. 아래 4개를 제외한 핵심 코드(`main.py`, `country.py`, `summarizer.py`, `store.py`, `collectors/`)는 동일하므로 로직 수정 시 양쪽 동기화.

- 차이점: 프롬프트(`prompts_ko.py` <-> `prompts.py`), `i18n`/`topics`, 카테고리 키(`이슈`/`거래소이슈` <-> `Main Issue`/`Exchange Issue`), 시각 표기(KST <-> ET 12시간제).
- 참고: `summarizer.MODEL_RPM`(계열별 분당 한도: Flash Lite 15 / Flash 5)은 영문판에만 적용. 한국어판은 전 모델 12 RPM 공통, 429 시 폴백 모델로 전환.

### 커밋 작성자 분리
일 70여 건의 폴링 DB 커밋이 작업 이력을 덮지 않도록 작성자 분리.

- 총괄 브리핑 회차 (일 6건 내외): `programmerSon717 <73008892+programmerSon717@users.noreply.github.com>` (`digest: MM-DD HH시 브리핑 [skip ci]`)
- 일반 폴링: `github-actions[bot]` (`chore: 발행 이력 갱신 [skip ci]`)
- 판별 방식: 로그 grep 대신 `digest_log` 테이블의 overview 행 수 전후 비교(`tools/overview_count.py`).

## 1. 구조 및 주요 모듈

RSS 42곳 + 거래소 공지(바이낸스/빗썸) + 국가별 규제 17쿼리 + 리서치 수집 -> 종합지 사전 필터(`prefilter.py`) -> 해시/URL 중복 제거 -> Gemini 요약 및 의미 중복 판정 -> 중요도 필터 -> 코드 중복 검사(`eventdup.py`) -> 텔레그램 토픽 라우팅 발행.

- `main.py`: 진입점, 실행 모드 분기, 수집/요약/발행 메인 루프
- `config.py`: `.env` 로드, RSS/규제/긴급 소스 목록
- `store.py`: SQLite 상태 관리 (`seen`, `published`, `seen_urls`, `digest_log`)
- `prompts_ko.py`: 채널 스타일, 분류 기준, 중복 판정 프롬프트
- `summarizer.py`: Gemini 클라이언트, 모델별 스로틀/쿨다운/폴백, 심층 요약
- `publisher.py`: 메시지 렌더링, 토픽 라우팅, 해시태그, 출처 포맷팅
- `urgent.py`: 거시지표/FOMC/잭슨홀 5분 주기 긴급 레인
- `prefilter.py` / `country.py` / `lang.py`: 사전 필터, 국가 오분류 보정, 한자/가나 잔존 차단
- `admin/snapshot.py`, `admin/build_docs.py`: 상태판 JSON 및 운영 문서 데이터 빌드

### 데이터 파이프라인
```text
[수집]      RSS 42곳 + 거래소(바이낸스, 업비트, 빗썸) + 국가별 규제 17쿼리
            + 블록미디어 리서치 + 텔레그램 채널(로컬 전용)
[사전 필터] 종합지 비크립토 기사 제거 (prefilter.py)
[1차 중복]  소스+고유값 해시 및 URL 정규화 (seen_urls)
[우선순위]  규제/정책 -> 일반 -> 리서치 (동일 순위 내 최신순)
[요약/분류] Gemini JSON (최근 12시간 발행 목록 주입으로 의미 중복 동시 판정)
[필터링]    relevant=false / importance < 3 / duplicate=true 스킵
            (거래소이슈 탭, force_category 항목은 중요도 문턱 면제)
[2차 중복]  eventdup: 동일 회차 배치 내 같은 사건 중복 차단
[발행]      Telegram sendMessage (category -> message_thread_id 라우팅)
            미국 거시/FOMC/잭슨홀은 이슈 탭에 미러링
```

### 메시지 포맷
```text
📕 헤드라인

☑️ 한두 문장 상황 요약

📁 주요내용
┃ • 핵심 bullet
┃ • 핵심 bullet

🐧 펭귄 캐릭터의 코멘트 2~4문장

🔁 업데이트          <- 기존 발행분과 겹치지만 새 정보가 있을 때만 출력
무엇이 겹치고 무엇이 새로운지 한 문장

🕒 2026-08-29 12:06 KST 게시

기사 원문 - 매체명

#탭이름 #주제 #주제
```

### 토픽(카테고리) 매핑
내부 라우팅은 키 기준. 표시 이름은 변경 가능하나 키 변경 시 `prompts_ko.py`, `country.py`, `main.normalize_category` 동시 수정 필요.

| 키 | 표시 이름 | thread_id |
| :--- | :--- | :--- |
| 국내정책 | 🇰🇷한국정책 | 3 |
| 해외정책 | 🌎해외정책 | 4 |
| 이슈 | 🚨주요이슈 | 5 |
| US Policy | 🇺🇸미국정책 | 59 |
| Japan Policy | 🇯🇵일본정책 | 60 |
| Hong Kong Policy | 🇭🇰홍콩정책 | 61 |
| Singapore Policy | 🇸🇬싱가폴정책 | 62 |
| UAE Policy | 🇦🇪UAE정책 | 63 |
| Vietnam Policy | 🇻🇳베트남정책 | 64 |
| Korea Rates | 🇰🇷한국매크로 | 188 |
| US Rates | 🇺🇸미국매크로 | 189 |
| Korea Equities | 🇰🇷한국증시 | 190 |
| US Equities | 🇺🇸미국증시 | 191 |
| Global Macro | 🌐글로벌매크로 | 614 |
| China | 🇨🇳중국정책 | 615 |
| 거래소이슈 | 🏦거래소이슈 | 1282 |

- 토픽명 변경: `topics.py` 수정만으로 미반영. 텔레그램 `editForumTopic` 별도 호출 필요 (`setup_topics.py`는 없는 키만 신규 생성).
- 거래소이슈 면제: 입출금 중단/상장/장애 공지가 중요도 2~3점대라 문턱 면제. 단, 규제당국 발표는 해당 국가 정책 탭으로 라우팅.
- Global Macro 제외: 미국/한국 거시 혼입 금지 (다이제스트가 탭 단위로 요약하므로 라우팅 오류 시 요약 품질 저하).

### 필터 / 중복 / 보정 메모
세부 기준과 실측치는 `RULES.md` 참고.
- 종합지 사전 필터 (`prefilter.py`): `GENERAL_SOURCES`(Gulf News, ZDNet Korea, Vietnam News 등)는 모델 호출 전 제목+본문 600자 크립토 키워드 없으면 스킵. 대기 146건 중 40건(27%) 비용 0으로 제거, 동일 18건 요약 기준 발행 0건 -> 4건 개선.
- 3단계 중복 제거: URL 정규화(`store.normalize_url`) -> LLM 컨텍스트(`DEDUP_RECENT=120`) -> 코드 유사도(`eventdup.py`). 새 정보 있으면 발행 후 `🔁 업데이트` 표시.
- 언어/인명 가드: 한자 잔존(鹰派, 美联储 등) 및 인명 임의 치환(케빈 워시 -> 파월) 방지 지시 유지.
- 트위터 캡처 인사이트: `@enjoymyhobby` 비전 파싱 코드 완성. Telethon 세션이 개인 계정 권한이라 클라우드 불가, 로컬 미인증 대기.

## 2. 현재 상태

GitHub Actions 러너 무인 실행. 5시간 30분 루프 자체 체인, 전체 스윕 20분 / 긴급 레인 5분 주기.

| 구성 요소 | 상태 | 비고 |
| :--- | :--- | :--- |
| 텔레그램 봇 + 그룹 | 가동 | `@CryptoNewsKing_bot`, CryptoNews 그룹 (토픽 16개) |
| 요약 엔진 | 가동 | Gemini 무료 티어, 모델 7개 폴백 |
| 수집 소스 | 가동 | RSS 42 + 거래소 3 + 규제 17쿼리 + 리서치 |
| 국가별 규제 수집 | 부분 | 수집되나 12시간 창에서 대부분 탈락 |
| 나라 오분류 차단 | 가동 | `country.enforce()` |
| 긴급 레인 | 가동 | 지표/FOMC/잭슨홀, 5분 주기 |
| 거래소이슈 탭 | 가동 | 2026-08-29 신설 |
| 공개 상태판 | 가동 | GitHub Pages, 폴링마다 자동 갱신 |
| 원클릭 롤백 | 가동 | 2026-08-30 신설 |
| 자체 체인 | 가동 | `WORKFLOW_PAT` |
| 트위터 캡처 인사이트 | 대기 | 코드 완성, Telethon 로컬 로그인 필요 |
| 업비트 공지 | 불가 | 클라우드 403, 빗썸 대체 |

- 상태판 기여 그래프: 브라우저가 외부 API에서 직접 수신하므로 봇 동작과 무관.

## 3. 디렉터리 구조

```text
market-intel-agent/
├── main.py                     # 진입점 (모드 분기, 우선순위, 발행 루프)
├── config.py                   # 환경변수 및 소스 목록
├── models.py                   # NewsItem 데이터 모델
├── store.py                    # SQLite (seen / published / seen_urls / digest_log)
├── prompts.py                  # re-export 진입점
├── prompts_ko.py               # 채널 스타일, 분류, 중복 판정 프롬프트
├── summarizer.py               # Gemini 호출, 스로틀/쿨다운/폴백, 심층 요약
├── publisher.py                # 렌더링, 토픽 라우팅, 해시태그, 발행
├── prefilter.py                # 종합지 사전 필터
├── eventdup.py                 # 사건 단위 코드 중복 제거
├── urgent.py                   # 긴급 레인 (5분 주기)
├── topics.py                   # 토픽 생성/캐시
├── country.py                  # 국가 오분류 보정
├── lang.py                     # 한자/가나 잔존 제거
├── glossary.py                 # 고유명사 표기 통일
├── digest.py                   # 시간별 다이제스트 및 총괄 브리핑
├── purge.py / resort.py / reroute.py   # 운영 유틸리티
├── collectors/                 # RSS, 거래소, 규제, 지표, 연준 연설 수집기
├── admin/                      # 상태판 스냅샷(snapshot.py) 및 문서 빌드(build_docs.py)
├── docs/                       # GitHub Pages 공개 상태판
├── .github/workflows/          # bot.yml (24시간 루프), rollback.yml (롤백)
├── .env / HANDOFF.local.md     # 로컬 전용 시크릿 (gitignore)
├── RULES.md                    # 발행 규칙 및 에이전트 설계 노트
├── topics.json                 # 토픽 thread_id 캐시
└── botstate.sqlite3            # 발행 이력 DB
```

## 4. 로컬 실행 및 진단

```bash
cd <repo-root>

venv/bin/python main.py --once                 # 전체 스윕 1회
venv/bin/python main.py --once --dry-run       # 발행 없이 진단 (로컬 기본)
venv/bin/python main.py --urgent               # 긴급 레인 1회
venv/bin/python main.py --digest               # 시간별 다이제스트
venv/bin/python main.py --purge --dry-run      # 비크립토 정리 테스트
venv/bin/python main.py --reroute --dry-run    # 재분류 테스트
venv/bin/python admin/snapshot.py --write      # 상태판 갱신
venv/bin/python admin/build_docs.py            # 운영 문서 JSON 재생성
```
- 가상환경 필수: `venv/bin/python` 사용.
- 동시 실행 주의: 클라우드 가동 중 로컬 발행 모드 실행 시 DB 분기로 중복 발행.
- 물량 차이: 로컬 드라이런은 업비트(클라우드 403) 포함이라 클라우드보다 대기 물량이 많게 나옴.

### 발행 중단 의심 시 진단 순서
```bash
# 1) 폴링 주기 확인 (20분 간격이면 정상)
git fetch -q origin && git log origin/main --format='%ci|%s' -10 | grep '발행 이력'

# 2) 클라우드 DB 기준 마지막 발행 시각 확인
git show origin/main:botstate.sqlite3 > /tmp/s.db

# 3) 모델 한도 잔여 여부 확인 (7개 모델 직접 호출)

# 4) 실제 처리 대상 기사 확인
venv/bin/python main.py --once --dry-run
```
- 발행 0건 정상 케이스: 상태판(`docs/`) 갱신으로 커밋은 계속 올라옴. 새벽(KST 02~08시) 발행 0건 정상. 폴링 20분 기준 40분 미만 공백은 정상, 초과 시 한도 소진 의심.
- Actions `cancelled`: 루프 중 예약이 concurrency로 정리된 정상 상태. 진행 중 잡 로그는 종료 후 조회 가능(`BlobNotFound`).

## 5. 클라우드 운영 (GitHub Actions)

```text
job 시작 -> [전체 스윕 -> 이력 커밋 -> (긴급 레인 5분마다 x4)] x 14회 -> 5시간 30분 뒤 종료
                                                                  |
                                            자체 다음 실행 예약 (workflow_dispatch)
```
GitHub 무료 티어 cron 편차(일 1~32회, 최대 10시간 누락) 때문에 자체 `workflow_dispatch` 체인 구성.
- 자체 체인: 루프 종료 시 `WORKFLOW_PAT`(fine-grained PAT, Actions Read/Write, 만료 없음)으로 자기 워크플로 호출 (기본 `GITHUB_TOKEN`은 재귀 차단). cron(30분)과 push는 복구용 보조 트리거.
- DB 용량 관리: 루프 시작 전 60일 초과 `seen`/`seen_urls`(거래소 공지 제외) 삭제 후 `VACUUM` (`botstate.sqlite3` 100MB 초과 푸시 거부 대응, 정리 후 약 70MB).

주요 환경변수 (Repository Variables 오버라이드 가능):

| 변수 | 기본값 | 설명 |
| :--- | :--- | :--- |
| `POLL_INTERVAL_SEC` | 1200 (20분) | 전체 스윕 간격 |
| `URGENT_INTERVAL_SEC` | 300 (5분) | 긴급 레인 간격 |
| `LOOP_SECONDS` | 19800 (5시간 30분) | 루프 가동 시간 (job 상한 6시간) |
| `RUN_BUDGET_SEC` | 150 | 폴링 1회 시간 상한 |
| `SUMMARY_CONCURRENCY` | 6 | 동시 요약 수 |
| `MIN_IMPORTANCE` | 3 | 발행 중요도 문턱 (거래소이슈/지표 면제) |
| `MAX_AGE_HOURS` | 12 | 초과 기사 스킵 |
| `TE_MIN_IMPORTANCE` | 1 | Trading Economics 지표 기사 하한 |
| `TE_CAL_MIN_IMPORTANCE` | 2 | 경제 캘린더 하한 (평일 약 10건/일) |
| `MODEL_COOLDOWN_SEC` | 900 | 일시 429 휴식 시간 |
| `MODEL_DAILY_COOLDOWN_SEC` | 3600 | 일일 한도 429 휴식 시간 |

- 필수 설정: `PYTHONUNBUFFERED=1`(취소 시 버퍼 로그 유실 방지), 폴링마다 `save_state`(중간 취소 시 이력 보존), `git rebase --abort` 가드, 발행 단계 별도 타이머(요약 예산 초과 시 발행 0건 방지).

### 긴급 레인 (`urgent.py`)
지표 발표, FOMC, 잭슨홀 5분 주기 별도 수집(`main.py --urgent`).
- 지표 숫자 (`collectors/te_calendar.py`): `ko.tradingeconomics.com/calendar` 파싱(UTC 기준). 국가 칸 중첩 `<table>` 때문에 `data-id` 블록 분리 후 중첩 테이블 제거. 발표 후 45분(`TE_CAL_FRESH_MIN`) 이내만 발행.
- 지표 기사 (`collectors/tradingeconomics.py`): `/ws/stream.ashx` (`size <= 100`). 발표마다 URL이 같아 `?i={ID}` 부여.
- 연준 연설 (`collectors/fed_speech.py`): `speeches.xml` 피드 본문 직접 수집 (`BODY_LIMIT=18000`, 6000 제한 시 후반부 물가/금리 판단 누락).
- 정책 이벤트 (제목 정규식): CPI, PCE, PPI, 고용, PMI, GDP, FOMC, 유동성, 잭슨홀, 트럼프(크립토/연준/금리/증시 동반 시만).
- 라우팅/미러링: 미국은 `US Rates`, 그 외 `Global Macro`. FOMC/미국 거시/잭슨홀은 `mirror_to="이슈"` 미러링. `지표:`/`긴급:` 힌트는 `relevant: true` 예외.

### 심층 요약 (FOMC, 연준 연설, 잭슨홀)
`NewsItem.deep = True` -> `BRIEFING_SYSTEM_PROMPT` + `summarize_briefing()` 경로로 10~16개 bullet 심층 요약 생성.

## 6. 무료 한도

모델별, 분당/일일 독립 적용. 절감 전략 상세는 `RULES.md` 참고.

| 모델 | 일일 한도 (2026-10-01 실측) | 비고 |
| :--- | :--- | :--- |
| `gemini-3.1-flash-lite` | 500 | 주 모델 |
| `gemini-3.5-flash-lite` | 500 | `gemini-flash-lite-latest` 동일 버킷 별칭 (`MODEL_ALIAS`) |
| `gemini-3.6-flash` | 20 | 예비 |
| `gemini-3.7-flash` | 20 | 예비 |
| `gemini-3.5-flash` | 20 | 예비 |
| `gemini-3-flash-preview` | 20 | 예비 |
| 합계 | 1,080 | 리셋 태평양 자정 = 16:00 KST, 분당 15 RPM (`RATE_LIMIT_RPM=12`) |

- 미사용 모델: `gemini-3.1-flash-lite-preview`(한도 공유), `gemma-4-*`(빈 응답), `gemini-2.5-*`(퇴역).
- 쿨다운/로테이션: 대용량 모델 우선 소진 후 동급 내 순환(`_rotate`). 일일 한도 429 시 `MODEL_DAILY_COOLDOWN_SEC`(1시간) 휴식 (영구 제외 시 새벽 오류로 아침 내내 정지, 90초 휴식 시 `all_exhausted()` 헛돔).
- 계측/증설: `summarizer._count` -> `Store.add_call_counts`로 KST 16시 기준 실측. 증설 시 동일 Google 계정 내 새 프로젝트로 키 발급.

## 7. 주요 결정

- 채널 -> 슈퍼그룹: 텔레그램 Topics(탭)는 슈퍼그룹 전용.
- Claude API -> Gemini 무료 티어: 운영비 0원 조건, 포맷/품질 유지 확인.
- 주 모델 `gemini-3.1-flash-lite`: 일 500건 무료 한도로 상시 운영 가능한 모델.
- Public 리포 유지: Private는 Actions 무료 2,000분/월 초과.
- 2025-01 전체 백필 보류: 10만 건 이상, 한도/도배/저작권 이슈.
- X(트위터) 직접 수집 제외: 크롤링 차단 및 API 월 $200+ -> 캡처 채널 비전 파싱 대체.
- 상태판 GitHub Pages: 외부 공유 링크 계정 종속(404) 해결, 동일 출처 JSON으로 CSP 제약 없음.
- 외부 DB 미사용: 퍼블릭 리포 히스토리로 상태 공유, 외부 DB는 장애 지점만 증가.
- 업비트 우회 포기: 클라우드 403 우회 유지비 대비 효용 낮음, 빗썸 대체.
- 벡터 DB 미사용: 코퍼스 2MB 이하 환경에서 BM25 + 최신성이 비용/설명력 우위.

## 8. 트러블슈팅

1. 블록미디어 사이트맵 백필: 번호 없는 `post-sitemap.xml`은 2018년 아카이브, 숫자가 클수록 최신.
2. Telethon 비대화형 대기: `start()`는 미인증 시 stdin 무한 대기 -> `connect()` + `is_user_authorized()` 사용 (`tg_login.py`는 TTY 필요).
3. Gemini JSON 파싱: 응답 앞뒤 설명 텍스트 혼입 대응 -> `_extract_json()`으로 객체만 추출.
4. `mark_seen`과 시간 예산: 발행 전 호출되므로 중간 종료 시 유실. 항목 처리 전 예산 컷, 미처리 건은 `main.SKIPPED`로 이월.
5. 요약/발행 타이머 분리: 병목인 요약 단계에도 예산 적용, 발행 단계 별도 시계 부여.
6. 커밋 메시지 `[skip ci]`: 설명용으로라도 포함되면 푸시 무시.
7. RSS 실패 로깅: `httpx` 연결 오류는 메시지가 비어 예외 타입 함께 기록.
8. 블록미디어 리서치 중복: 일반 `/feed`에도 올라오므로 중복제거 키 공유.
9. DB rebase 덮어쓰기: `git pull --rebase -X ours` 시 탭 이동 기록 유실.
10. zsh 단어 분리/따옴표: 변수 분리 주의, 커밋 메시지는 `git commit -F -` heredoc 사용.
11. 푸시 전 import 검증: `ast.parse`만으로 동기 함수 내 `await` 혼입 미탐 -> 실제 `import` 확인 필수.
12. `--dry-run` 전달: `--once` 실행 시 누락되어 실제 발행 후 롤백한 이력 있음.
13. 상태판 마크다운 렌더러: 백틱 시작 줄 무한 루프 이슈 -> 모든 분기 인덱스 증가 및 반복 상한 적용.

## 9. 배포 / 백업 / 롤백

실행 중인 잡은 시작 시점 코드로 5시간 30분 동작. 즉시 반영 시 실행 중 잡 취소 (대기 잡이 이어받으며 `if: always()`로 이력 저장).

```bash
# 로컬 키체인 토큰으로 실행 중 잡 취소
TOKEN=$(printf 'protocol=https\nhost=github.com\n\n' | git credential fill | sed -n 's/^password=//p')
ID=$(curl -s "https://api.github.com/repos/programmerSon717/market-intel-agent/actions/workflows/bot.yml/runs?per_page=8" \
  -H "Accept: application/vnd.github+json" | python3 -c "import json,sys
for r in json.load(sys.stdin)['workflow_runs']:
    if r['status']=='in_progress': print(r['id']); break")
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/programmerSon717/market-intel-agent/actions/runs/${ID}/cancel"
```

### 상태판 원클릭 롤백
상태판(`docs/index.html`) 롤백 버튼 -> `.github/workflows/rollback.yml` 실행 -> 실행 중 루프 취소 -> 작업트리 복원(보존 목록 제외) -> `main` 커밋/푸시 -> 봇 재기동.

| 보존 경로 | 롤백 시 영향 |
| :--- | :--- |
| `botstate.sqlite3` | 기발행 뉴스 전체 재발행 |
| `topics.json` | 토픽 `thread_id` 캐시 소실, 탭 중복 생성 |
| `docs/`, `admin/` | 롤백 UI 소실로 최신 복귀 불가 |
| `HANDOFF.md`, `RULES.md` | 운영 문서 소실 |
| `rollback.yml` | 워크플로 소실로 재호출 불가 |

- 안전장치: `git reset --hard` 대신 새 커밋으로 롤백(최신 복귀 가능), `rollback` concurrency 그룹 분리, `git merge-base --is-ancestor`로 `main` 조상 커밋만 허용, PAT은 브라우저 `localStorage`에만 저장.

### 백업
- `<local-backup>/2026-08-27_pre-bot-swap/`: 봇 교체 직전 전체 사본 (`.env`, 세션, DB, `.git`, `RESTORE.md`, 체크섬).
- git 태그 `verified-2026-08-28-newbot`: 신규 봇 검증 시점. 복구 시 `TELEGRAM_BOT_TOKEN` 시크릿 동시 원복.

## 10. 남은 일

- 진행 예정: 영문판 `WORKFLOW_PAT` 등록 (미등록으로 2026-09-03 3시간 정지), `MODEL_RPM` 한국어판 적용 검토.
- 보류: 거래소이슈 "완료/종료" 공지 필터링, 바이빗/OKX 공지 추가, CryptoBriefing Cloudflare 간헐 차단, 국가별 규제 12시간 창 탈락률 개선.
- 미진행: 업비트 클라우드 403 우회, 과거 해시태그 소급 수정.
- 거래소 API 접근성 (2026-08-29): 빗썸 200, 바이빗 200, OKX 200, 바이낸스 200, 코빗 503, 코인베이스 403, 업비트 403(클라우드).

## 11. 커스터마이징

- 프롬프트/분류: `prompts_ko.py` (`SYSTEM_PROMPT`, `BRIEFING_SYSTEM_PROMPT`, 분류/중복 기준)
- 임계값/소스: `.env` (`MIN_IMPORTANCE`), `config.py` (`rss_sources`, 종합지는 `prefilter.GENERAL_SOURCES` 추가)
- 토픽/렌더링: `topics.py` (`CATEGORIES`) -> `setup_topics.py`, `main.normalize_category` 별칭 추가, `publisher.py` (`render()`, `_source_line()`, `_tab_tag`)
- 미러링: `NewsItem.mirror_to` (`published.mirror_ids`에 사본 ID 기록)

## 12. 검증된 RSS 소스

- 국내: 블록미디어, 토큰포스트, 블록체인투데이, 금융위원회 보도자료, ZDNet Korea
- 미국: CoinDesk, The Block, Decrypt, The Defiant, Protos, Bitcoin.com, CryptoSlate, Cointelegraph, DL News, 로이터(크립토/규제), SEC/CFTC/연준 보도자료
- 일본: CoinPost, あたらしい経済, NADA NEWS, CoinChoice
- 중국/홍콩: PANews, ChainCatcher / MetaEra, SCMP
- 싱가포르/UAE/베트남: Business Times, Straits Times, FinTech News SG, Tech in Asia / Gulf News, Arabian Business, Economy Middle East, FinTech News ME / Vietnam News, VnExpress, Forkast
- 규제 전문: CryptoSlate 규제, CryptoBriefing 규제, Blockworks 정책, Cointelegraph 규제
- 제외: 디센터(404), 코인데스크코리아(빈 응답), Rekt(500), 코인리더스(404), 한국은행/금감원(빈 응답), 블록미디어 정책(`?cat=policy` 일반 피드와 동일).
