"""prompts_ko re-export 용. 영문판 분리 후 남은 껍데기

합치지 말 것. 한 글자만 틀어져도 발행문 바뀜 (tests/ko_snapshot.py)
"""
from prompts_ko import *          # noqa: F401,F403
from prompts_ko import (          # noqa: F401
    ANSWER_SYSTEM_PROMPT, build_answer_prompt,
    build_digest_prompt, build_insight_prompt, build_overview_prompt,
    build_purge_prompt, build_recent_block, build_reroute_prompt,
    build_user_prompt,
)
