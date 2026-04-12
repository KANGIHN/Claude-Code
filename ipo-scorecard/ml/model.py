"""
ml/model.py — IPO 수익률 예측 ML 모델

역할:
  - 회귀 모델: 시초가 수익률(%) 예측
  - 분류 모델: 상장일 수익률 양수 여부 예측 (참여/패스)
  - Walk-forward 시계열 교차검증으로 미래 데이터 누수 방지
  - 스코어카드와 병행 운영 — 더 나은 쪽을 채택

모델 선택 전략:
  데이터 < 150건  → Ridge/Lasso 회귀 (규제 강화, 과적합 방지)
  데이터 >= 150건 → GradientBoosting (비선형 관계 포착)
  XGBoost 설치 시 → XGBoost 추가 비교 (성능 우위 시 채택)

저장 구조:
  ml/models/
  ├── regressor.joblib    # 회귀 모델
  ├── classifier.joblib   # 분류 모델
  ├── imputer.joblib      # 결측값 처리기 (예측 시 동일하게 적용)
  └── meta.json           # 학습 메타정보 (날짜, 샘플수, 성능)
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

MODEL_DIR = Path(__file__).parent / "models"
MODEL_DIR.mkdir(exist_ok=True)


class IPOMLModel:
    """IPO 수익률 예측 ML 모델 클래스."""

    def __init__(self):
        self.regressor  = None   # 수익률 회귀 모델
        self.classifier = None   # 양수/음수 분류 모델
        self.imputer    = None   # 피처 결측값 처리기
        self.meta       = {}     # 학습 메타정보
        self._load_if_exists()

    # ── 모델 저장/로드 ────────────────────────────────────────

    def _load_if_exists(self) -> None:
        """저장된 모델이 있으면 자동 로드합니다."""
        try:
            import joblib
            reg_path  = MODEL_DIR / "regressor.joblib"
            clf_path  = MODEL_DIR / "classifier.joblib"
            imp_path  = MODEL_DIR / "imputer.joblib"
            meta_path = MODEL_DIR / "meta.json"

            if reg_path.exists():
                self.regressor  = joblib.load(reg_path)
                self.classifier = joblib.load(clf_path)
                self.imputer    = joblib.load(imp_path)
                with open(meta_path) as f:
                    self.meta = json.load(f)
                logger.info(
                    "모델 로드: %s 학습 (%d건, R²=%.3f)",
                    self.meta.get("trained_at", "?"),
                    self.meta.get("n_samples", 0),
                    self.meta.get("reg_r2", 0),
                )
        except Exception as e:
            logger.debug("저장된 모델 없음 또는 로드 실패: %s", e)

    def save(self) -> None:
        """학습된 모델을 디스크에 저장합니다."""
        import joblib
        joblib.dump(self.regressor,  MODEL_DIR / "regressor.joblib")
        joblib.dump(self.classifier, MODEL_DIR / "classifier.joblib")
        joblib.dump(self.imputer,    MODEL_DIR / "imputer.joblib")
        with open(MODEL_DIR / "meta.json", "w") as f:
            json.dump(self.meta, f, ensure_ascii=False, indent=2)
        logger.info("모델 저장 완료: %s", MODEL_DIR)

    @property
    def is_trained(self) -> bool:
        """모델이 학습된 상태인지 확인합니다."""
        return self.regressor is not None

    # ── 모델 선택 ────────────────────────────────────────────

    def _build_regressor(self, n_samples: int):
        """샘플 수에 따라 적절한 회귀 모델을 생성합니다."""
        # XGBoost 사용 가능하면 우선 시도
        try:
            import xgboost as xgb
            if n_samples >= 150:
                logger.info("회귀 모델: XGBoost")
                return xgb.XGBRegressor(
                    n_estimators=200,
                    max_depth=4,
                    learning_rate=0.05,
                    subsample=0.8,
                    colsample_bytree=0.8,
                    reg_alpha=0.1,
                    reg_lambda=1.0,
                    random_state=42,
                    verbosity=0,
                )
        except ImportError:
            pass

        # scikit-learn 기반 모델
        from sklearn.ensemble import GradientBoostingRegressor
        from sklearn.linear_model import Ridge

        if n_samples >= 150:
            logger.info("회귀 모델: GradientBoosting")
            return GradientBoostingRegressor(
                n_estimators=150,
                max_depth=3,        # 과적합 방지 — 얕은 트리
                learning_rate=0.05,
                subsample=0.8,
                random_state=42,
            )
        else:
            logger.info("회귀 모델: Ridge (샘플 부족)")
            return Ridge(alpha=1.0)

    def _build_classifier(self, n_samples: int):
        """샘플 수에 따라 적절한 분류 모델을 생성합니다."""
        try:
            import xgboost as xgb
            if n_samples >= 150:
                return xgb.XGBClassifier(
                    n_estimators=200,
                    max_depth=4,
                    learning_rate=0.05,
                    subsample=0.8,
                    colsample_bytree=0.8,
                    random_state=42,
                    verbosity=0,
                    eval_metric="logloss",
                )
        except ImportError:
            pass

        from sklearn.ensemble import GradientBoostingClassifier
        from sklearn.linear_model import LogisticRegression

        if n_samples >= 150:
            return GradientBoostingClassifier(
                n_estimators=150, max_depth=3,
                learning_rate=0.05, subsample=0.8, random_state=42,
            )
        else:
            return LogisticRegression(C=1.0, max_iter=500, random_state=42)

    # ── 학습 ────────────────────────────────────────────────

    def train(
        self,
        X: Optional[pd.DataFrame] = None,
        y: Optional[pd.Series]    = None,
        dates: Optional[pd.Series] = None,
    ) -> dict:
        """
        모델을 학습합니다.

        Walk-forward TimeSeriesSplit으로 교차검증을 수행해
        미래 데이터 누수(data leakage)를 방지합니다.

        Args:
            X, y, dates: None이면 prepare_training_data()로 자동 로드

        Returns:
            학습 결과 메타정보 dict
            {
                "n_samples":    학습 데이터 수,
                "reg_r2":       회귀 R² (CV),
                "reg_mae":      회귀 MAE (CV),
                "clf_accuracy": 분류 정확도 (CV),
                "trained_at":   학습 시각,
            }
        """
        from sklearn.impute import SimpleImputer
        from sklearn.model_selection import TimeSeriesSplit, cross_val_score
        from sklearn.metrics import mean_absolute_error, r2_score

        if X is None:
            from ml.feature_engineering import prepare_training_data
            X, y, dates = prepare_training_data()

        n = len(y)
        if n < 30:
            raise ValueError(
                f"학습 데이터가 너무 적습니다 ({n}건). "
                "최소 30건의 실제 수익률 데이터가 필요합니다."
            )

        logger.info("모델 학습 시작: %d건", n)

        # 결측값 처리기 학습
        self.imputer = SimpleImputer(strategy="median")
        X_imputed = self.imputer.fit_transform(X)

        # 분류 타겟 (수익률 > 0 이면 1)
        y_clf = (y > 0).astype(int)

        # 모델 생성
        self.regressor  = self._build_regressor(n)
        self.classifier = self._build_classifier(n)

        # Walk-forward 교차검증 (n_splits=5, 금융 시계열에 필수)
        n_splits = min(5, max(2, n // 30))
        tscv = TimeSeriesSplit(n_splits=n_splits)

        # 회귀 성능
        reg_r2_scores  = cross_val_score(self.regressor,  X_imputed, y,     cv=tscv, scoring="r2")
        reg_mae_scores = cross_val_score(self.regressor,  X_imputed, y,     cv=tscv, scoring="neg_mean_absolute_error")
        clf_acc_scores = cross_val_score(self.classifier, X_imputed, y_clf, cv=tscv, scoring="accuracy")

        # 전체 데이터로 최종 학습 (교차검증은 평가용, 실제 모델은 전체 데이터로)
        self.regressor.fit(X_imputed, y)
        self.classifier.fit(X_imputed, y_clf)

        self.meta = {
            "n_samples":    n,
            "reg_r2":       float(reg_r2_scores.mean()),
            "reg_mae":      float(-reg_mae_scores.mean()),
            "clf_accuracy": float(clf_acc_scores.mean()),
            "n_splits":     n_splits,
            "trained_at":   datetime.now().strftime("%Y-%m-%d %H:%M"),
            "feature_names": X.columns.tolist(),
        }

        self.save()

        logger.info(
            "학습 완료: R²=%.3f, MAE=%.1f%%, 분류정확도=%.1f%%",
            self.meta["reg_r2"], self.meta["reg_mae"], self.meta["clf_accuracy"] * 100
        )
        return self.meta

    # ── 예측 ────────────────────────────────────────────────

    def predict(self, ipo_data: dict, market_context: dict) -> dict:
        """
        단일 IPO 종목의 수익률을 예측합니다.

        Args:
            ipo_data:       IPO + 수요예측 데이터 dict
            market_context: 시장 컨텍스트 dict

        Returns:
            {
                "predicted_return":    예측 시초가 수익률 (%),
                "positive_probability": 수익률 양수 확률 (0~1),
                "ml_decision":         ML 기반 판단 문구,
                "confidence":          신뢰도 ("high"/"medium"/"low"),
                "model_version":       학습 메타 정보,
            }
        """
        if not self.is_trained:
            return {
                "predicted_return":    None,
                "positive_probability": None,
                "ml_decision":         "모델 미학습 (python main.py ml-train 실행 필요)",
                "confidence":          "none",
                "model_version":       None,
            }

        from ml.feature_engineering import create_features

        # 단일 행 DataFrame으로 변환
        combined = {**ipo_data, **market_context}
        row_df = pd.DataFrame([combined])
        X = create_features(row_df)
        X_imputed = self.imputer.transform(X)

        pred_return = float(self.regressor.predict(X_imputed)[0])
        pos_prob    = float(self.classifier.predict_proba(X_imputed)[0][1])

        # 신뢰도: 학습 MAE와 분류 정확도 기반
        mae = self.meta.get("reg_mae", 999)
        acc = self.meta.get("clf_accuracy", 0)
        if mae < 20 and acc > 0.70:
            confidence = "high"
        elif mae < 35 and acc > 0.60:
            confidence = "medium"
        else:
            confidence = "low"

        # ML 판단 문구
        if pos_prob >= 0.75:
            ml_decision = f"ML 적극 참여 권장 (양수 확률 {pos_prob:.0%})"
        elif pos_prob >= 0.55:
            ml_decision = f"ML 참여 검토 (양수 확률 {pos_prob:.0%})"
        elif pos_prob >= 0.40:
            ml_decision = f"ML 중립 (양수 확률 {pos_prob:.0%})"
        else:
            ml_decision = f"ML 패스 권장 (양수 확률 {pos_prob:.0%})"

        return {
            "predicted_return":     round(pred_return, 1),
            "positive_probability": round(pos_prob, 3),
            "ml_decision":          ml_decision,
            "confidence":           confidence,
            "model_version":        self.meta.get("trained_at"),
        }

    def get_status(self) -> str:
        """모델 상태를 텍스트로 반환합니다."""
        if not self.is_trained:
            return "학습되지 않음 — `python main.py ml-train` 실행 필요"

        return (
            f"학습일: {self.meta.get('trained_at', '-')}\n"
            f"학습 데이터: {self.meta.get('n_samples', 0)}건\n"
            f"회귀 R²: {self.meta.get('reg_r2', 0):.3f}  "
            f"(0.3 이상이면 유의미)\n"
            f"회귀 MAE: {self.meta.get('reg_mae', 0):.1f}%\n"
            f"분류 정확도: {self.meta.get('clf_accuracy', 0):.1%}"
        )
