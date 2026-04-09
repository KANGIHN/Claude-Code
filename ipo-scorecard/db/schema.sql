-- ============================================================
-- schema.sql — IPO 스코어카드 데이터베이스 스키마
--
-- 테이블 구조:
--   ipos              : 공모주 기본 정보 (종목명, 시장, 상장일 등)
--   demand_forecast   : 수요예측 결과 (경쟁률, 확약비율, 유통물량)
--   market_data       : 일별 시장 지수 데이터 (KOSPI/KOSDAQ)
--   scores            : 스코어카드 계산 결과 및 투자 판단
--   actual_returns    : 상장 후 실제 수익률 (백테스트용)
-- ============================================================

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;   -- 동시 읽기/쓰기 성능 향상

-- ── 공모주 기본 정보 ─────────────────────────────────────────
CREATE TABLE IF NOT EXISTS ipos (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    corp_code             TEXT NOT NULL UNIQUE,  -- DART 기업 고유번호
    corp_name             TEXT NOT NULL,         -- 회사명
    rcept_no              TEXT,                  -- DART 접수번호 (증권신고서)
    market                TEXT NOT NULL,         -- 'KOSPI' | 'KOSDAQ'
    sector                TEXT,                  -- 업종 (예: 소프트웨어, 바이오)
    listing_date          DATE,                  -- 상장 예정일 (YYYY-MM-DD)
    subscription_start    DATE,                  -- 청약 시작일
    subscription_end      DATE,                  -- 청약 종료일
    offer_price           INTEGER,               -- 확정 공모가 (원)
    offer_price_band_low  INTEGER,               -- 공모가 밴드 하단 (원)
    offer_price_band_high INTEGER,               -- 공모가 밴드 상단 (원)
    total_ipo_shares      INTEGER,               -- 총 공모 주식수
    total_listing_shares  INTEGER,               -- 상장 후 총 주식수
    lead_manager          TEXT,                  -- 주관사명
    status                TEXT DEFAULT 'pending', -- 'pending'|'scored'|'listed'
    created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ── 수요예측 결과 ────────────────────────────────────────────
-- 기관 수요예측 종료 후 정정 증권신고서에서 파싱
CREATE TABLE IF NOT EXISTS demand_forecast (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    ipo_id                   INTEGER NOT NULL REFERENCES ipos(id) ON DELETE CASCADE,
    institutional_competition REAL,   -- 기관 경쟁률 (예: 2150.5)
    lockup_ratio             REAL,   -- 의무보유 확약 비율 (%) (예: 42.3)
    lockup_shares            INTEGER, -- 의무보유 확약 주식수
    general_competition      REAL,   -- 일반 청약 경쟁률
    subscription_amount      REAL,   -- 청약 증거금 총액 (억원)
    float_shares             INTEGER, -- 상장 직후 유통 가능 주식수
    float_ratio              REAL,   -- 유통 가능 물량 비율 (%)
    offer_price_position     REAL,   -- 공모가 위치 (0.0 하단 ~ 1.0 상단)
    parsed_at                TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ── 일별 시장 지수 데이터 ────────────────────────────────────
CREATE TABLE IF NOT EXISTS market_data (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    date               DATE NOT NULL UNIQUE,  -- 거래일 (YYYY-MM-DD)
    kospi_close        REAL,                  -- KOSPI 종가
    kosdaq_close       REAL,                  -- KOSDAQ 종가
    kospi_change_pct   REAL,                  -- KOSPI 전일 대비 등락률 (%)
    kosdaq_change_pct  REAL,                  -- KOSDAQ 전일 대비 등락률 (%)
    kospi_5d_momentum  REAL,                  -- KOSPI 5거래일 누적 수익률 (%)
    kosdaq_5d_momentum REAL,                  -- KOSDAQ 5거래일 누적 수익률 (%)
    created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ── 스코어카드 계산 결과 ─────────────────────────────────────
CREATE TABLE IF NOT EXISTS scores (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    ipo_id                   INTEGER NOT NULL REFERENCES ipos(id) ON DELETE CASCADE,
    score_date               DATE NOT NULL,        -- 스코어 산출일
    -- 항목별 점수 (합계 = total_score)
    score_institutional      REAL,                 -- 기관 경쟁률 점수 (/25)
    score_lockup             REAL,                 -- 확약비율 점수 (/25)
    score_float              REAL,                 -- 유통물량 점수 (/20)
    score_offer_price        REAL,                 -- 공모가 위치 점수 (/15)
    score_market             REAL,                 -- 시장 모멘텀 점수 (/15)
    total_score              REAL NOT NULL,        -- 총점 (/100)
    decision                 TEXT NOT NULL,        -- 최종 판단 문구
    market_momentum_snapshot REAL,                 -- 산출 시점 시장 모멘텀 값
    created_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(ipo_id, score_date)
);

-- ── 실제 수익률 기록 (상장 후 입력) ─────────────────────────
-- 예측 스코어와 실제 결과를 비교해 스코어카드 정확도를 검증
CREATE TABLE IF NOT EXISTS actual_returns (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    ipo_id             INTEGER NOT NULL REFERENCES ipos(id) ON DELETE CASCADE UNIQUE,
    listing_date       DATE NOT NULL,
    open_price         INTEGER,   -- 시초가 (원)
    close_price        INTEGER,   -- 상장일 종가 (원)
    high_price         INTEGER,   -- 상장일 고가 (원)
    open_return_pct    REAL,      -- 시초가 수익률 (공모가 대비 %)
    close_return_pct   REAL,      -- 종가 수익률 (공모가 대비 %)
    created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ── 인덱스 ────────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_ipos_listing_date  ON ipos(listing_date);
CREATE INDEX IF NOT EXISTS idx_ipos_status        ON ipos(status);
CREATE INDEX IF NOT EXISTS idx_market_data_date   ON market_data(date);
CREATE INDEX IF NOT EXISTS idx_scores_ipo_id      ON scores(ipo_id);
