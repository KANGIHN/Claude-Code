"""
config.py — 전역 설정 관리 모듈

역할:
  - 환경변수(.env)를 로딩하고 전역 상수로 노출
  - 스코어카드 배점 기준과 의사결정 임계값을 한 곳에서 관리
  - 배점을 바꾸고 싶을 때 이 파일만 수정하면 전체 반영됨

주요 상수:
  - DART_API_KEY / TELEGRAM_*: 외부 서비스 인증
  - DB_PATH: SQLite 파일 경로
  - SCORECARD_WEIGHTS: 항목별 배점 기준 (총 100점)
  - DECISION_THRESHOLDS: 점수별 투자 판단 문구
"""

import os
import logging
from pathlib import Path
from dotenv import load_dotenv

# .env 파일 로드 (파일 없어도 오류 없이 진행)
load_dotenv()

# ── 경로 설정 ────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

# ── 외부 서비스 인증 ─────────────────────────────────────────
DART_API_KEY       = os.getenv("DART_API_KEY", "")
DART_BASE_URL      = "https://opendart.fss.or.kr/api"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID", "")

# ── DB 경로 ──────────────────────────────────────────────────
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "ipo_scorecard.db")))

# ── 로깅 설정 ────────────────────────────────────────────────
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# ── 스코어카드 배점 기준 (총 100점) ─────────────────────────
#
# 구조: { 항목명: { weight: 최대점수, thresholds: [(기준값, 점수), ...] } }
#
# thresholds 해석 방식:
#   - 기본: 변수 >= 기준값이면 해당 점수 부여 (내림차순으로 탐색)
#   - float_ratio: 변수 < 기준값이면 점수 부여 (낮을수록 좋은 역방향 지표)
#
# 조정 방법: 3~6개월 운영 후 실제 수익률과 비교해 가중치 수정
SCORECARD_WEIGHTS: dict = {

    # [25점] 기관투자자 수요예측 경쟁률
    # 기관이 많이 참여할수록 상장 후 수급이 좋음
    "institutional_competition": {
        "weight": 25,
        "thresholds": [   # (경쟁률 최소값, 부여 점수) — 내림차순
            (1500, 25),
            (1000, 20),
            (500,  12),
            (0,     5),
        ],
    },

    # [25점] 의무보유 확약 비율 (%)
    # 기관이 물량을 바로 팔지 않겠다고 약속한 비율 → 높을수록 상장일 공급 압력 낮음
    "lockup_ratio": {
        "weight": 25,
        "thresholds": [   # (확약비율% 최소값, 부여 점수)
            (50, 25),
            (30, 20),
            (15, 12),
            (0,   3),
        ],
    },

    # [20점] 상장 직후 유통 가능 물량 비율 (%) — 역방향 지표
    # 낮을수록 상장 초기 매도 압력이 적어 주가 방어에 유리
    "float_ratio": {
        "weight": 20,
        "thresholds": [   # (유통비율% 상한값, 부여 점수) — 변수 < 상한이면 부여
            (20, 20),
            (30, 15),
            (50,  8),
            (float("inf"), 2),
        ],
        "reverse": True,  # 낮을수록 좋은 역방향 지표 플래그
    },

    # [15점] 공모가 확정 위치 (0.0 = 밴드 하단, 1.0 = 밴드 상단)
    # 수요예측에서 높은 가격이 확정될수록 기관 수요가 강함을 의미
    "offer_price_position": {
        "weight": 15,
        "thresholds": [   # (위치 최소값, 부여 점수)
            (1.0, 15),    # 상단 초과 (상단 == 1.0)
            (0.8, 12),    # 상단 근처
            (0.4,  6),    # 중간
            (0.0,  0),    # 하단
        ],
    },

    # [15점] 시장 모멘텀: KOSDAQ 최근 5거래일 누적 수익률 (%)
    # 상장 직전 시장 흐름이 상승세일수록 유리한 환경
    "market_momentum": {
        "weight": 15,
        "thresholds": [   # (5일 수익률% 최소값, 부여 점수)
            ( 2.0, 15),
            ( 0.0, 10),
            (-2.0,  5),
            (float("-inf"), 0),
        ],
    },
}

# ── 투자 의사결정 기준 ───────────────────────────────────────
# { 점수 하한: "판단 문구" } — 내림차순으로 탐색
DECISION_THRESHOLDS: dict[int, str] = {
    80: "적극 참여 (균등 + 비례 청약)",
    60: "균등 청약만 참여 (소액)",
    40: "패스 권장",
     0: "확실한 패스",
}

# ── DART 공시 유형 코드 ──────────────────────────────────────
DART_FILING_TYPES = {
    "증권신고서_주식":   ("A", "F001"),   # (pblntf_ty, pblntf_detail_ty)
    "증권신고서_정정":   ("A", "F002"),   # 수요예측 결과 포함 정정 신고서
    "발행실적보고서":    ("A", "F004"),
}

# ── 설정 검증 ────────────────────────────────────────────────
def validate_config() -> list[str]:
    """필수 환경변수 누락 여부를 확인하고 경고 목록을 반환합니다."""
    warnings = []
    if not DART_API_KEY:
        warnings.append("DART_API_KEY 미설정 — DART 데이터 수집 불가")
    if not TELEGRAM_BOT_TOKEN:
        warnings.append("TELEGRAM_BOT_TOKEN 미설정 — 텔레그램 알림 비활성화")
    if not TELEGRAM_CHAT_ID:
        warnings.append("TELEGRAM_CHAT_ID 미설정 — 텔레그램 알림 비활성화")
    return warnings
