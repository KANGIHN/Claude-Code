"""
scoring/scorecard.py — IPO 스코어카드 계산 엔진

역할:
  - IPO 데이터와 시장 컨텍스트를 입력받아 100점 만점 스코어 산출
  - 항목별 부분 점수 계산 및 투자 판단 결정
  - 텔레그램/대시보드용 리포트 문자열 생성

주요 함수:
  - calculate_score()    : 핵심 함수 — 스코어카드 전체 계산
  - get_decision()       : 총점 → 투자 판단 문구 변환
  - generate_report()    : 알림/출력용 포맷된 리포트 문자열 생성
  - run_backtest()       : DB의 전체 과거 데이터로 전략 성과 분석

스코어 구조 (총 100점):
  기관 경쟁률      /25점 — 수요예측 기관 참여 강도
  의무확약 비율    /25점 — 기관의 장기 보유 의지
  유통가능 물량    /20점 — 상장 초기 매도 압력 (역방향)
  공모가 위치      /15점 — 밴드 내 확정가 위치
  시장 모멘텀      /15점 — KOSDAQ 5거래일 누적 수익률
"""

import logging
from datetime import date
from typing import Optional

from config import SCORECARD_WEIGHTS, DECISION_THRESHOLDS

logger = logging.getLogger(__name__)


class ScorecardEngine:
    """IPO 스코어카드 계산 및 리포트 생성 클래스."""

    def _score_item(self, value: Optional[float], item_config: dict) -> float:
        """
        단일 항목의 점수를 계산합니다.

        Args:
            value:       입력 변수 값 (None이면 0점)
            item_config: SCORECARD_WEIGHTS의 항목 설정

        Returns:
            부여된 점수 (float)
        """
        if value is None:
            logger.debug("값 없음 → 0점 처리")
            return 0.0

        thresholds = item_config["thresholds"]
        is_reverse = item_config.get("reverse", False)

        if is_reverse:
            # 역방향: value < threshold 조건 (낮을수록 좋음)
            for threshold, score in thresholds:
                if value < threshold:
                    return float(score)
        else:
            # 정방향: value >= threshold 조건 (내림차순으로 탐색)
            for threshold, score in thresholds:
                if value >= threshold:
                    return float(score)

        return 0.0

    def calculate_score(self, ipo_data: dict, market_context: dict) -> dict:
        """
        IPO 데이터와 시장 컨텍스트를 받아 스코어카드 전체를 계산합니다.

        Args:
            ipo_data:       ipos + demand_forecast 조인 데이터 (DB에서 조회)
            market_context: MarketCollector.get_market_context() 결과

        Returns:
            {
                "total_score":           float,      # 총점 (0~100)
                "decision":              str,        # 투자 판단 문구
                "score_institutional":   float,      # 기관 경쟁률 점수
                "score_lockup":          float,      # 확약비율 점수
                "score_float":           float,      # 유통물량 점수
                "score_offer_price":     float,      # 공모가 위치 점수
                "score_market":          float,      # 시장 모멘텀 점수
                "market_momentum_snapshot": float,   # 계산 시점 모멘텀
                "score_date":            str,        # 계산 날짜
                "input_values":          dict,       # 입력값 스냅샷 (검증용)
            }
        """
        # 입력값 추출
        inst_competition  = ipo_data.get("institutional_competition")
        lockup_ratio      = ipo_data.get("lockup_ratio")
        float_ratio       = ipo_data.get("float_ratio")
        offer_price_pos   = ipo_data.get("offer_price_position")
        kosdaq_momentum   = market_context.get("kosdaq_5d_momentum")

        # 항목별 점수 계산
        score_inst   = self._score_item(inst_competition,  SCORECARD_WEIGHTS["institutional_competition"])
        score_lockup = self._score_item(lockup_ratio,      SCORECARD_WEIGHTS["lockup_ratio"])
        score_float  = self._score_item(float_ratio,       SCORECARD_WEIGHTS["float_ratio"])
        score_op     = self._score_item(offer_price_pos,   SCORECARD_WEIGHTS["offer_price_position"])
        score_market = self._score_item(kosdaq_momentum,   SCORECARD_WEIGHTS["market_momentum"])

        total = score_inst + score_lockup + score_float + score_op + score_market
        decision = self.get_decision(total)

        # 데이터 부족 경고 (핵심 필드 2개 이상 None이면)
        critical = [inst_competition, lockup_ratio, float_ratio]
        missing_count = sum(1 for v in critical if v is None)
        if missing_count >= 2:
            logger.warning(
                "핵심 데이터 %d개 누락 — 스코어 신뢰도 낮음 (수동 확인 권장)", missing_count
            )

        result = {
            "total_score":              round(total, 1),
            "decision":                 decision,
            "score_institutional":      score_inst,
            "score_lockup":             score_lockup,
            "score_float":              score_float,
            "score_offer_price":        score_op,
            "score_market":             score_market,
            "market_momentum_snapshot": kosdaq_momentum,
            "score_date":               date.today().isoformat(),
            "input_values": {
                "institutional_competition": inst_competition,
                "lockup_ratio":              lockup_ratio,
                "float_ratio":               float_ratio,
                "offer_price_position":      offer_price_pos,
                "kosdaq_5d_momentum":        kosdaq_momentum,
            },
        }

        logger.info(
            "[%s] 스코어: %.1f/100 → %s",
            ipo_data.get("corp_name", "?"), total, decision
        )
        return result

    def get_decision(self, total_score: float) -> str:
        """
        총점을 투자 판단 문구로 변환합니다.

        Args:
            total_score: 총점 (0~100)

        Returns:
            판단 문구 (DECISION_THRESHOLDS 기준)
        """
        for threshold in sorted(DECISION_THRESHOLDS.keys(), reverse=True):
            if total_score >= threshold:
                return DECISION_THRESHOLDS[threshold]
        return DECISION_THRESHOLDS[0]

    def generate_report(
        self, corp_name: str, score_result: dict, ipo_data: dict
    ) -> str:
        """
        텔레그램 알림 및 터미널 출력용 리포트 문자열을 생성합니다.

        Args:
            corp_name:    회사명
            score_result: calculate_score() 반환값
            ipo_data:     IPO 기본 정보 dict

        Returns:
            포맷된 리포트 문자열
        """
        market       = ipo_data.get("market", "-")
        listing_date = ipo_data.get("listing_date", "-")
        offer_price  = ipo_data.get("offer_price")
        lead_manager = ipo_data.get("lead_manager", "-")

        inputs = score_result.get("input_values", {})
        total  = score_result["total_score"]

        # 점수별 등급 표시
        grade = (
            "A+" if total >= 85 else
            "A"  if total >= 75 else
            "B"  if total >= 65 else
            "C"  if total >= 50 else "D"
        )

        def fmt_val(val, suffix="", precision=1):
            if val is None:
                return "데이터 없음"
            return f"{val:,.{precision}f}{suffix}"

        def fmt_score(score, max_score):
            return f"{score:.0f}/{max_score}"

        report_lines = [
            "=" * 44,
            f"  IPO 스코어카드 리포트",
            "=" * 44,
            f"  종목명  : {corp_name} ({market})",
            f"  상장일  : {listing_date}",
            f"  공모가  : {fmt_val(offer_price, '원', 0) if offer_price else '미정'}",
            f"  주관사  : {lead_manager}",
            "-" * 44,
            "  [항목별 점수]",
            f"  기관 경쟁률   : {fmt_score(score_result['score_institutional'], 25)}"
            f"  ({fmt_val(inputs.get('institutional_competition'), ':1')})",
            f"  의무확약 비율  : {fmt_score(score_result['score_lockup'], 25)}"
            f"  ({fmt_val(inputs.get('lockup_ratio'), '%')})",
            f"  유통가능 물량  : {fmt_score(score_result['score_float'], 20)}"
            f"  ({fmt_val(inputs.get('float_ratio'), '%')})",
            f"  공모가 위치   : {fmt_score(score_result['score_offer_price'], 15)}"
            f"  (밴드 내 {fmt_val(inputs.get('offer_price_position'), '', 2)})",
            f"  시장 모멘텀   : {fmt_score(score_result['score_market'], 15)}"
            f"  (KOSDAQ 5일 {fmt_val(inputs.get('kosdaq_5d_momentum'), '%')})",
            "-" * 44,
            f"  총점   : {total:.1f}/100  [{grade}등급]",
            f"  판단   : {score_result['decision']}",
            "=" * 44,
        ]

        return "\n".join(report_lines)

    def run_backtest(self, scores: list[dict]) -> dict:
        """
        과거 스코어카드 결과와 실제 수익률을 비교해 전략 성과를 분석합니다.

        Args:
            scores: get_score_history()의 반환값 (실제 수익률 포함)

        Returns:
            {
                "total_cases":          전체 종목 수,
                "scored_above_60":      60점 이상 종목 수,
                "avg_return_all":       전체 평균 수익률,
                "avg_return_above_60":  60점 이상 참여 시 평균 수익률,
                "avg_return_above_80":  80점 이상 참여 시 평균 수익률,
                "win_rate_above_60":    60점 이상 중 양수 수익률 비율,
                "best_case":            최고 수익률 종목,
                "worst_case":           최저 수익률 종목,
            }
        """
        # 실제 수익률이 있는 케이스만
        valid = [s for s in scores if s.get("open_return_pct") is not None]

        if not valid:
            return {"message": "수익률 데이터 없음. 상장 후 actual_returns를 입력하세요."}

        all_returns     = [s["open_return_pct"] for s in valid]
        above_60        = [s for s in valid if s["total_score"] >= 60]
        above_80        = [s for s in valid if s["total_score"] >= 80]
        above_60_returns = [s["open_return_pct"] for s in above_60]
        above_80_returns = [s["open_return_pct"] for s in above_80]

        def avg(lst):
            return sum(lst) / len(lst) if lst else None

        def win_rate(lst):
            if not lst:
                return None
            return sum(1 for r in lst if r > 0) / len(lst) * 100

        best  = max(valid, key=lambda s: s["open_return_pct"])
        worst = min(valid, key=lambda s: s["open_return_pct"])

        return {
            "total_cases":          len(valid),
            "scored_above_60":      len(above_60),
            "scored_above_80":      len(above_80),
            "avg_return_all":       round(avg(all_returns) or 0, 1),
            "avg_return_above_60":  round(avg(above_60_returns) or 0, 1),
            "avg_return_above_80":  round(avg(above_80_returns) or 0, 1),
            "win_rate_above_60":    round(win_rate(above_60_returns) or 0, 1),
            "win_rate_above_80":    round(win_rate(above_80_returns) or 0, 1),
            "best_case":  {"corp_name": best["corp_name"],  "return": best["open_return_pct"],  "score": best["total_score"]},
            "worst_case": {"corp_name": worst["corp_name"], "return": worst["open_return_pct"], "score": worst["total_score"]},
        }
