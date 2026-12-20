from dataclasses import dataclass


@dataclass
class NewsItem:
    source: str
    unique_id: str       # dedup 키 (URL or article id)
    title: str
    url: str
    body: str = ""
    region_hint: str = ""  # 힌트일 뿐, 최종 판단은 LLM
    published_at: float | None = None  # epoch. 백필 날짜 필터용

    # 트윗 캡처 등. 있으면 비전 모델로 요약
    image: bytes | None = None
    image_mime: str = "image/jpeg"
    image_url: str = ""  # 지연 다운로드용

    # 있으면 모델/country.enforce 결과 무시 (ex. 블록미디어 리서치 -> 이슈)
    force_category: str = ""

    # FOMC, 연준 연설 등. summarize_briefing 로 감
    deep: bool = False

    # FOMC, 미국 거시, 잭슨홀은 Global Macro + 이슈 둘 다 올림
    mirror_to: str = ""

    # 퍼온 글 원문 주소. 없으면 url
    origin_url: str = ""
