"""
main.py — IPO 스코어카드 메인 실행 진입점

역할:
  - 모든 모듈을 오케스트레이션
  - CLI 인터페이스: 명령어 기반으로 각 기능 실행
  - 스케줄러: 매일 18시 자동 daily_check 실행

사용법:
  [Phase 1~2]
  python main.py check              # 오늘 신규 IPO 감지 + 시장 데이터 갱신
  python main.py score <회사명>      # 특정 종목 스코어 즉시 계산
  python main.py backtest           # 과거 데이터 전략 성과 분석
  python main.py history            # 스코어 이력 출력
  python main.py record <회사명> <시초가> <종가>  # 상장 결과 수동 기록
  python main.py run                # 스케줄러 실행 (백그라운드 운영)

  [Phase 3 — ML]
  python main.py ml-train           # ML 모델 학습 (수익률 30건+ 필요)
  python main.py ml-predict <회사명> # ML + 스코어카드 통합 예측
  python main.py ml-status          # 모델 상태 및 성능 확인
  python main.py ml-optimize        # 스코어카드 배점 최적화 분석
  python main.py ml-apply-weights   # 최적화된 배점을 config.py에 적용

실행 흐름 (daily_check):
  1. 시장 데이터 갱신 (KOSPI/KOSDAQ)
  2. DART 신규 증권신고서 감지
  3. 신규 종목 발견 시 DB 저장 + 텔레그램 알림
  4. 정정 신고서 감지 (수요예측 결과 포함) → 스코어 계산
  5. 향후 7일 상장 예정 종목 일일 요약 발송
"""

import argparse
import logging
import sys
import time

import schedule

import config
from config import validate_config
from db.database import (
    init_db,
    save_ipo,
    save_demand_forecast,
    get_upcoming_ipos,
    get_score_history,
    get_ipo_by_corp_code,
    save_actual_return,
    save_score,
)
from collectors.dart_collector import DARTCollector
from collectors.market_collector import MarketCollector
from collectors.ipo_parser import IPOParser
from scoring.scorecard import ScorecardEngine
from notifier.telegram_bot import TelegramNotifier

logger = logging.getLogger(__name__)


# ── 전역 인스턴스 (모듈 재사용) ─────────────────────────────
_market    = MarketCollector()
_parser    = IPOParser()
_scorer    = ScorecardEngine()
_notifier  = TelegramNotifier()


def _get_dart() -> DARTCollector:
    """DART 클라이언트를 생성합니다. API 키 없으면 명확한 에러 메시지."""
    if not config.DART_API_KEY:
        print("\n[오류] DART_API_KEY가 설정되지 않았습니다.")
        print("  1. https://opendart.fss.or.kr 에서 무료 API 키 발급")
        print("  2. .env 파일에 DART_API_KEY=발급받은키 추가\n")
        sys.exit(1)
    return DARTCollector()


def _process_ipo_filing(dart: DARTCollector, filing: dict) -> dict | None:
    """
    단일 공시를 처리합니다: 문서 다운로드 → 파싱 → DB 저장.

    Args:
        dart:   DARTCollector 인스턴스
        filing: 공시 정보 dict (rcept_no, corp_code, corp_name 포함)

    Returns:
        저장된 ipo_id를 포함한 IPO 데이터 dict, 실패 시 None
    """
    corp_code = filing["corp_code"]
    corp_name = filing["corp_name"]
    rcept_no  = filing["rcept_no"]

    logger.info("처리 중: %s (%s)", corp_name, rcept_no)

    # 기업 정보 조회 (업종 등)
    corp_info = dart.get_corp_info(corp_code)
    sector = corp_info.get("induty_code") if corp_info else None

    # IPO 기본 정보 저장
    ipo_data = {
        "corp_code": corp_code,
        "corp_name": corp_name,
        "rcept_no":  rcept_no,
        "market":    "KOSDAQ",  # 문서 파싱으로 보완 필요
        "sector":    sector,
    }
    ipo_id = save_ipo(ipo_data)

    # 문서 다운로드 및 파싱
    html_files = dart.download_document(rcept_no)
    if not html_files:
        logger.warning("%s 문서 다운로드 실패", corp_name)
        return None

    parsed = _parser.parse_full_document(html_files)

    # 수요예측 데이터가 있으면 저장
    forecast_data = {
        "institutional_competition": parsed.get("institutional_competition"),
        "lockup_ratio":              parsed.get("lockup_ratio"),
        "lockup_shares":             parsed.get("lockup_shares"),
        "general_competition":       parsed.get("general_competition"),
        "subscription_amount":       parsed.get("subscription_amount"),
        "float_shares":              parsed.get("float_shares"),
        "float_ratio":               parsed.get("float_ratio"),
        "offer_price_position":      parsed.get("offer_price_position"),
    }

    has_forecast = any(v is not None for v in forecast_data.values())
    if has_forecast:
        save_demand_forecast(ipo_id, forecast_data)
        logger.info("%s 수요예측 데이터 저장 완료", corp_name)

    # 공모가 정보 갱신
    price_update = {}
    if parsed.get("offer_price"):
        price_update["offer_price"] = int(parsed["offer_price"])
    if parsed.get("offer_price_band_low"):
        price_update["offer_price_band_low"] = int(parsed["offer_price_band_low"])
    if parsed.get("offer_price_band_high"):
        price_update["offer_price_band_high"] = int(parsed["offer_price_band_high"])
    if price_update:
        save_ipo({"corp_code": corp_code, "corp_name": corp_name,
                  "market": "KOSDAQ", **price_update})

    return {**ipo_data, "id": ipo_id, **forecast_data}


def daily_check() -> None:
    """
    매일 18시에 실행되는 핵심 루틴.

    1. 시장 데이터 갱신
    2. 신규 증권신고서 감지
    3. 정정 신고서에서 수요예측 결과 수집
    4. 스코어 계산 및 텔레그램 발송
    5. 일일 요약 발송
    """
    logger.info("=== daily_check 시작 ===")

    # 1. 시장 데이터 갱신
    market_ctx = _market.update_market_db()
    logger.info("시장 갱신 완료: KOSDAQ %.0f (5일 모멘텀 %.2f%%)",
                market_ctx.get("kosdaq_close") or 0,
                market_ctx.get("kosdaq_5d_momentum") or 0)

    dart = _get_dart()

    # 2. 신규 증권신고서 탐지 (최근 2일)
    new_filings = dart.get_ipo_filings(days_back=2)
    for filing in new_filings:
        existing = get_ipo_by_corp_code(filing["corp_code"])
        if not existing:
            _notifier.send_new_ipo_alert(filing)
            _process_ipo_filing(dart, filing)

    # 3. 정정 신고서 탐지 (수요예측 결과 포함 여부 확인)
    amended_filings = dart.get_ipo_filings(days_back=7)
    # 정정 신고서는 report_nm에 "정정" 포함
    amendments = [f for f in amended_filings if "정정" in f.get("report_nm", "")]

    for filing in amendments:
        ipo = get_ipo_by_corp_code(filing["corp_code"])
        if ipo and ipo.get("status") == "pending":
            # 수요예측 결과가 아직 없는 경우 재파싱
            result = _process_ipo_filing(dart, filing)
            if result and result.get("institutional_competition"):
                # 수요예측 데이터가 새로 수집된 경우 스코어 계산
                cmd_score(result["corp_name"])

    # 4. 일일 요약 발송
    upcoming = get_upcoming_ipos(days=7)
    _notifier.send_daily_summary(upcoming, market_ctx)

    logger.info("=== daily_check 완료 ===")


def cmd_check(_args=None) -> None:
    """CLI: check 명령 핸들러."""
    print("daily_check 실행 중...")
    daily_check()
    print("완료")


def cmd_score(corp_name_query: str) -> None:
    """
    CLI: score 명령 핸들러.
    회사명으로 DB를 검색해 스코어를 계산하고 출력합니다.

    Args:
        corp_name_query: 검색할 회사명 (부분 일치)
    """
    from db.database import _get_conn  # 내부 검색용

    # DB에서 회사명으로 검색
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM ipos WHERE corp_name LIKE ?",
            (f"%{corp_name_query}%",)
        ).fetchall()

    if not rows:
        print(f"'{corp_name_query}' 에 해당하는 종목이 DB에 없습니다.")
        print("  tip: 먼저 'python main.py check' 를 실행해 데이터를 수집하세요.")
        return

    if len(rows) > 1:
        print(f"{len(rows)}개 종목이 검색되었습니다:")
        for row in rows:
            print(f"  - {dict(row)['corp_name']} ({dict(row)['market']})")
        print("더 구체적인 이름으로 검색하세요.")
        return

    ipo_data = dict(rows[0])
    ipo_id   = ipo_data["id"]

    # 수요예측 데이터 조회
    with _get_conn() as conn:
        df_row = conn.execute(
            "SELECT * FROM demand_forecast WHERE ipo_id = ?", (ipo_id,)
        ).fetchone()

    if df_row:
        ipo_data.update(dict(df_row))

    # 시장 컨텍스트
    market_ctx = _market.get_market_context()

    # 스코어 계산
    score_result = _scorer.calculate_score(ipo_data, market_ctx)

    # DB 저장
    save_score(ipo_id, score_result)

    # 리포트 출력
    report = _scorer.generate_report(ipo_data["corp_name"], score_result, ipo_data)
    print(report)

    # 텔레그램 발송
    _notifier.send_score_report(
        report,
        ipo_data["corp_name"],
        score_result["total_score"],
        score_result["decision"],
    )


def cmd_backtest(_args=None) -> None:
    """CLI: backtest 명령 핸들러. 과거 데이터 전략 성과 출력."""
    scores = get_score_history(limit=500)

    if not scores:
        print("스코어 이력이 없습니다. 먼저 데이터를 수집하세요.")
        return

    result = _scorer.run_backtest(scores)

    if "message" in result:
        print(result["message"])
        return

    print("\n" + "=" * 44)
    print("  IPO 스코어카드 백테스트 결과")
    print("=" * 44)
    print(f"  전체 분석 종목: {result['total_cases']}개")
    print(f"  60점 이상 종목: {result['scored_above_60']}개")
    print(f"  80점 이상 종목: {result['scored_above_80']}개")
    print("-" * 44)
    print(f"  전체 평균 수익률:       {result['avg_return_all']:+.1f}%")
    print(f"  60점+ 참여 시 수익률:   {result['avg_return_above_60']:+.1f}%")
    print(f"  80점+ 참여 시 수익률:   {result['avg_return_above_80']:+.1f}%")
    print(f"  60점+ 승률 (시초가+):  {result['win_rate_above_60']:.1f}%")
    print(f"  80점+ 승률 (시초가+):  {result['win_rate_above_80']:.1f}%")
    print("-" * 44)
    best  = result["best_case"]
    worst = result["worst_case"]
    print(f"  최고: {best['corp_name']} ({best['return']:+.1f}%, {best['score']:.0f}점)")
    print(f"  최저: {worst['corp_name']} ({worst['return']:+.1f}%, {worst['score']:.0f}점)")
    print("=" * 44 + "\n")


def cmd_history(_args=None) -> None:
    """CLI: history 명령 핸들러. 최근 30개 스코어 이력 출력."""
    scores = get_score_history(limit=30)

    if not scores:
        print("스코어 이력 없음")
        return

    print(f"\n{'종목명':<16} {'시장':<8} {'상장일':<12} {'총점':>6} {'판단':<20} {'실제수익률':>10}")
    print("-" * 80)
    for s in scores:
        corp   = (s.get("corp_name") or "")[:15]
        market = (s.get("market") or "")[:7]
        ldate  = (s.get("listing_date") or "-")[:10]
        score  = s.get("total_score") or 0
        dec    = (s.get("decision") or "")[:18]
        ret    = s.get("open_return_pct")
        ret_str = f"{ret:+.1f}%" if ret is not None else "-"
        print(f"{corp:<16} {market:<8} {ldate:<12} {score:>6.1f} {dec:<20} {ret_str:>10}")
    print()


def cmd_record(corp_name: str, open_price: int, close_price: int) -> None:
    """
    CLI: record 명령 핸들러. 상장 결과를 수동으로 DB에 기록합니다.

    Args:
        corp_name:   종목명
        open_price:  시초가 (원)
        close_price: 종가 (원)
    """
    from db.database import _get_conn
    from datetime import date as _date

    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM ipos WHERE corp_name LIKE ?",
            (f"%{corp_name}%",)
        ).fetchone()

    if not row:
        print(f"'{corp_name}' 종목을 찾을 수 없습니다.")
        return

    ipo = dict(row)
    save_actual_return(ipo["id"], {
        "listing_date": ipo.get("listing_date") or _date.today().isoformat(),
        "open_price":   open_price,
        "close_price":  close_price,
    })

    offer_price = ipo.get("offer_price")
    if offer_price:
        open_ret  = (open_price  / offer_price - 1) * 100
        close_ret = (close_price / offer_price - 1) * 100
        print(f"{ipo['corp_name']} 결과 기록 완료:")
        print(f"  시초가: {open_price:,}원  ({open_ret:+.1f}%)")
        print(f"  종가:   {close_price:,}원  ({close_ret:+.1f}%)")

        _notifier.send_listing_result(
            ipo["corp_name"], offer_price, open_price, close_price
        )
    else:
        print("공모가 정보가 없어 수익률을 계산할 수 없습니다.")


def cmd_run(_args=None) -> None:
    """
    CLI: run 명령 핸들러. 스케줄러를 시작합니다.
    매일 18:00에 daily_check를 자동 실행합니다.
    GitHub Actions를 사용하면 이 명령은 불필요합니다.
    """
    print("스케줄러 시작 (매일 18:00 자동 실행)")
    print("종료: Ctrl+C")

    schedule.every().day.at("18:00").do(daily_check)

    # 시작 시 즉시 1회 실행 (초기 데이터 수집)
    daily_check()

    while True:
        schedule.run_pending()
        time.sleep(60)


# ── Phase 3: ML 명령어 ───────────────────────────────────────

def cmd_ml_train(_args=None) -> None:
    """
    CLI: ml-train 명령 핸들러.
    실제 수익률 데이터를 이용해 ML 모델을 학습합니다.
    최소 30건의 actual_returns 기록이 필요합니다.
    """
    from ml.model import IPOMLModel
    from ml.feature_engineering import prepare_training_data

    print("ML 모델 학습을 시작합니다...")
    try:
        X, y, dates = prepare_training_data()
        model = IPOMLModel()
        meta = model.train(X, y, dates)

        print("\n" + "=" * 44)
        print("  ML 모델 학습 완료")
        print("=" * 44)
        print(f"  학습 데이터:   {meta['n_samples']}건")
        print(f"  교차검증 R²:   {meta['reg_r2']:.3f}  (0.3+ 권장)")
        print(f"  예측 오차:     ±{meta['reg_mae']:.1f}%  (MAE)")
        print(f"  분류 정확도:   {meta['clf_accuracy']:.1%}")
        print("=" * 44)

        # R² 낮으면 경고
        if meta["reg_r2"] < 0.1:
            print("\n[경고] R²가 매우 낮습니다. 데이터를 더 축적한 후 재학습을 권장합니다.")
        elif meta["reg_r2"] < 0.3:
            print("\n[참고] R²가 다소 낮습니다. 참고용으로만 사용하세요.")
        else:
            print("\n[양호] 모델이 충분한 설명력을 가집니다.")

        # 텔레그램 알림
        _notifier.send_message(
            f"[ML 모델 학습 완료]\n"
            f"학습 데이터: {meta['n_samples']}건\n"
            f"R²: {meta['reg_r2']:.3f} | MAE: {meta['reg_mae']:.1f}% | "
            f"분류 정확도: {meta['clf_accuracy']:.1%}"
        )

    except ValueError as e:
        print(f"\n[오류] {e}")
        print("  tip: python main.py record 명령으로 상장 결과를 먼저 입력하세요.")


def cmd_ml_predict(corp_name: str) -> None:
    """
    CLI: ml-predict 명령 핸들러.
    스코어카드 + ML 모델 통합 예측을 출력합니다.

    Args:
        corp_name: 종목명 (부분 일치)
    """
    from db.database import _get_conn
    from ml.model import IPOMLModel
    from ml.shap_analysis import SHAPAnalyzer

    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT i.*, d.* FROM ipos i "
            "LEFT JOIN demand_forecast d ON d.ipo_id = i.id "
            "WHERE i.corp_name LIKE ?",
            (f"%{corp_name}%",)
        ).fetchall()

    if not rows:
        print(f"'{corp_name}' 종목을 찾을 수 없습니다.")
        return

    ipo_data   = dict(rows[0])
    market_ctx = _market.get_market_context()

    # 스코어카드 결과
    score_result = _scorer.calculate_score(ipo_data, market_ctx)
    report = _scorer.generate_report(ipo_data["corp_name"], score_result, ipo_data)
    print(report)

    # ML 예측
    model      = IPOMLModel()
    ml_result  = model.predict(ipo_data, market_ctx)
    shap_analyzer = SHAPAnalyzer(model)

    print("\n" + "=" * 44)
    print("  ML 예측 결과")
    print("=" * 44)
    print(f"  예측 시초가 수익률: {ml_result['predicted_return']:+.1f}%"
          if ml_result["predicted_return"] is not None else "  예측 불가 (모델 미학습)")
    print(f"  양수 수익률 확률:   {ml_result['positive_probability']:.0%}"
          if ml_result["positive_probability"] is not None else "")
    print(f"  ML 판단:            {ml_result['ml_decision']}")
    print(f"  신뢰도:             {ml_result['confidence']}")
    print(f"  모델 기준일:        {ml_result['model_version'] or '-'}")
    print("=" * 44)

    # SHAP 근거 설명
    if model.is_trained:
        explanation = shap_analyzer.explain_single(ipo_data, market_ctx)
        print(f"\n{explanation}")

    # 스코어카드 vs ML 종합 판단
    if ml_result["predicted_return"] is not None:
        scorecard_score = score_result["total_score"]
        ml_prob = ml_result["positive_probability"] or 0

        print("\n[종합 판단]")
        if scorecard_score >= 60 and ml_prob >= 0.60:
            print("  스코어카드 + ML 모두 긍정적 → 참여 권장")
        elif scorecard_score >= 60 and ml_prob < 0.45:
            print("  스코어카드는 긍정, ML은 부정 → 소액 균등만 권장")
        elif scorecard_score < 60 and ml_prob >= 0.65:
            print("  스코어카드는 부정, ML은 긍정 → 신중히 검토")
        else:
            print("  스코어카드 + ML 모두 부정적 → 패스 권장")


def cmd_ml_status(_args=None) -> None:
    """CLI: ml-status 명령 핸들러. 모델 학습 상태와 성능을 출력합니다."""
    from ml.model import IPOMLModel
    model = IPOMLModel()
    print("\n" + "=" * 44)
    print("  ML 모델 상태")
    print("=" * 44)
    print(model.get_status())
    print("=" * 44 + "\n")


def cmd_ml_optimize(_args=None) -> None:
    """CLI: ml-optimize 명령 핸들러. 스코어카드 배점 최적화를 분석합니다."""
    from ml.weight_optimizer import WeightOptimizer
    optimizer = WeightOptimizer()
    report = optimizer.suggest_update()
    print(report)

    # 텔레그램으로 최적화 리포트 발송
    _notifier.send_message(f"[배점 최적화 분석]\n{report}")


def cmd_ml_apply_weights(_args=None) -> None:
    """
    CLI: ml-apply-weights 명령 핸들러.
    최적화된 배점을 config.py에 실제 적용합니다.
    적용 전 반드시 ml-optimize 결과를 확인하세요.
    """
    from ml.weight_optimizer import WeightOptimizer
    optimizer = WeightOptimizer()

    print("배점 최적화 계산 중...")
    try:
        result = optimizer.optimize()
        optimized = result["optimized_weights"]
        comparison = optimizer.compare_with_current(optimized)

        print("\n현재 배점 vs 최적 배점:")
        print(comparison.to_string(index=False))

        confirm = input("\n이 배점으로 config.py를 수정하시겠습니까? (yes/no): ").strip().lower()
        if confirm == "yes":
            optimizer.apply_suggested(optimized)
            print("완료. 다음 스코어 계산부터 새 배점이 적용됩니다.")
        else:
            print("취소되었습니다.")

    except Exception as e:
        print(f"[오류] {e}")


def main() -> None:
    """CLI 인터페이스를 정의하고 명령을 디스패치합니다."""
    # 설정 검증
    warnings = validate_config()
    for w in warnings:
        logger.warning(w)

    # DB 초기화
    init_db()

    parser = argparse.ArgumentParser(
        prog="python main.py",
        description="IPO 스코어카드 — 개인투자자용 공모주 판단 보조 도구",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
명령어 예시:
  python main.py check                          # 오늘 신규 IPO 감지
  python main.py score "에이비씨"               # 특정 종목 스코어 계산
  python main.py record "에이비씨" 25000 23000  # 상장 결과 기록
  python main.py backtest                       # 전략 성과 분석
  python main.py history                        # 스코어 이력 보기
  python main.py run                            # 자동 스케줄러 실행
  python main.py ml-train                       # ML 모델 학습
  python main.py ml-predict "에이비씨"          # ML + 스코어카드 통합 예측
  python main.py ml-status                      # 모델 상태 확인
  python main.py ml-optimize                    # 배점 최적화 분석
  python main.py ml-apply-weights               # 배점 config.py에 적용
        """,
    )
    subparsers = parser.add_subparsers(dest="command", help="실행할 명령")

    subparsers.add_parser("check",            help="신규 IPO 감지 및 시장 데이터 갱신")
    subparsers.add_parser("backtest",         help="과거 데이터 전략 성과 분석")
    subparsers.add_parser("history",          help="스코어 이력 출력")
    subparsers.add_parser("run",              help="자동 스케줄러 시작 (매일 18:00)")
    subparsers.add_parser("ml-train",         help="ML 모델 학습 (수익률 30건+ 필요)")
    subparsers.add_parser("ml-status",        help="ML 모델 상태 확인")
    subparsers.add_parser("ml-optimize",      help="스코어카드 배점 최적화 분석")
    subparsers.add_parser("ml-apply-weights", help="최적화된 배점을 config.py에 적용")

    score_p = subparsers.add_parser("score", help="특정 종목 스코어 즉시 계산")
    score_p.add_argument("corp_name", help="회사명 (부분 일치 검색)")

    record_p = subparsers.add_parser("record", help="상장 결과 수동 기록")
    record_p.add_argument("corp_name",   help="회사명")
    record_p.add_argument("open_price",  type=int, help="시초가 (원)")
    record_p.add_argument("close_price", type=int, help="종가 (원)")

    ml_predict_p = subparsers.add_parser("ml-predict", help="ML + 스코어카드 통합 예측")
    ml_predict_p.add_argument("corp_name", help="회사명 (부분 일치)")

    args = parser.parse_args()

    dispatch = {
        "check":            cmd_check,
        "backtest":         cmd_backtest,
        "history":          cmd_history,
        "run":              cmd_run,
        "ml-train":         cmd_ml_train,
        "ml-status":        cmd_ml_status,
        "ml-optimize":      cmd_ml_optimize,
        "ml-apply-weights": cmd_ml_apply_weights,
    }

    if args.command in dispatch:
        dispatch[args.command](args)
    elif args.command == "score":
        cmd_score(args.corp_name)
    elif args.command == "record":
        cmd_record(args.corp_name, args.open_price, args.close_price)
    elif args.command == "ml-predict":
        cmd_ml_predict(args.corp_name)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
