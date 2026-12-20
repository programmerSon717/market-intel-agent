"""설정. .env 또는 환경변수"""
import os
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


@dataclass
class Settings:
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_channel_id: str = os.getenv("TELEGRAM_CHANNEL_ID", "")  # @채널명 or -100xxxxxxxxxx

    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    # 무료 한도 500건/일은 이거 하나. 다른 flash 는 20건/일이라 주 모델로 쓰면 바로 멈춤

    # 검색 봇. 비우면 발행 봇 그대로 씀
    # 따로 두는 이유: 채널 뉴스랑 1:1 질문이 대화 목록에 섞임
    assistant_bot_token: str = os.getenv("ASSISTANT_BOT_TOKEN", "")
    assistant_bot_username: str = os.getenv("ASSISTANT_BOT_USERNAME", "")  # @ 빼고

    # 비우면 발행 키 공용. 한도가 프로젝트 단위라 같은 키면 검색이 발행 몫 깎음
    gemini_search_api_key: str = os.getenv("GEMINI_SEARCH_API_KEY", "")

    # 미사용. 롤백용
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    claude_model: str = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")

    poll_exchange_sec: int = int(os.getenv("POLL_EXCHANGE_SEC", "120"))
    poll_rss_sec: int = int(os.getenv("POLL_RSS_SEC", "420"))

    min_importance: int = int(os.getenv("MIN_IMPORTANCE", "3"))
    # 올리지 말 것. 규제/시장 기사 대부분 3점이라 4로 하면 탭이 빔 (20건 중 1건 발행)
    policy_min_importance: int = int(os.getenv("POLICY_MIN_IMPORTANCE", "3"))

    # 0이면 제한 없음. 오래된 건 seen 으로만 기록
    max_age_hours: int = int(os.getenv("MAX_AGE_HOURS", "12"))
    # 구글뉴스 when:7d 라 12h 로 자르면 195건 중 1건 남음 (2026-08-30)
    regulation_max_age_hours: int = int(os.getenv("REGULATION_MAX_AGE_HOURS", "48"))

    # --once 시간 상한. CI 타임아웃으로 죽으면 이력 저장 안 돼서 중복 발행됨
    run_budget_sec: int = int(os.getenv("RUN_BUDGET_SEC", "0"))

    db_path: str = os.getenv("DB_PATH", "botstate.sqlite3")

    # 슈퍼그룹 전용
    use_topics: bool = os.getenv("USE_TOPICS", "false").lower() == "true"
    topics_file: str = os.getenv("TOPICS_FILE", "topics.json")

    # 공개 채널은 t.me/s/ 로 읽음 (로그인 불필요). 비공개만 Telethon
    tg_web_channels: list = field(default_factory=lambda: [
        c.strip() for c in os.getenv(
            "TG_WEB_CHANNELS", os.getenv("TG_SOURCE_CHANNELS", "")
        ).split(",") if c.strip()
    ])

    # my.telegram.org 발급
    tg_api_id: str = os.getenv("TG_API_ID", "")
    tg_api_hash: str = os.getenv("TG_API_HASH", "")
    tg_source_channels: list = field(default_factory=lambda: [
        c.strip() for c in os.getenv("TG_SOURCE_CHANNELS", "").split(",") if c.strip()
    ])

    # 매체 규제 섹션 RSS 가 거의 404 라 구글뉴스 검색으로 대체
    # 힌트에 '규제' 들어가야 정책 탭 후보로 잡힘
    regulation_sources: list = field(default_factory=lambda: [
        ("규제:미국", "crypto regulation SEC OR CFTC OR stablecoin bill when:7d", "en-US", "US", "US:en", "미국/규제"),
        ("규제:한국", "가상자산 규제 금융위 OR 금감원 OR 디지털자산기본법 when:7d", "ko", "KR", "KR:ko", "한국/규제"),
        ("규제:일본", "暗号資産 規制 金融庁 OR ステーブルコイン when:7d", "ja", "JP", "JP:ja", "일본/규제"),
        ("규제:홍콩", "Hong Kong crypto regulation SFC OR stablecoin when:7d", "en-US", "US", "US:en", "홍콩/규제"),
        ("규제:싱가포르",  # "MAS" 따옴표 빼면 OR 묶임이 틀어져서 무관한 기사 섞임 (51건 중 9건)
         'Singapore "MAS" crypto OR digital asset OR stablecoin when:14d', "en-US", "US", "US:en", "싱가포르/규제"),
        ("규제:UAE", "UAE OR Dubai crypto regulation VARA OR ADGM when:7d", "en-US", "US", "US:en", "UAE/규제"),
        ("규제:베트남", "quy định tài sản số OR crypto Việt Nam when:7d", "vi", "VN", "VN:vi", "베트남/규제"),
        ("규제:중국", "China crypto regulation PBOC OR digital yuan when:7d", "en-US", "US", "US:en", "중국/규제"),
        # 이하 피드 없는 매체라 site: 검색
        ("Decenter", "site:decenter.kr 가상자산 OR 디지털자산 OR 스테이블코인 when:7d", "ko", "KR", "KR:ko", "한국/규제"),
        # 영어 쿼리로는 인민은행/증감회 발표 못 잡음
        ("규제:중국", "中国 加密货币 OR 稳定币 OR 区块链 监管 OR 政策 when:7d",
         "zh-CN", "CN", "CN:zh-Hans", "중국/규제"),
        ("CoinDesk 규제", "site:coindesk.com regulation OR SEC OR policy when:7d", "en-US", "US", "US:en", "미국/규제"),
        ("The Block", "site:theblock.co regulation OR policy OR SEC when:7d", "en-US", "US", "US:en", "미국/규제"),
        ("Blockhead", "site:blockhead.co MAS OR regulation OR tokenisation when:7d", "en-US", "US", "US:en", "싱가포르/규제"),
        ("BlockBeats", "site:theblockbeats.info 香港 OR 监管 OR 稳定币 when:7d", "zh-CN", "CN", "CN:zh-Hans", "중국/규제"),
        ("Odaily", "site:odaily.news 监管 OR 稳定币 OR 香港 when:7d", "zh-CN", "CN", "CN:zh-Hans", "중국/규제"),
        ("Foresight News", "site:foresightnews.pro 香港 OR 监管 OR RWA when:7d", "zh-CN", "CN", "CN:zh-Hans", "홍콩/규제"),
        ("Vietnam Investment Review", "site:vir.com.vn crypto OR blockchain OR digital asset when:7d", "en-US", "US", "US:en", "베트남/규제"),
    ])

    # urgent.py 용. rss_sources 랑 겹치게 넣지 말 것 (중복 수집)
    # investing 캘린더/AJAX 는 Cloudflare 403 이라 RSS 만 됨
    urgent_sources: list = field(default_factory=lambda: [
        # news_95 넣으면 Trading Economics 랑 같은 지표 두 번 나감
        ("Investing 경제뉴스", "https://kr.investing.com/rss/news_14.rss", "지표"),
        ("연준 보도자료", "https://www.federalreserve.gov/feeds/press_all.xml", "미국"),
    ])

    # (이름, URL, 분류 힌트). 2026-08 수신 확인된 것만
    rss_sources: list = field(default_factory=lambda: [
        # 한국
        ("ZDNet Korea", "https://zdnet.co.kr/feed", "한국"),
        # 미국
        ("DL News", "https://dlnews.com/arc/outboundfeeds/rss/", "미국"),
        # UAE
        ("Arabian Business", "https://arabianbusiness.com/feed", "UAE"),
        # 403/429 로 막힌 매체. 구글뉴스 우회는 약관상 애매해서 끔 (2026-12-21). 허가 받으면 원래 RSS 로 복구
        # ("FinTech News ME", "https://news.google.com/rss/search?q=site%3Afintechnews.ae%20when%3A2d&hl=en-AE&gl=AE&ceid=AE%3Aen", "UAE"),
        ("Economy Middle East", "https://economymiddleeast.com/feed", "UAE"),
        ("Gulf News", "https://gulfnews.com/feed", "UAE"),
        # 싱가포르
        # 403/429 로 막힌 매체. 구글뉴스 우회는 약관상 애매해서 끔 (2026-12-21). 허가 받으면 원래 RSS 로 복구
        # ("FinTech News SG", "https://news.google.com/rss/search?q=site%3Afintechnews.sg%20when%3A1d&hl=en-SG&gl=SG&ceid=SG%3Aen", "싱가포르"),
        ("Tech in Asia", "https://techinasia.com/feed", "싱가포르"),
        # 베트남
        # 403/429 로 막힌 매체. 구글뉴스 우회는 약관상 애매해서 끔 (2026-12-21). 허가 받으면 원래 RSS 로 복구
        # ("Vietnam News", "https://news.google.com/rss/search?q=site%3Avietnamnews.vn%20crypto%20OR%20blockchain%20OR%20%22digital%20asset%22%20when%3A2d&hl=en-US&gl=US&ceid=US%3Aen", "베트남"),
        ("VnExpress", "https://vnexpress.net/rss/kinh-doanh.rss", "베트남"),
        # 중국
        ("PANews", "https://panewslab.com/rss.xml", "중국"),
        ("ChainCatcher", "https://chaincatcher.com/rss.xml", "중국"),
        # 홍콩
        ("MetaEra", "https://metaera.hk/rss.xml", "홍콩"),
        # 일본
        ("NADA NEWS", "https://www.nadanews.com/feed/", "일본"),
        ("CoinChoice", "https://coinchoice.net/feed", "일본"),

        # 규제만 실제로 걸러 나오는 섹션만
        ("CryptoSlate 규제", "https://cryptoslate.com/regulation/feed/", "해외/규제"),
        ("CryptoBriefing 규제", "https://cryptobriefing.com/category/regulation/feed/", "해외/규제"),
        ("Blockworks 정책", "https://blockworks.co/feed/category/policy", "해외/규제"),
        # 국내
        ("블록미디어", "https://www.blockmedia.co.kr/feed", "국내"),
        # 403/429 로 막힌 매체. 구글뉴스 우회는 약관상 애매해서 끔 (2026-12-21). 허가 받으면 원래 RSS 로 복구
        # ("토큰포스트", "https://news.google.com/rss/search?q=site%3Atokenpost.kr%20when%3A1d&hl=ko&gl=KR&ceid=KR%3Ako", "국내"),
        ("블록체인투데이", "https://www.blockchaintoday.co.kr/rss/allArticle.xml", "국내"),
        ("금융위원회 보도자료", "http://www.fsc.go.kr/about/fsc_bbs_rss/?fid=0111", "국내"),
        # 블록미디어 ?cat=policy 다시 넣지 말 것. 필터 안 먹어서 같은 기사 두 번 나감 (2026-08-28)
        # 일본. 금융청 소식은 현지 매체가 빠름
        ("CoinPost(일본)", "https://coinpost.jp/?feed=rss2", "일본"),
        ("あたらしい経済(일본)", "https://www.neweconomy.jp/feed", "일본"),
        # 홍콩, 아시아
        ("Forkast(아시아)", "https://forkast.news/feed/", "아시아"),
        ("SCMP(홍콩)", "https://www.scmp.com/rss/36/feed", "홍콩"),
        # 싱가포르
        ("Business Times(싱가포르)", "https://www.businesstimes.com.sg/rss/banking-finance", "싱가포르"),
        ("Straits Times(싱가포르)", "https://www.straitstimes.com/news/business/rss.xml", "싱가포르"),
        # 미국 규제기관
        ("CFTC 보도자료", "https://www.cftc.gov/RSS/RSSGP/rssgp.xml", "미국"),
        ("연준 보도자료", "https://www.federalreserve.gov/feeds/press_all.xml", "미국"),
        # 해외. 로이터는 자체 RSS 폐지돼서 구글뉴스 경유
        ("로이터(크립토)",
         "https://news.google.com/rss/search?q=site%3Areuters.com%20crypto%20OR%20bitcoin%20OR%20cryptocurrency&hl=en-US&gl=US&ceid=US%3Aen",
         "해외"),
        ("로이터(규제)",
         "https://news.google.com/rss/search?q=site%3Areuters.com%20crypto%20regulation%20OR%20SEC%20OR%20stablecoin&hl=en-US&gl=US&ceid=US%3Aen",
         "해외"),
        # 403/429 로 막힌 매체. 구글뉴스 우회는 약관상 애매해서 끔 (2026-12-21). 허가 받으면 원래 RSS 로 복구
        # ("CoinDesk", "https://news.google.com/rss/search?q=site%3Acoindesk.com%20when%3A1d&hl=en-US&gl=US&ceid=US%3Aen", "해외"),
        ("Bitcoin.com", "https://news.bitcoin.com/feed/", "해외"),
        ("CryptoSlate", "https://cryptoslate.com/feed/", "해외"),
        ("Cointelegraph", "https://cointelegraph.com/rss", "해외"),
        ("Cointelegraph 규제", "https://cointelegraph.com/rss/tag/regulation", "해외"),
        ("The Block", "https://www.theblock.co/rss.xml", "해외"),
        ("Decrypt", "https://decrypt.co/feed", "해외"),
        ("The Defiant", "https://thedefiant.io/api/feed", "해외"),
        ("Protos", "https://protos.com/feed/", "해외"),
        ("SEC 보도자료", "https://www.sec.gov/news/pressreleases.rss", "해외"),
    ])


settings = Settings()
