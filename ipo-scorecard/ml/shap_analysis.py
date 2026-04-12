"""
ml/shap_analysis.py — SHAP 변수 중요도 분석 모듈

역할:
  - 학습된 ML 모델의 예측에 각 변수가 얼마나 기여했는지 정량화
  - "왜 이 종목에 이 점수가 나왔는가?"를 설명 가능하게 만들어줌
  - 배점 조정의 데이터 근거 제공 (어떤 변수가 실제로 중요한지)

SHAP(SHapley Additive exPlanations):
  - 각 피처가 예측값을 평균 대비 얼마나 올리거나 내리는지를 계산
  - 예: 기관경쟁률이 높아서 예측값이 +15%p 상승, 유통물량이 많아서 -8%p 하락

주요 함수:
  - compute_shap_values()    : 전체 데이터셋 SHAP 값 계산
  - get_feature_importance() : 변수별 평균 중요도 순위
  - explain_single()         : 단일 종목의 예측 근거 설명
  - generate_importance_report(): 텍스트 리포트 생성
"""

import logging
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


class SHAPAnalyzer:
    """SHAP 기반 변수 중요도 분석 클래스."""

    def __init__(self, model):
        """
        Args:
            model: IPOMLModel 인스턴스 (학습 완료 상태)
        """
        self.model = model
        self._shap_values = None
        self._X_background = None

    def _get_explainer(self):
        """모델 유형에 맞는 SHAP Explainer를 반환합니다."""
        try:
            import shap
        except ImportError:
            raise ImportError(
                "shap 패키지가 필요합니다: pip install shap"
            )

        reg = self.model.regressor
        model_type = type(reg).__name__

        # 트리 기반 모델 (XGBoost, GradientBoosting) → TreeExplainer
        if any(t in model_type for t in ["XGB", "GradientBoosting", "RandomForest"]):
            return shap.TreeExplainer(reg)

        # 선형 모델 (Ridge, Lasso, LogisticRegression) → LinearExplainer
        if any(t in model_type for t in ["Ridge", "Lasso", "Logistic"]):
            if self._X_background is not None:
                return shap.LinearExplainer(reg, self._X_background)
            return shap.LinearExplainer(reg, shap.sample(
                pd.DataFrame(np.zeros((100, len(self.model.meta.get("feature_names", []))))), 50
            ))

        # 기타: KernelExplainer (느리지만 범용)
        logger.warning("KernelExplainer 사용 — 느릴 수 있음")
        return shap.KernelExplainer(reg.predict, shap.sample(self._X_background, 50))

    def compute_shap_values(
        self,
        X: Optional[pd.DataFrame] = None,
    ) -> Optional[pd.DataFrame]:
        """
        전체 데이터셋에 대한 SHAP 값을 계산합니다.

        Args:
            X: 피처 DataFrame (None이면 DB에서 자동 로드)

        Returns:
            SHAP 값 DataFrame (행=종목, 열=피처)
            또는 shap 미설치 시 None
        """
        if not self.model.is_trained:
            logger.warning("모델이 학습되지 않았습니다.")
            return None

        try:
            import shap
        except ImportError:
            logger.warning("shap 미설치 — 변수 중요도 계산 불가. pip install shap")
            return None

        if X is None:
            from ml.feature_engineering import prepare_training_data
            X, _, _ = prepare_training_data()

        X_imputed = pd.DataFrame(
            self.model.imputer.transform(X),
            columns=X.columns
        )
        self._X_background = X_imputed

        try:
            explainer   = self._get_explainer()
            shap_values = explainer.shap_values(X_imputed)

            if isinstance(shap_values, list):
                shap_values = shap_values[1]  # 분류 모델의 경우 클래스 1

            self._shap_values = pd.DataFrame(
                shap_values, columns=X.columns, index=X.index
            )
            logger.info("SHAP 값 계산 완료: %d건 × %d 피처", *self._shap_values.shape)
            return self._shap_values

        except Exception as e:
            logger.error("SHAP 계산 실패: %s", e)
            return None

    def get_feature_importance(
        self,
        shap_values: Optional[pd.DataFrame] = None,
    ) -> pd.DataFrame:
        """
        변수별 평균 절대 SHAP 값으로 중요도 순위를 반환합니다.

        Args:
            shap_values: compute_shap_values() 결과 (None이면 자동 계산)

        Returns:
            columns: [feature, importance, mean_impact]
            importance: 평균 |SHAP|, mean_impact: 평균 SHAP (방향 포함)
        """
        if shap_values is None:
            shap_values = self.compute_shap_values()

        if shap_values is None:
            # shap 없을 때 모델 내장 feature_importances_ 사용 (트리 모델)
            return self._fallback_importance()

        importance = shap_values.abs().mean()
        mean_impact = shap_values.mean()

        result = pd.DataFrame({
            "feature":     importance.index,
            "importance":  importance.values,
            "mean_impact": mean_impact.values,
        }).sort_values("importance", ascending=False).reset_index(drop=True)

        return result

    def _fallback_importance(self) -> pd.DataFrame:
        """shap 미설치 시 sklearn feature_importances_ 로 대체합니다."""
        reg = self.model.regressor
        feature_names = self.model.meta.get("feature_names", [])

        if hasattr(reg, "feature_importances_"):
            importances = reg.feature_importances_
            return pd.DataFrame({
                "feature":    feature_names[:len(importances)],
                "importance": importances,
                "mean_impact": importances,  # 방향 불명 — 동일값 사용
            }).sort_values("importance", ascending=False).reset_index(drop=True)

        if hasattr(reg, "coef_"):
            coefs = np.abs(reg.coef_)
            return pd.DataFrame({
                "feature":    feature_names[:len(coefs)],
                "importance": coefs,
                "mean_impact": reg.coef_[:len(feature_names)],
            }).sort_values("importance", ascending=False).reset_index(drop=True)

        return pd.DataFrame(columns=["feature", "importance", "mean_impact"])

    def explain_single(
        self, ipo_data: dict, market_context: dict, top_n: int = 5
    ) -> str:
        """
        단일 종목의 ML 예측 근거를 자연어로 설명합니다.

        Args:
            ipo_data:       IPO 데이터
            market_context: 시장 컨텍스트
            top_n:          설명할 상위 변수 수

        Returns:
            예측 근거 설명 문자열
        """
        if not self.model.is_trained:
            return "모델이 학습되지 않았습니다."

        from ml.feature_engineering import create_features

        combined = {**ipo_data, **market_context}
        row_df   = pd.DataFrame([combined])
        X        = create_features(row_df)
        X_imputed = pd.DataFrame(
            self.model.imputer.transform(X), columns=X.columns
        )

        try:
            import shap
            explainer   = self._get_explainer()
            shap_vals   = explainer.shap_values(X_imputed)
            if isinstance(shap_vals, list):
                shap_vals = shap_vals[1]

            feature_impact = pd.Series(
                shap_vals[0], index=X.columns
            ).sort_values(key=abs, ascending=False)

            lines = [f"[{ipo_data.get('corp_name', '?')} ML 예측 근거 (상위 {top_n}개)]"]
            for feat, val in feature_impact.head(top_n).items():
                direction = "상승 요인" if val > 0 else "하락 요인"
                raw_val   = X[feat].iloc[0]
                lines.append(
                    f"  {feat}: {raw_val:.2f} → {direction} ({val:+.1f}%p)"
                )
            return "\n".join(lines)

        except Exception:
            # SHAP 실패 시 피처 값만 표시
            lines = [f"[{ipo_data.get('corp_name', '?')} 입력 데이터]"]
            for col in X.columns[:top_n]:
                lines.append(f"  {col}: {X[col].iloc[0]:.2f}")
            return "\n".join(lines)

    def generate_importance_report(self) -> str:
        """변수 중요도 텍스트 리포트를 생성합니다."""
        importance_df = self.get_feature_importance()

        if importance_df.empty:
            return "변수 중요도 계산 불가"

        # 한국어 변수명 매핑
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

        lines = [
            "=" * 44,
            "  ML 변수 중요도 순위 (SHAP 기반)",
            "=" * 44,
        ]
        total = importance_df["importance"].sum()
        for i, row in importance_df.iterrows():
            name  = korean_names.get(row["feature"], row["feature"])
            pct   = row["importance"] / total * 100 if total > 0 else 0
            bar   = "█" * int(pct / 3)
            lines.append(f"  {i+1:2d}. {name:<16} {pct:5.1f}% {bar}")
        lines.append("=" * 44)

        return "\n".join(lines)
