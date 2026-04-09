"""
collectors/market_collector.py — 시장 지수 데이터 수집 모듈

역할:
  - KOSPI / KOSDAQ 일별 지수 데이터 수집 (pykrx 기반)
  - 5거래일 누적 모멘텀 계산 (스코어카드 핵심 입력값)
  - pykrx 장애 시 FinanceDataReader로 자동 폴백

주요 함수:
  - get_index_data()     : 특정 날짜의 지수 데이터 조회
  - get_momentum()       : N거래일 누적 수익률 계산
  - update_market_db()   : 오늘 시장 데이터를 DB에 저장
  - get_market_context() : 스코어링에 필요한 시장 컨텍스트 dict 반환

지수 코드 (pykrx):
  - KOSPI:  "1001"
  - KOSDAQ: "2001"
  - KRX100: "1028"
"""

import logging
from datetime import date, timedelta
from typing import Optional

import pandas as pd

logger = logging.getLogger(__name__)

# pykrx 임포트 (없으면 FinanceDataReader로 대체)
try:
    from pykrx import stock as pykrx_stock
    _USE_PYKRX = True
    logger.debug("pykrx 로드 성공")
except ImportError:
    _USE_PYKRX = False
    logger.warning("pykrx 없음 → FinanceDataReader 사용")

try:
    import FinanceDataReader as fdr
    _USE_FDR = True
    logger.debug("FinanceDataReader 로드 성공")
except ImportError:
    _USE_FDR = False
    logger.warning("FinanceDataReader 없음")

# pykrx 지수 코드
INDEX_CODES = {
    "KOSPI":  "1001",
    "KOSDAQ": "2001",
}

# FinanceDataReader 심볼
FDR_SYMBOLS = {
    "KOSPI":  "KS11",
    "KOSDAQ": "KQ11",
}


class MarketCollector:
    """시장 지수 데이터 수집 및 가공 클래스."""

    def get_ohlcv(
        self,
        market: str = "KOSDAQ",
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        n_days: int = 10,
    ) -> pd.DataFrame:
        """
        지수 OHLCV(시가/고가/저가/종가/거래량)를 DataFrame으로 반환합니다.

        Args:
            market:     "KOSPI" 또는 "KOSDAQ"
            start_date: 시작일 (None이면 end_date 기준 n_days 이전)
            end_date:   종료일 (None이면 오늘)
            n_days:     start_date 미지정 시 사용할 기간

        Returns:
            columns: [시가, 고가, 저가, 종가, 거래량] 인덱스: DatetimeIndex
        """
        if end_date is None:
            end_date = date.today()
        if start_date is None:
            start_date = end_date - timedelta(days=n_days * 2)  # 거래일 기준으로 여유롭게

        start_str = start_date.strftime("%Y%m%d")
        end_str   = end_date.strftime("%Y%m%d")

        df = pd.DataFrame()

        # pykrx 우선 시도
        if _USE_PYKRX:
            try:
                code = INDEX_CODES[market]
                df = pykrx_stock.get_index_ohlcv(start_str, end_str, code)
                df.index = pd.to_datetime(df.index)
                logger.debug("pykrx 데이터 수집: %s, %d행", market, len(df))
            except Exception as e:
                logger.warning("pykrx 실패: %s → FDR 시도", e)
                df = pd.DataFrame()

        # pykrx 실패 시 FinanceDataReader 폴백
        if df.empty and _USE_FDR:
            try:
                symbol = FDR_SYMBOLS[market]
                df = fdr.DataReader(symbol, start_str, end_str)
                df.index = pd.to_datetime(df.index)
                # 컬럼명 통일 (FDR은 Open/High/Low/Close/Volume)
                df = df.rename(columns={
                    "Open": "시가", "High": "고가",
                    "Low": "저가", "Close": "종가", "Volume": "거래량"
                })
                logger.debug("FDR 데이터 수집: %s, %d행", market, len(df))
            except Exception as e:
                logger.error("FDR 실패: %s", e)

        if df.empty:
            logger.error("시장 데이터 수집 실패: %s", market)

        return df

    def get_latest_close(self, market: str = "KOSDAQ") -> Optional[float]:
        """가장 최근 거래일의 종가를 반환합니다."""
        df = self.get_ohlcv(market=market, n_days=5)
        if df.empty:
            return None
        close_col = "종가" if "종가" in df.columns else "Close"
        return float(df[close_col].iloc[-1])

    def get_momentum(self, market: str = "KOSDAQ", n_days: int = 5) -> Optional[float]:
        """
        최근 N거래일 누적 수익률(모멘텀)을 계산합니다.

        예: 5거래일 모멘텀 = (오늘 종가 / 5거래일 전 종가 - 1) * 100

        Args:
            market: "KOSPI" 또는 "KOSDAQ"
            n_days: 기준 거래일 수 (기본 5)

        Returns:
            모멘텀 (%) 또는 None (데이터 없음)
        """
        # n_days + 여유분만큼의 데이터 수집
        df = self.get_ohlcv(market=market, n_days=n_days + 5)
        if df.empty or len(df) < n_days + 1:
            logger.warning("모멘텀 계산 데이터 부족: %s, %d행", market, len(df))
            return None

        close_col = "종가" if "종가" in df.columns else "Close"
        closes = df[close_col].dropna()

        # 가장 최근 N 거래일 기준
        current_close = closes.iloc[-1]
        base_close    = closes.iloc[-(n_days + 1)]
        momentum = (current_close / base_close - 1) * 100

        logger.debug(
            "%s %d일 모멘텀: %.2f%% (현재 %.0f / 기준 %.0f)",
            market, n_days, momentum, current_close, base_close
        )
        return round(momentum, 2)

    def get_daily_change(self, market: str = "KOSDAQ") -> Optional[float]:
        """전일 대비 등락률(%)을 반환합니다."""
        df = self.get_ohlcv(market=market, n_days=3)
        if df.empty or len(df) < 2:
            return None

        close_col = "종가" if "종가" in df.columns else "Close"
        closes = df[close_col].dropna()
        change = (closes.iloc[-1] / closes.iloc[-2] - 1) * 100
        return round(change, 2)

    def get_market_context(self) -> dict:
        """
        스코어카드 계산에 필요한 시장 컨텍스트를 dict로 반환합니다.

        Returns:
            {
                "date":                  오늘 날짜 (str),
                "kospi_close":           KOSPI 종가,
                "kosdaq_close":          KOSDAQ 종가,
                "kospi_change_pct":      KOSPI 전일 대비 등락률,
                "kosdaq_change_pct":     KOSDAQ 전일 대비 등락률,
                "kospi_5d_momentum":     KOSPI 5일 모멘텀,
                "kosdaq_5d_momentum":    KOSDAQ 5일 모멘텀,
            }
        """
        context = {
            "date":               date.today().isoformat(),
            "kospi_close":        self.get_latest_close("KOSPI"),
            "kosdaq_close":       self.get_latest_close("KOSDAQ"),
            "kospi_change_pct":   self.get_daily_change("KOSPI"),
            "kosdaq_change_pct":  self.get_daily_change("KOSDAQ"),
            "kospi_5d_momentum":  self.get_momentum("KOSPI",  n_days=5),
            "kosdaq_5d_momentum": self.get_momentum("KOSDAQ", n_days=5),
        }
        logger.info(
            "시장 컨텍스트: KOSDAQ %.0f (%.2f%%), 5일 모멘텀 %.2f%%",
            context["kosdaq_close"] or 0,
            context["kosdaq_change_pct"] or 0,
            context["kosdaq_5d_momentum"] or 0,
        )
        return context

    def update_market_db(self) -> dict:
        """
        오늘의 시장 데이터를 수집하고 DB에 저장합니다.
        main.py의 daily_check()에서 매일 1회 호출합니다.

        Returns:
            저장된 시장 데이터 dict
        """
        from db.database import save_market_data  # 순환 import 방지

        context = self.get_market_context()
        save_market_data(context)
        return context
