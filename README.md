# market-intel-agent

- 국내 규제, 거래소 공지, 해외 크립토/거시 이슈를 24시간 자율 수집, 중복판정, 요약해서 텔레그램 16개 탭으로 라우팅하는 AI 에이전트(Agent).
- GitHub Actions에서 24시간 돌아감.

## Architecture

![Architecture](docs/architecture.svg)

## Agent Design

- **Multi-Model Orchestration:** 7개 Gemini 모델 폴백, 모델별 스로틀/쿨다운 및 로테이션으로 무료 티어 한도 내 24시간 무중단 운영
- **2-Stage Memory & Dedup:** SQLite URL 정규화(1차) + 최근 12시간 발행 컨텍스트 기반 LLM 의미론적 중복/업데이트 판정(2차)
- **Deterministic Guardrails:** 사전 키워드 필터(`prefilter.py`), 국가 오분류 강제 보정(`country.py`), 한자/가나 잔존 차단(`lang.py`), 인명 변조 방지 프롬프트 가드(`prompts_ko.py`)
- **Serverless GitOps Ops:** GitHub Actions 5.5시간 자가 체이닝(`workflow_dispatch`), Git 기반 상태 영속화(`botstate.sqlite3`), GitHub Pages 모니터링 및 1-Click 롤백

## Requirements

- Python 3 (asyncio)
- Google Gemini API 키 (무료 티어)
- Telegram 봇 토큰
- SQLite (`botstate.sqlite3`)

## Install

1. 텔레그램 채널 생성, @BotFather로 봇 생성, 봇을 채널 관리자로 추가
2. `.env.example`를 `.env`로 복사하고 토큰 입력
3. 설치

```bash
pip install -r requirements.txt
python main.py --warm   # 최초 1회: 기존 뉴스를 발행 없이 등록 (과거 뉴스 폭탄 방지)
python main.py          # 상시 실행
```

## Usage

```bash
python main.py --once              # 1회 수집/발행 후 종료
python main.py --once --dry-run    # 발행 없이 확인
python main.py --urgent            # 긴급 레인만 1회
python main.py --digest            # 시간별 다이제스트
```

백필:

```bash
python main.py --since 2026-08-16 --dry-run   # 발행 없이 대상 확인
python main.py --since 2026-08-16             # 실제 발행
```

- 지정 날짜 00:00 KST 이후 기사만 시간순으로 발행함.
- 발행일 없는 소스(거래소 공지 등)는 제외. 과거 공지가 끝없이 들어오기 때문.
- 블록미디어는 RSS가 최신 10건만 줘서 공개 사이트맵으로 당일분 채움.

## Note

- 스타일/프롬프트: `prompts_ko.py` (`SYSTEM_PROMPT`)
- 소스 추가: RSS는 `config.py`의 `rss_sources`, API 방식은 `collectors/`에 추가 후 `main.py` 연결
- 발행 기준: `.env`의 `MIN_IMPORTANCE` (기본 3)
- 메시지 포맷: `publisher.py`의 `render()`
- 거래소 공지(Binance/Bithumb)는 비공식 API라 구조 바뀌거나 막히면 스킵됨

### GitHub Actions

`.github/workflows/bot.yml`로 24시간 동작. Private 리포는 무료 2,000분/월 초과해서 Public 권장.

- `Settings -> Secrets -> Actions`에 `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_ID`, `GEMINI_API_KEY`, `WORKFLOW_PAT` 등록
- 실행마다 `botstate.sqlite3`를 리포에 커밋해서 중복 발행 방지
- Telethon 채널 수집은 개인 세션 파일 문제로 로컬 전용

## TODO

- [ ] X(트위터) 특정 계정 모니터링 (`collectors/x.py`, 유료 API 필요해서 보류)
- [ ] RSS summary 짧은 소스 본문 크롤링(`trafilatura`)
- [ ] 원문 `og:image` 같이 발행 (`sendPhoto`)
- [ ] 하루치 모아서 아침 브리핑 1건
