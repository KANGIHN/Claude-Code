"""
dashboard/app.py — Streamlit 대시보드

역할:
  - IPO 스코어카드 데이터를 웹 브라우저에서 시각적으로 탐색
  - 3개 탭으로 구성: 스코어보드 / 이력 분석 / 백테스트

실행 방법:
  cd ipo-scorecard
  streamlit run dashboard/app.py

접속: http://localhost:8501

탭 구성:
  [1] 스코어보드  : 버블차트 — 유통물량 vs 확약비율, 버블=시장강도, 색=총점
                    향후 상장 예정 종목 카드 뷰
  [2] 이력 분석  : 전체 스코어 이력 테이블 + 예측 vs 실제 수익률 산점도
  [3] 백테스트   : 점수 구간별 전략 성과 비교 바차트 + 월별 수익률 추이
"""

import sys
from pathlib import Path

# 프로젝트 루트를 sys.path에 추가 (상위 모듈 임포트용)
sys.path.insert(0, str(Path(__file__).parent.parent))

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from db.database import get_score_history, get_upcoming_ipos, get_latest_market
from scoring.scorecard import ScorecardEngine

# ── 페이지 설정 ──────────────────────────────────────────────
st.set_page_config(
    page_title="IPO 스코어카드",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

_scorer = ScorecardEngine()


# ── 데이터 로딩 (캐싱으로 성능 최적화) ──────────────────────
@st.cache_data(ttl=300)   # 5분 캐시
def load_score_history() -> pd.DataFrame:
    """DB에서 전체 스코어 이력을 DataFrame으로 로드합니다."""
    rows = get_score_history(limit=500)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    if "listing_date" in df.columns:
        df["listing_date"] = pd.to_datetime(df["listing_date"], errors="coerce")
    return df


@st.cache_data(ttl=60)    # 1분 캐시
def load_upcoming() -> pd.DataFrame:
    """향후 14일 내 상장 예정 종목을 로드합니다."""
    rows = get_upcoming_ipos(days=14)
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


# ── 사이드바: 필터 & 시장 현황 ──────────────────────────────
def render_sidebar(df: pd.DataFrame) -> dict:
    """
    사이드바에 필터 옵션과 시장 현황을 렌더링합니다.

    Returns:
        적용된 필터 설정 dict
    """
    st.sidebar.title("IPO 스코어카드")
    st.sidebar.markdown("---")

    # 시장 현황 표시
    market = get_latest_market()
    if market:
        st.sidebar.subheader("시장 현황")
        kosdaq_chg = market.get("kosdaq_change_pct") or 0
        kosdaq_mom = market.get("kosdaq_5d_momentum") or 0
        delta_color = "normal"

        col1, col2 = st.sidebar.columns(2)
        col1.metric(
            "KOSDAQ",
            f"{market.get('kosdaq_close', 0):,.0f}",
            f"{kosdaq_chg:+.2f}%",
        )
        col2.metric(
            "5일 모멘텀",
            f"{kosdaq_mom:+.2f}%",
            delta_color=delta_color,
        )
        st.sidebar.caption(f"기준일: {market.get('date', '-')}")
        st.sidebar.markdown("---")

    # 필터 설정
    st.sidebar.subheader("필터")
    filters = {}

    # 시장 필터
    filters["market"] = st.sidebar.multiselect(
        "시장",
        options=["KOSPI", "KOSDAQ"],
        default=["KOSPI", "KOSDAQ"],
    )

    # 최소 점수 필터
    filters["min_score"] = st.sidebar.slider(
        "최소 스코어",
        min_value=0, max_value=100, value=0, step=5,
    )

    # 날짜 범위 필터
    if not df.empty and "listing_date" in df.columns:
        valid_dates = df["listing_date"].dropna()
        if len(valid_dates) > 0:
            min_date = valid_dates.min().date()
            max_date = valid_dates.max().date()
            filters["date_range"] = st.sidebar.date_input(
                "상장일 범위",
                value=(min_date, max_date),
                min_value=min_date,
                max_value=max_date,
            )
        else:
            filters["date_range"] = None
    else:
        filters["date_range"] = None

    st.sidebar.markdown("---")
    st.sidebar.caption("Phase 2 | IPO 스코어카드 v0.2")

    return filters


def apply_filters(df: pd.DataFrame, filters: dict) -> pd.DataFrame:
    """사이드바 필터를 DataFrame에 적용합니다."""
    if df.empty:
        return df

    if filters.get("market") and "market" in df.columns:
        df = df[df["market"].isin(filters["market"])]

    if filters.get("min_score") and "total_score" in df.columns:
        df = df[df["total_score"] >= filters["min_score"]]

    date_range = filters.get("date_range")
    if date_range and len(date_range) == 2 and "listing_date" in df.columns:
        start, end = date_range
        df = df[
            (df["listing_date"].dt.date >= start) &
            (df["listing_date"].dt.date <= end)
        ]

    return df


# ── 탭 1: 스코어보드 ─────────────────────────────────────────
def render_scorecard_tab(df: pd.DataFrame, upcoming_df: pd.DataFrame) -> None:
    """
    탭 1: 스코어보드
    - 향후 상장 예정 종목 카드
    - 버블차트: 유통물량(X) vs 확약비율(Y), 버블크기=시장모멘텀, 색=총점
    """
    # 향후 상장 예정 종목
    st.subheader("향후 상장 예정 종목")

    if upcoming_df.empty:
        st.info("현재 스코어가 산출된 상장 예정 종목이 없습니다.\n"
                "`python main.py check` 를 실행해 데이터를 수집하세요.")
    else:
        cols = st.columns(min(len(upcoming_df), 4))
        for i, (_, row) in enumerate(upcoming_df.iterrows()):
            col = cols[i % 4]
            score = row.get("total_score")
            score_str = f"{score:.0f}점" if score else "미산출"

            # 점수에 따른 배경색 구분
            if score and score >= 80:
                border = "2px solid #00c853"
            elif score and score >= 60:
                border = "2px solid #ffd600"
            else:
                border = "2px solid #e0e0e0"

            col.markdown(
                f"""
                <div style="border:{border}; border-radius:8px; padding:12px; margin:4px;">
                  <b>{row.get('corp_name', '-')}</b><br>
                  <small>{row.get('market', '-')} | {row.get('listing_date', '-')}</small><br>
                  <span style="font-size:1.4em; font-weight:bold;">{score_str}</span>
                </div>
                """,
                unsafe_allow_html=True,
            )

    st.markdown("---")

    # 버블차트
    st.subheader("IPO 스코어 버블차트")
    st.caption("X축: 유통가능 물량(%) — 낮을수록 유리 | Y축: 의무확약 비율(%) — 높을수록 유리 | 버블 크기: 시장 모멘텀 강도 | 색상: 총점")

    chart_df = df.dropna(subset=["float_ratio", "lockup_ratio", "total_score"])

    if chart_df.empty:
        st.info("차트를 그리기 위한 데이터가 부족합니다. (수요예측 데이터 필요)")
        return

    # 버블 크기: 시장 모멘텀 (음수 처리 — 최소 5로 고정)
    chart_df = chart_df.copy()
    chart_df["bubble_size"] = chart_df["market_momentum_snapshot"].fillna(0).clip(lower=0) + 5

    # 툴팁용 컬럼 정리
    chart_df["상장일"] = chart_df["listing_date"].dt.strftime("%Y-%m-%d").fillna("-")
    chart_df["실제수익률"] = chart_df["open_return_pct"].apply(
        lambda x: f"{x:+.1f}%" if pd.notna(x) else "미기록"
    )

    fig = px.scatter(
        chart_df,
        x="float_ratio",
        y="lockup_ratio",
        size="bubble_size",
        color="total_score",
        color_continuous_scale="RdYlGn",   # 빨강(낮음) → 노랑 → 초록(높음)
        range_color=[0, 100],
        hover_name="corp_name",
        hover_data={
            "상장일":        True,
            "total_score":   True,
            "실제수익률":     True,
            "market":        True,
            "bubble_size":   False,        # 툴팁에서 숨김
        },
        labels={
            "float_ratio":    "유통가능 물량 (%)",
            "lockup_ratio":   "의무확약 비율 (%)",
            "total_score":    "총점",
            "market":         "시장",
        },
        size_max=40,
        height=500,
    )

    # 참여/패스 기준선 (참고용)
    fig.add_hline(y=30, line_dash="dash", line_color="gray",
                  annotation_text="확약 30% 기준선", annotation_position="right")
    fig.add_vline(x=30, line_dash="dash", line_color="gray",
                  annotation_text="유통 30% 기준선")

    fig.update_layout(
        plot_bgcolor="white",
        xaxis=dict(showgrid=True, gridcolor="#f0f0f0", zeroline=False),
        yaxis=dict(showgrid=True, gridcolor="#f0f0f0", zeroline=False),
        coloraxis_colorbar=dict(title="총점"),
    )

    st.plotly_chart(fig, use_container_width=True)


# ── 탭 2: 이력 분석 ──────────────────────────────────────────
def render_history_tab(df: pd.DataFrame) -> None:
    """
    탭 2: 이력 분석
    - 전체 스코어 이력 테이블
    - 예측 스코어 vs 실제 수익률 산점도
    - 항목별 점수 분포
    """
    st.subheader("스코어 이력")

    if df.empty:
        st.info("스코어 이력이 없습니다.")
        return

    # 테이블 표시용 컬럼 선택 및 정렬
    display_cols = [
        "corp_name", "market", "listing_date", "total_score", "decision",
        "institutional_competition", "lockup_ratio", "float_ratio",
        "open_return_pct", "close_return_pct",
    ]
    display_cols = [c for c in display_cols if c in df.columns]
    display_df = df[display_cols].copy()

    col_rename = {
        "corp_name":                  "종목명",
        "market":                     "시장",
        "listing_date":               "상장일",
        "total_score":                "총점",
        "decision":                   "판단",
        "institutional_competition":  "기관경쟁률",
        "lockup_ratio":               "확약비율(%)",
        "float_ratio":                "유통물량(%)",
        "open_return_pct":            "시초가수익률(%)",
        "close_return_pct":           "종가수익률(%)",
    }
    display_df = display_df.rename(columns=col_rename)

    # 총점 기준 색상 강조
    def highlight_score(val):
        if pd.isna(val):
            return ""
        if val >= 80:
            return "background-color: #c8f7c5"
        elif val >= 60:
            return "background-color: #fef9c3"
        elif val >= 40:
            return "background-color: #fee2e2"
        return ""

    if "총점" in display_df.columns:
        styled = display_df.style.applymap(highlight_score, subset=["총점"])
        st.dataframe(styled, use_container_width=True, height=400)
    else:
        st.dataframe(display_df, use_container_width=True, height=400)

    st.markdown("---")

    # 예측 스코어 vs 실제 수익률 산점도
    scatter_df = df.dropna(subset=["total_score", "open_return_pct"])

    if scatter_df.empty:
        st.info("실제 수익률 데이터가 없습니다.\n"
                "`python main.py record 종목명 시초가 종가` 로 상장 결과를 입력하세요.")
        return

    st.subheader("예측 스코어 vs 실제 수익률")
    st.caption("데이터가 쌓일수록 우상향 패턴이 나타나면 스코어카드가 유효함을 의미합니다.")

    scatter_df = scatter_df.copy()
    scatter_df["상장일"] = scatter_df["listing_date"].dt.strftime("%Y-%m-%d").fillna("-")

    fig2 = px.scatter(
        scatter_df,
        x="total_score",
        y="open_return_pct",
        color="market",
        hover_name="corp_name",
        hover_data={"상장일": True, "total_score": True, "open_return_pct": True},
        labels={
            "total_score":      "예측 스코어",
            "open_return_pct":  "시초가 수익률 (%)",
            "market":           "시장",
        },
        trendline="ols",          # 회귀선 추가 (상관관계 시각화)
        height=450,
    )

    # 기준선
    fig2.add_hline(y=0, line_color="red", line_dash="dot",
                   annotation_text="손익분기 (0%)")
    fig2.add_vline(x=60, line_color="orange", line_dash="dash",
                   annotation_text="참여 기준 (60점)")

    fig2.update_layout(plot_bgcolor="white")
    st.plotly_chart(fig2, use_container_width=True)

    # 상관계수 표시
    if len(scatter_df) >= 5:
        corr = scatter_df["total_score"].corr(scatter_df["open_return_pct"])
        st.metric(
            "스코어-수익률 상관계수",
            f"{corr:.3f}",
            help="0.3 이상이면 유의미한 양의 상관관계",
        )


# ── 탭 3: 백테스트 ───────────────────────────────────────────
def render_backtest_tab(df: pd.DataFrame) -> None:
    """
    탭 3: 백테스트
    - 점수 구간별 전략 성과 비교
    - 월별 수익률 추이
    - 점수 분포 히스토그램
    """
    st.subheader("전략 백테스트")

    valid_df = df.dropna(subset=["total_score", "open_return_pct"])

    if valid_df.empty:
        st.info("백테스트에 필요한 실제 수익률 데이터가 없습니다.\n"
                "상장 후 `python main.py record` 명령으로 결과를 입력하세요.")
        return

    # 백테스트 계산
    result = _scorer.run_backtest(valid_df.to_dict("records"))

    # 상단 요약 지표
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("분석 종목 수",     f"{result['total_cases']}개")
    col2.metric("전체 평균 수익률", f"{result['avg_return_all']:+.1f}%")
    col3.metric("60점+ 평균 수익률", f"{result['avg_return_above_60']:+.1f}%",
                delta=f"{result['avg_return_above_60'] - result['avg_return_all']:+.1f}%p")
    col4.metric("80점+ 승률",       f"{result['win_rate_above_80']:.1f}%")

    st.markdown("---")

    # 점수 구간별 성과 바차트
    st.subheader("점수 구간별 평균 수익률 비교")

    bins = [0, 40, 60, 80, 100]
    labels = ["0~39점", "40~59점", "60~79점", "80~100점"]
    valid_df = valid_df.copy()
    valid_df["score_band"] = pd.cut(
        valid_df["total_score"], bins=bins, labels=labels, right=True
    )

    band_stats = (
        valid_df.groupby("score_band", observed=True)["open_return_pct"]
        .agg(["mean", "count", "std"])
        .reset_index()
    )
    band_stats.columns = ["점수 구간", "평균 수익률(%)", "종목 수", "표준편차"]

    fig3 = px.bar(
        band_stats,
        x="점수 구간",
        y="평균 수익률(%)",
        color="평균 수익률(%)",
        color_continuous_scale="RdYlGn",
        text="종목 수",
        height=380,
        labels={"text": "종목 수"},
    )
    fig3.update_traces(texttemplate="%{text}개", textposition="outside")
    fig3.add_hline(y=0, line_color="black", line_width=1)
    fig3.update_layout(plot_bgcolor="white", showlegend=False)
    st.plotly_chart(fig3, use_container_width=True)

    st.markdown("---")

    # 월별 수익률 추이 (상장일 기준)
    if "listing_date" in valid_df.columns:
        st.subheader("월별 평균 수익률 추이")

        monthly = valid_df.copy()
        monthly["month"] = monthly["listing_date"].dt.to_period("M").astype(str)
        monthly_stats = (
            monthly.groupby("month")["open_return_pct"]
            .agg(["mean", "count"])
            .reset_index()
        )
        monthly_stats.columns = ["월", "평균 수익률(%)", "종목 수"]

        fig4 = px.bar(
            monthly_stats,
            x="월",
            y="평균 수익률(%)",
            color="평균 수익률(%)",
            color_continuous_scale="RdYlGn",
            text="종목 수",
            height=350,
        )
        fig4.update_traces(texttemplate="%{text}개", textposition="outside")
        fig4.add_hline(y=0, line_color="black", line_width=1)
        fig4.update_layout(plot_bgcolor="white", showlegend=False)
        st.plotly_chart(fig4, use_container_width=True)

    st.markdown("---")

    # 점수 분포 히스토그램
    st.subheader("스코어 분포")
    col_a, col_b = st.columns(2)

    with col_a:
        fig5 = px.histogram(
            valid_df,
            x="total_score",
            nbins=20,
            title="전체 점수 분포",
            labels={"total_score": "총점", "count": "종목 수"},
            color_discrete_sequence=["#4A90D9"],
            height=300,
        )
        fig5.add_vline(x=60, line_dash="dash", line_color="orange",
                       annotation_text="60점 기준")
        fig5.add_vline(x=80, line_dash="dash", line_color="green",
                       annotation_text="80점 기준")
        fig5.update_layout(plot_bgcolor="white")
        st.plotly_chart(fig5, use_container_width=True)

    with col_b:
        fig6 = px.histogram(
            valid_df,
            x="open_return_pct",
            nbins=20,
            title="시초가 수익률 분포",
            labels={"open_return_pct": "시초가 수익률 (%)", "count": "종목 수"},
            color_discrete_sequence=["#50C878"],
            height=300,
        )
        fig6.add_vline(x=0, line_color="red", line_dash="dot",
                       annotation_text="0%")
        fig6.update_layout(plot_bgcolor="white")
        st.plotly_chart(fig6, use_container_width=True)


# ── 탭 4: ML 예측 (Phase 3) ──────────────────────────────────
def render_ml_tab(df: pd.DataFrame) -> None:
    """
    탭 4: ML 예측
    - 모델 상태 및 성능 지표
    - 변수 중요도 차트 (SHAP 또는 feature_importances_)
    - 스코어카드 vs ML 예측 비교
    - 배점 최적화 제안
    """
    st.subheader("ML 예측 모델 현황")

    # 모델 로드 시도
    try:
        from ml.model import IPOMLModel
        from ml.shap_analysis import SHAPAnalyzer
        from ml.weight_optimizer import WeightOptimizer
        model = IPOMLModel()
    except ImportError:
        st.warning(
            "ML 패키지가 설치되지 않았습니다.\n"
            "`pip install scikit-learn xgboost shap joblib` 후 재실행하세요."
        )
        return

    # ── 모델 상태 ──────────────────────────────────────────────
    if not model.is_trained:
        st.info(
            "ML 모델이 아직 학습되지 않았습니다.\n\n"
            "학습 조건: 실제 수익률 기록 30건 이상\n"
            "학습 명령: `python main.py ml-train`"
        )
        # 현재 수익률 기록 수 표시
        n_returns = df["open_return_pct"].notna().sum() if not df.empty else 0
        st.metric("현재 수익률 기록", f"{n_returns}건", f"목표: 30건 ({max(0, 30-n_returns)}건 더 필요)")
        return

    # 학습된 모델 지표
    meta = model.meta
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("학습 데이터",  f"{meta.get('n_samples', 0)}건")
    col2.metric("회귀 R²",     f"{meta.get('reg_r2', 0):.3f}",
                help="0.3 이상이면 유의미")
    col3.metric("예측 오차",    f"±{meta.get('reg_mae', 0):.1f}%",
                help="MAE — 낮을수록 정확")
    col4.metric("분류 정확도",  f"{meta.get('clf_accuracy', 0):.1%}",
                help="참여/패스 이진 분류")

    st.caption(f"최종 학습일: {meta.get('trained_at', '-')}")
    st.markdown("---")

    # ── 변수 중요도 차트 ───────────────────────────────────────
    st.subheader("변수 중요도")
    st.caption("각 변수가 예측에 얼마나 기여하는지 (SHAP 또는 모델 내장 중요도)")

    shap_analyzer = SHAPAnalyzer(model)
    importance_df = shap_analyzer.get_feature_importance()

    if not importance_df.empty:
        korean_names = {
            "institutional_competition":  "기관 경쟁률",
            "lockup_ratio":               "의무확약 비율",
            "float_ratio":                "유통가능 물량",
            "offer_price_position":       "공모가 위치",
            "kosdaq_5d_momentum":         "KOSDAQ 5일 모멘텀",
            "lockup_to_float_ratio":      "확약/유통 비율",
            "log_competition":            "경쟁률(로그)",
            "market_sign":                "시장 방향",
            "sector_recent_avg_return":   "업종 최근 수익률",
            "kospi_5d_momentum":          "KOSPI 5일 모멘텀",
            "kosdaq_change_pct":          "KOSDAQ 전일 등락",
            "listing_weekday":            "상장 요일",
        }
        importance_df["feature_kr"] = importance_df["feature"].map(
            lambda x: korean_names.get(x, x)
        )

        fig_imp = px.bar(
            importance_df.head(10),
            x="importance",
            y="feature_kr",
            orientation="h",
            color="mean_impact",
            color_continuous_scale="RdBu",
            color_continuous_midpoint=0,
            labels={
                "importance":  "중요도 (|SHAP|)",
                "feature_kr":  "변수",
                "mean_impact": "평균 영향 방향",
            },
            height=380,
            title="상위 10개 변수 중요도",
        )
        fig_imp.update_layout(
            plot_bgcolor="white",
            yaxis=dict(autorange="reversed"),
        )
        st.plotly_chart(fig_imp, use_container_width=True)
    else:
        st.info("변수 중요도를 계산하려면 `pip install shap` 후 재실행하세요.")

    st.markdown("---")

    # ── 스코어카드 vs ML 비교 ──────────────────────────────────
    valid_df = df.dropna(subset=["total_score", "open_return_pct"])
    if not valid_df.empty and model.is_trained:
        st.subheader("스코어카드 vs ML 예측 정확도 비교")

        from ml.feature_engineering import prepare_training_data
        try:
            X, y_true, _ = prepare_training_data()
            y_pred = model.regressor.predict(
                model.imputer.transform(X)
            )

            from sklearn.metrics import r2_score, mean_absolute_error
            ml_r2  = r2_score(y_true, y_pred)
            ml_mae = mean_absolute_error(y_true, y_pred)

            # 스코어카드 MAE (total_score를 선형 변환해 수익률로 근사)
            sc_scores   = valid_df["total_score"].values
            sc_pred_ret = (sc_scores - 50) * 1.5   # 단순 선형 근사
            sc_mae = mean_absolute_error(
                valid_df["open_return_pct"].values, sc_pred_ret
            )

            comp_df = pd.DataFrame({
                "모델":  ["스코어카드 (참고)", "ML 모델"],
                "R²":    ["-", f"{ml_r2:.3f}"],
                "MAE":   [f"±{sc_mae:.1f}%", f"±{ml_mae:.1f}%"],
            })
            st.table(comp_df)
        except Exception:
            st.info("비교 분석을 위한 데이터가 부족합니다.")

    st.markdown("---")

    # ── 배점 최적화 제안 ───────────────────────────────────────
    st.subheader("스코어카드 배점 최적화")
    st.caption("실제 수익률 데이터 기반으로 현재 배점이 최적인지 검토합니다.")

    if st.button("배점 최적화 분석 실행"):
        with st.spinner("분석 중..."):
            try:
                optimizer = WeightOptimizer()
                result    = optimizer.optimize()
                comparison = optimizer.compare_with_current(result["optimized_weights"])

                st.dataframe(comparison, use_container_width=True)

                # 시각화
                fig_w = px.bar(
                    comparison.melt(
                        id_vars="변수",
                        value_vars=["현재 배점", "최적 배점"],
                        var_name="구분",
                        value_name="배점",
                    ),
                    x="변수", y="배점", color="구분",
                    barmode="group",
                    color_discrete_map={"현재 배점": "#90CAF9", "최적 배점": "#A5D6A7"},
                    height=350,
                    title=f"현재 vs 최적 배점 비교 (R²={result['r2_score']:.3f}, {result['n_samples']}건 기반)",
                )
                fig_w.update_layout(plot_bgcolor="white")
                st.plotly_chart(fig_w, use_container_width=True)

                sig = comparison[comparison["차이"].abs() >= 10]
                if sig.empty:
                    st.success("현재 배점이 최적에 가깝습니다.")
                else:
                    st.warning(f"{len(sig)}개 항목에서 10점 이상 차이가 있습니다. `python main.py ml-apply-weights`로 적용 가능합니다.")

            except Exception as e:
                st.error(f"최적화 실패: {e}")


# ── 메인 렌더링 ──────────────────────────────────────────────
def main() -> None:
    """대시보드 메인 렌더링 함수."""

    # 헤더
    st.title("IPO 스코어카드 대시보드")
    st.caption("DART 데이터 기반 공모주 청약 판단 보조 도구 | 개인 투자용")

    # 데이터 로드
    df = load_score_history()
    upcoming_df = load_upcoming()

    # 사이드바 필터
    filters = render_sidebar(df)

    # 필터 적용
    filtered_df = apply_filters(df.copy(), filters) if not df.empty else df

    # 통계 요약 (필터 적용 후)
    if not filtered_df.empty:
        total = len(filtered_df)
        scored = filtered_df["total_score"].notna().sum()
        with_returns = filtered_df["open_return_pct"].notna().sum()
        st.caption(
            f"전체 {total}개 종목 | 스코어 산출 {scored}개 | "
            f"수익률 기록 {with_returns}개"
        )

    # 탭 구성 (Phase 3: ML 예측 탭 추가)
    tab1, tab2, tab3, tab4 = st.tabs([
        "스코어보드",
        "이력 분석",
        "백테스트",
        "ML 예측",
    ])

    with tab1:
        render_scorecard_tab(filtered_df, upcoming_df)

    with tab2:
        render_history_tab(filtered_df)

    with tab3:
        render_backtest_tab(filtered_df)

    with tab4:
        render_ml_tab(filtered_df)


if __name__ == "__main__":
    main()
