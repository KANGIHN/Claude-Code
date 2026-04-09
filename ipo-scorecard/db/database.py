"""
db/database.py — SQLite 데이터베이스 CRUD 모듈

역할:
  - DB 초기화 (schema.sql 실행)
  - 모든 테이블에 대한 삽입/조회/수정 함수 제공
  - 상위 모듈은 이 모듈만 import해서 DB 작업 수행

주요 함수:
  - init_db()              : 최초 1회 테이블 생성
  - save_ipo()             : 공모주 기본 정보 저장/갱신
  - save_demand_forecast() : 수요예측 결과 저장/갱신
  - save_market_data()     : 일별 시장 지수 저장
  - save_score()           : 스코어카드 결과 저장
  - save_actual_return()   : 상장 후 실제 수익률 기록
  - get_upcoming_ipos()    : 향후 N일 내 상장 예정 종목 조회
  - get_score_history()    : 전체 스코어 이력 (백테스트용)
  - get_latest_market()    : 가장 최근 시장 데이터 조회
"""

import sqlite3
import logging
from pathlib import Path
from datetime import date, datetime
from typing import Optional

from config import DB_PATH

logger = logging.getLogger(__name__)


def _get_conn() -> sqlite3.Connection:
    """DB 연결 반환. Row를 dict처럼 접근할 수 있도록 row_factory 설정."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """
    DB를 초기화합니다. 테이블이 없으면 schema.sql을 실행해 생성합니다.
    서버 시작 시 1회 호출하면 됩니다.
    """
    schema_path = Path(__file__).parent / "schema.sql"
    with open(schema_path, "r", encoding="utf-8") as f:
        schema_sql = f.read()

    with _get_conn() as conn:
        conn.executescript(schema_sql)
    logger.info("DB 초기화 완료: %s", DB_PATH)


# ── IPO 기본 정보 ────────────────────────────────────────────

def save_ipo(data: dict) -> int:
    """
    공모주 기본 정보를 저장합니다. corp_code 기준으로 중복 시 갱신(UPSERT).

    Args:
        data: ipos 테이블 컬럼명을 키로 갖는 dict
              필수: corp_code, corp_name, market

    Returns:
        저장된 레코드의 id (int)
    """
    sql = """
        INSERT INTO ipos (
            corp_code, corp_name, rcept_no, market, sector,
            listing_date, subscription_start, subscription_end,
            offer_price, offer_price_band_low, offer_price_band_high,
            total_ipo_shares, total_listing_shares, lead_manager, status, updated_at
        ) VALUES (
            :corp_code, :corp_name, :rcept_no, :market, :sector,
            :listing_date, :subscription_start, :subscription_end,
            :offer_price, :offer_price_band_low, :offer_price_band_high,
            :total_ipo_shares, :total_listing_shares, :lead_manager,
            :status, CURRENT_TIMESTAMP
        )
        ON CONFLICT(corp_code) DO UPDATE SET
            corp_name             = excluded.corp_name,
            rcept_no              = COALESCE(excluded.rcept_no, rcept_no),
            listing_date          = COALESCE(excluded.listing_date, listing_date),
            subscription_start    = COALESCE(excluded.subscription_start, subscription_start),
            subscription_end      = COALESCE(excluded.subscription_end, subscription_end),
            offer_price           = COALESCE(excluded.offer_price, offer_price),
            offer_price_band_low  = COALESCE(excluded.offer_price_band_low, offer_price_band_low),
            offer_price_band_high = COALESCE(excluded.offer_price_band_high, offer_price_band_high),
            total_ipo_shares      = COALESCE(excluded.total_ipo_shares, total_ipo_shares),
            total_listing_shares  = COALESCE(excluded.total_listing_shares, total_listing_shares),
            lead_manager          = COALESCE(excluded.lead_manager, lead_manager),
            status                = COALESCE(excluded.status, status),
            updated_at            = CURRENT_TIMESTAMP
    """
    defaults = {
        "rcept_no": None, "sector": None,
        "listing_date": None, "subscription_start": None, "subscription_end": None,
        "offer_price": None, "offer_price_band_low": None, "offer_price_band_high": None,
        "total_ipo_shares": None, "total_listing_shares": None,
        "lead_manager": None, "status": "pending",
    }
    row = {**defaults, **data}
    with _get_conn() as conn:
        cursor = conn.execute(sql, row)
        ipo_id = cursor.lastrowid
    logger.debug("IPO 저장: %s (id=%s)", data.get("corp_name"), ipo_id)
    return ipo_id


def get_ipo_by_corp_code(corp_code: str) -> Optional[dict]:
    """corp_code로 IPO 정보를 조회합니다."""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM ipos WHERE corp_code = ?", (corp_code,)
        ).fetchone()
    return dict(row) if row else None


def get_upcoming_ipos(days: int = 7) -> list[dict]:
    """
    향후 N일 이내 상장 예정인 공모주 목록을 반환합니다.
    status가 'pending' 또는 'scored'인 항목만 포함.

    Args:
        days: 기준 일수 (기본 7일)

    Returns:
        IPO 정보 dict 리스트 (listing_date 오름차순)
    """
    sql = """
        SELECT i.*, d.institutional_competition, d.lockup_ratio,
               d.float_ratio, d.offer_price_position
        FROM ipos i
        LEFT JOIN demand_forecast d ON d.ipo_id = i.id
        WHERE i.listing_date BETWEEN date('now') AND date('now', ? || ' days')
          AND i.status IN ('pending', 'scored')
        ORDER BY i.listing_date ASC
    """
    with _get_conn() as conn:
        rows = conn.execute(sql, (days,)).fetchall()
    return [dict(r) for r in rows]


# ── 수요예측 결과 ────────────────────────────────────────────

def save_demand_forecast(ipo_id: int, data: dict) -> None:
    """
    수요예측 결과를 저장합니다. ipo_id 기준으로 중복 시 갱신.

    Args:
        ipo_id: ipos 테이블의 id
        data:   demand_forecast 컬럼명을 키로 갖는 dict
    """
    sql = """
        INSERT INTO demand_forecast (
            ipo_id, institutional_competition, lockup_ratio, lockup_shares,
            general_competition, subscription_amount,
            float_shares, float_ratio, offer_price_position, updated_at
        ) VALUES (
            :ipo_id, :institutional_competition, :lockup_ratio, :lockup_shares,
            :general_competition, :subscription_amount,
            :float_shares, :float_ratio, :offer_price_position, CURRENT_TIMESTAMP
        )
        ON CONFLICT(ipo_id) DO UPDATE SET
            institutional_competition = COALESCE(excluded.institutional_competition, institutional_competition),
            lockup_ratio              = COALESCE(excluded.lockup_ratio, lockup_ratio),
            lockup_shares             = COALESCE(excluded.lockup_shares, lockup_shares),
            general_competition       = COALESCE(excluded.general_competition, general_competition),
            subscription_amount       = COALESCE(excluded.subscription_amount, subscription_amount),
            float_shares              = COALESCE(excluded.float_shares, float_shares),
            float_ratio               = COALESCE(excluded.float_ratio, float_ratio),
            offer_price_position      = COALESCE(excluded.offer_price_position, offer_price_position),
            updated_at                = CURRENT_TIMESTAMP
    """
    # demand_forecast는 ipo_id를 UNIQUE로 강제하기 위해 인덱스 추가가 필요할 수 있음
    # schema.sql에 UNIQUE(ipo_id) 추가 또는 INSERT OR REPLACE 사용
    defaults = {
        "lockup_shares": None, "general_competition": None,
        "subscription_amount": None, "float_shares": None,
    }
    row = {"ipo_id": ipo_id, **defaults, **data}
    with _get_conn() as conn:
        conn.execute(sql, row)
    logger.debug("수요예측 결과 저장: ipo_id=%s", ipo_id)


# ── 시장 데이터 ──────────────────────────────────────────────

def save_market_data(data: dict) -> None:
    """
    일별 시장 지수 데이터를 저장합니다. 날짜 중복 시 갱신.

    Args:
        data: date, kospi_close, kosdaq_close, kospi_change_pct,
              kosdaq_change_pct, kospi_5d_momentum, kosdaq_5d_momentum 포함 dict
    """
    sql = """
        INSERT INTO market_data (
            date, kospi_close, kosdaq_close,
            kospi_change_pct, kosdaq_change_pct,
            kospi_5d_momentum, kosdaq_5d_momentum
        ) VALUES (
            :date, :kospi_close, :kosdaq_close,
            :kospi_change_pct, :kosdaq_change_pct,
            :kospi_5d_momentum, :kosdaq_5d_momentum
        )
        ON CONFLICT(date) DO UPDATE SET
            kospi_close        = excluded.kospi_close,
            kosdaq_close       = excluded.kosdaq_close,
            kospi_change_pct   = excluded.kospi_change_pct,
            kosdaq_change_pct  = excluded.kosdaq_change_pct,
            kospi_5d_momentum  = excluded.kospi_5d_momentum,
            kosdaq_5d_momentum = excluded.kosdaq_5d_momentum
    """
    with _get_conn() as conn:
        conn.execute(sql, data)


def get_latest_market() -> Optional[dict]:
    """가장 최근 거래일의 시장 데이터를 반환합니다."""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM market_data ORDER BY date DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


# ── 스코어카드 결과 ──────────────────────────────────────────

def save_score(ipo_id: int, data: dict) -> None:
    """
    스코어카드 계산 결과를 저장합니다. (ipo_id, score_date) 중복 시 갱신.

    Args:
        ipo_id: ipos 테이블의 id
        data:   scores 컬럼명을 키로 갖는 dict (total_score, decision 필수)
    """
    sql = """
        INSERT INTO scores (
            ipo_id, score_date,
            score_institutional, score_lockup, score_float,
            score_offer_price, score_market,
            total_score, decision, market_momentum_snapshot
        ) VALUES (
            :ipo_id, :score_date,
            :score_institutional, :score_lockup, :score_float,
            :score_offer_price, :score_market,
            :total_score, :decision, :market_momentum_snapshot
        )
        ON CONFLICT(ipo_id, score_date) DO UPDATE SET
            score_institutional      = excluded.score_institutional,
            score_lockup             = excluded.score_lockup,
            score_float              = excluded.score_float,
            score_offer_price        = excluded.score_offer_price,
            score_market             = excluded.score_market,
            total_score              = excluded.total_score,
            decision                 = excluded.decision,
            market_momentum_snapshot = excluded.market_momentum_snapshot
    """
    defaults = {
        "score_date": date.today().isoformat(),
        "score_institutional": None, "score_lockup": None,
        "score_float": None, "score_offer_price": None, "score_market": None,
        "market_momentum_snapshot": None,
    }
    row = {"ipo_id": ipo_id, **defaults, **data}
    with _get_conn() as conn:
        conn.execute(sql, row)

    # IPO 상태를 'scored'로 갱신
    with _get_conn() as conn:
        conn.execute(
            "UPDATE ipos SET status='scored', updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (ipo_id,)
        )
    logger.info("스코어 저장: ipo_id=%s, 총점=%.1f, 판단=%s",
                ipo_id, data.get("total_score", 0), data.get("decision"))


def get_score_history(limit: int = 100) -> list[dict]:
    """
    전체 스코어 이력을 반환합니다. 백테스트 및 분석용.

    Returns:
        IPO 정보 + 스코어 + 실제 수익률 JOIN 결과 (상장일 내림차순)
    """
    sql = """
        SELECT
            i.corp_name, i.market, i.sector, i.listing_date,
            i.offer_price, i.lead_manager,
            d.institutional_competition, d.lockup_ratio,
            d.float_ratio, d.offer_price_position,
            s.total_score, s.decision,
            s.score_institutional, s.score_lockup, s.score_float,
            s.score_offer_price, s.score_market,
            s.market_momentum_snapshot,
            r.open_return_pct, r.close_return_pct
        FROM scores s
        JOIN ipos i ON i.id = s.ipo_id
        LEFT JOIN demand_forecast d ON d.ipo_id = s.ipo_id
        LEFT JOIN actual_returns r  ON r.ipo_id = s.ipo_id
        ORDER BY i.listing_date DESC
        LIMIT ?
    """
    with _get_conn() as conn:
        rows = conn.execute(sql, (limit,)).fetchall()
    return [dict(r) for r in rows]


# ── 실제 수익률 ──────────────────────────────────────────────

def save_actual_return(ipo_id: int, data: dict) -> None:
    """
    상장 후 실제 주가 데이터를 기록합니다.
    수익률(open_return_pct, close_return_pct)은 자동 계산됩니다.

    Args:
        ipo_id: ipos 테이블의 id
        data:   listing_date, open_price, close_price, high_price 포함 dict
    """
    # 공모가 조회
    ipo = get_ipo_by_corp_code_by_id(ipo_id)
    offer_price = ipo["offer_price"] if ipo else None

    if offer_price and data.get("open_price"):
        data["open_return_pct"] = (data["open_price"] / offer_price - 1) * 100
    if offer_price and data.get("close_price"):
        data["close_return_pct"] = (data["close_price"] / offer_price - 1) * 100

    sql = """
        INSERT INTO actual_returns (
            ipo_id, listing_date,
            open_price, close_price, high_price,
            open_return_pct, close_return_pct
        ) VALUES (
            :ipo_id, :listing_date,
            :open_price, :close_price, :high_price,
            :open_return_pct, :close_return_pct
        )
        ON CONFLICT(ipo_id) DO UPDATE SET
            open_price       = excluded.open_price,
            close_price      = excluded.close_price,
            high_price       = excluded.high_price,
            open_return_pct  = excluded.open_return_pct,
            close_return_pct = excluded.close_return_pct
    """
    defaults = {"high_price": None, "open_return_pct": None, "close_return_pct": None}
    row = {"ipo_id": ipo_id, **defaults, **data}
    with _get_conn() as conn:
        conn.execute(sql, row)

    # IPO 상태를 'listed'로 갱신
    with _get_conn() as conn:
        conn.execute(
            "UPDATE ipos SET status='listed', updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (ipo_id,)
        )
    logger.info("실제 수익률 기록: ipo_id=%s, 시초가=%.1f%%", ipo_id, data.get("open_return_pct", 0))


def get_ipo_by_corp_code_by_id(ipo_id: int) -> Optional[dict]:
    """id로 IPO 정보를 조회합니다."""
    with _get_conn() as conn:
        row = conn.execute("SELECT * FROM ipos WHERE id = ?", (ipo_id,)).fetchone()
    return dict(row) if row else None
