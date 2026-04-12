"""
ml/feature_engineering.py — 피처 엔지니어링 모듈

역할:
  - DB에 저장된 IPO/수요예측/시장 데이터를 ML 학습용 행렬로 변환
  - 파생 변수 생성 (비율, 업종 평균, 교호 변수 등)
  - 결측값 처리 및 스케일링

주요 함수:
  - build_dataset()        : DB에서 전체 학습 데이터셋 로드
  - create_features()      : 원시 데이터 → 피처 DataFrame 변환
  - prepare_training_data(): X(피처), y(타겟) 분리 + 결측 처리
  - get_feature_names()    : 현재 사용 중인 피처명 목록 반환

피처 구성 (총 12개):
  [원본 5개]  기관경쟁률, 확약비율, 유통물량, 공모가위치, 시장모멘텀
  [파생 4개]  확약/유통 비율, 경쟁률 로그, 시장 부호, 섹터 최근 평균
  [시장 3개]  KOSPI 모멘텀, KOSDAQ 변동률, 상장 요일

타겟 변수:
  - 회귀:   open_return_pct  (시초가 수익률 %)
  - 분류:   is_positive      (시초가 수익률 > 0 이면 1)
"""

import logging
import math
from typing import Optional

import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)

# 사용할 피처 컬럼 목록 (모델 학습/예측 시 동일하게 사용)
FEATURE_COLUMNS = [
    # 원본 변수
    "institutional_competition",   # 기관 경쟁률
    "lockup_ratio",                # 의무보유 확약 비율 (%)
    "float_ratio",                 # 유통 가능 물량 비율 (%)
    "offer_price_position",        # 공모가 위치 (0.0 ~ 1.0+)
    "kosdaq_5d_momentum",          # KOSDAQ 5일 모멘텀 (%)
    # 파생 변수
    "lockup_to_float_ratio",       # 확약비율 / 유통비율 (수급 강도)
    "log_competition",             # log(기관경쟁률) — 극단값 완화
    "market_sign",                 # 시장 모멘텀 방향 (+1 / -1)
    "sector_recent_avg_return",    # 동일 업종 최근 6개월 평균 수익률
    # 시장 환경
    "kospi_5d_momentum",           # KOSPI 5일 모멘텀 (%)
    "kosdaq_change_pct",           # KOSDAQ 전일 등락률 (%)
    "listing_weekday",             # 상장 요일 (0=월 ~ 4=금)
]


def build_dataset() -> pd.DataFrame:
    """
    DB에서 학습에 필요한 전체 데이터를 조회해 DataFrame으로 반환합니다.
    actual_returns가 있는 종목만 포함합니다 (실제 수익률 필수).

    Returns:
        원시 데이터 DataFrame (피처 계산 전)
    """
    from db.database import get_score_history

    rows = get_score_history(limit=1000)
    if not rows:
        logger.warning("학습 데이터 없음. DB에 실제 수익률이 기록된 종목이 필요합니다.")
        return pd.DataFrame()

    df = pd.DataFrame(rows)

    # 실제 수익률이 있는 행만 유지
    df = df.dropna(subset=["open_return_pct"])

    if "listing_date" in df.columns:
        df["listing_date"] = pd.to_datetime(df["listing_date"], errors="coerce")

    logger.info("학습 데이터 로드: %d건 (수익률 기록 완료)", len(df))
    return df


def _compute_sector_avg(df: pd.DataFrame, window_months: int = 6) -> pd.Series:
    """
    각 종목의 상장일 기준 직전 N개월 동안 같은 업종에서 상장한
    종목들의 평균 시초가 수익률을 계산합니다.

    샘플이 적은 초기에는 전체 평균으로 대체합니다.

    Args:
        df:             listing_date, sector, open_return_pct 포함 DataFrame
        window_months:  과거 기준 월수

    Returns:
        각 행의 sector_recent_avg_return Series
    """
    if "listing_date" not in df.columns or "sector" not in df.columns:
        return pd.Series(0.0, index=df.index)

    result = []
    global_avg = df["open_return_pct"].mean()

    for idx, row in df.iterrows():
        ldate  = row.get("listing_date")
        sector = row.get("sector")

        if pd.isna(ldate) or not sector:
            result.append(global_avg)
            continue

        cutoff = ldate - pd.DateOffset(months=window_months)
        mask = (
            (df["listing_date"] >= cutoff) &
            (df["listing_date"] < ldate) &
            (df["sector"] == sector) &
            (df["open_return_pct"].notna())
        )
        peers = df.loc[mask, "open_return_pct"]
        result.append(peers.mean() if len(peers) >= 2 else global_avg)

    return pd.Series(result, index=df.index)


def create_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    원시 데이터 DataFrame에서 ML 피처를 계산합니다.

    Args:
        df: build_dataset() 또는 단일 종목 데이터

    Returns:
        FEATURE_COLUMNS 컬럼을 가진 DataFrame
    """
    feat = pd.DataFrame(index=df.index)

    # ── 원본 변수 ────────────────────────────────────────────
    for col in ["institutional_competition", "lockup_ratio",
                "float_ratio", "offer_price_position", "kosdaq_5d_momentum"]:
        feat[col] = pd.to_numeric(df.get(col), errors="coerce")

    # ── 파생 변수 ─────────────────────────────────────────────
    # 확약/유통 비율: 수급 강도 지표. 높을수록 매도 압력 대비 잠금 강도 높음
    feat["lockup_to_float_ratio"] = (
        feat["lockup_ratio"] / feat["float_ratio"].replace(0, np.nan)
    ).fillna(0)

    # 기관 경쟁률 로그 변환: 1000:1과 5000:1의 차이를 선형적으로 처리
    feat["log_competition"] = feat["institutional_competition"].apply(
        lambda x: math.log1p(x) if pd.notna(x) and x > 0 else 0
    )

    # 시장 모멘텀 방향: +1 (상승장) / -1 (하락장)
    feat["market_sign"] = feat["kosdaq_5d_momentum"].apply(
        lambda x: 1.0 if pd.notna(x) and x >= 0 else -1.0
    )

    # 업종 최근 평균 수익률 (배치 계산)
    if "open_return_pct" in df.columns:
        feat["sector_recent_avg_return"] = _compute_sector_avg(df)
    else:
        feat["sector_recent_avg_return"] = 0.0

    # ── 시장 환경 변수 ─────────────────────────────────────────
    feat["kospi_5d_momentum"] = pd.to_numeric(
        df.get("kospi_5d_momentum", 0), errors="coerce"
    ).fillna(0)

    feat["kosdaq_change_pct"] = pd.to_numeric(
        df.get("kosdaq_change_pct", 0), errors="coerce"
    ).fillna(0)

    # 상장 요일 (0=월요일 ~ 4=금요일) — 요일별 수급 패턴 반영
    if "listing_date" in df.columns:
        feat["listing_weekday"] = pd.to_datetime(
            df["listing_date"], errors="coerce"
        ).dt.weekday.fillna(3).astype(int)
    else:
        feat["listing_weekday"] = 3  # 기본값: 목요일

    return feat[FEATURE_COLUMNS]


def prepare_training_data(
    df: Optional[pd.DataFrame] = None,
    target: str = "open_return_pct",
) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """
    학습용 X(피처), y(타겟), dates(상장일) 를 준비합니다.

    결측값 처리:
      - 피처: 중앙값으로 대체 (Imputation)
      - 타겟: 해당 행 제거

    Args:
        df:     이미 로드된 DataFrame (None이면 build_dataset() 호출)
        target: 타겟 컬럼명 ("open_return_pct" 또는 "close_return_pct")

    Returns:
        (X, y, dates) 튜플
        - X:     피처 DataFrame (결측 없음)
        - y:     타겟 Series
        - dates: 상장일 Series (시계열 분할용)
    """
    if df is None:
        df = build_dataset()

    if df.empty:
        raise ValueError("학습 데이터가 없습니다. DB에 수익률 기록 후 재시도하세요.")

    X = create_features(df)
    y = pd.to_numeric(df[target], errors="coerce")

    # 타겟이 없는 행 제거
    valid_mask = y.notna()
    X = X[valid_mask].reset_index(drop=True)
    y = y[valid_mask].reset_index(drop=True)

    # 상장일 (TimeSeriesSplit 기준으로 사용)
    if "listing_date" in df.columns:
        dates = pd.to_datetime(df.loc[valid_mask, "listing_date"]).reset_index(drop=True)
    else:
        dates = pd.Series(pd.date_range("2024-01-01", periods=len(y), freq="W"))

    # 피처 결측값 중앙값 대체
    medians = X.median()
    X = X.fillna(medians)

    logger.info(
        "학습 데이터 준비 완료: %d건, 피처 %d개, 타겟=%s (평균 %.1f%%)",
        len(y), X.shape[1], target, y.mean()
    )
    return X, y, dates


def get_feature_names() -> list[str]:
    """현재 사용 중인 피처명 목록을 반환합니다."""
    return FEATURE_COLUMNS.copy()
