"""
ml/weight_optimizer.py — 스코어카드 배점 자동 최적화 모듈

역할:
  - 실제 수익률 데이터를 바탕으로 현재 배점이 최적인지 검증
  - 데이터 기반으로 각 항목의 최적 가중치를 제안
  - "의무확약 비율이 실제로 가장 중요한가, 아니면 유통물량인가?"에 답변

최적화 방법:
  Ridge 회귀로 각 원본 변수의 계수를 학습하고,
  양수 계수의 상대적 크기를 배점 가중치로 변환합니다.
  (선형 모델이므로 해석이 명확하고 샘플 수에 덜 민감)

주요 함수:
  - optimize()              : 최적 가중치 계산
  - compare_with_current()  : 현재 배점 vs 최적 배점 비교
  - suggest_update()        : 큰 차이가 있을 때 업데이트 제안
  - apply_suggested()       : config.py의 배점 실제 수정 (확인 후)
"""

import logging
from typing import Optional

import numpy as np
import pandas as pd

from config import SCORECARD_WEIGHTS

logger = logging.getLogger(__name__)

# 최적화 대상 원본 5개 변수 (파생 변수 제외)
CORE_FEATURES = [
    "institutional_competition",
    "lockup_ratio",
    "float_ratio",         # 역방향: 낮을수록 좋음
    "offer_price_position",
    "kosdaq_5d_momentum",
]

# 현재 배점 (config.py 기준)
CURRENT_WEIGHTS = {
    "institutional_competition": 25,
    "lockup_ratio":              25,
    "float_ratio":               20,
    "offer_price_position":      15,
    "kosdaq_5d_momentum":        15,
}


class WeightOptimizer:
    """스코어카드 배점 최적화 클래스."""

    def optimize(
        self,
        X: Optional[pd.DataFrame] = None,
        y: Optional[pd.Series]    = None,
    ) -> dict:
        """
        실제 수익률 데이터로 Ridge 회귀를 학습하고
        각 변수의 최적 가중치를 계산합니다.

        Args:
            X, y: None이면 DB에서 자동 로드

        Returns:
            {
                "optimized_weights": {변수명: 최적 배점},
                "r2_score":          설명력,
                "n_samples":         사용 데이터 수,
                "feature_coefficients": 원시 회귀 계수,
            }
        """
        from sklearn.linear_model import Ridge
        from sklearn.preprocessing import StandardScaler
        from sklearn.model_selection import TimeSeriesSplit, cross_val_score

        if X is None:
            from ml.feature_engineering import prepare_training_data
            X_full, y, _ = prepare_training_data()
            # 핵심 5개 변수만 사용
            available = [c for c in CORE_FEATURES if c in X_full.columns]
            X = X_full[available].fillna(X_full[available].median())
        else:
            available = [c for c in CORE_FEATURES if c in X.columns]
            X = X[available].fillna(X[available].median())

        n = len(y)
        if n < 30:
            raise ValueError(f"최적화에 필요한 데이터 부족: {n}건 (최소 30건)")

        # 표준화 (변수 간 스케일 차이 제거)
        scaler   = StandardScaler()
        X_scaled = scaler.fit_transform(X)

        # Ridge 회귀로 안정적 계수 추정
        model = Ridge(alpha=1.0)
        tscv  = TimeSeriesSplit(n_splits=min(5, n // 20))
        r2_cv = cross_val_score(model, X_scaled, y, cv=tscv, scoring="r2").mean()

        model.fit(X_scaled, y)
        coefs = dict(zip(available, model.coef_))

        logger.info("배점 최적화: R²=%.3f, 계수=%s", r2_cv, {k: f"{v:.2f}" for k, v in coefs.items()})

        # 가중치 변환
        # float_ratio는 역방향이므로 계수 부호를 반전
        adjusted_coefs = {}
        for feat, coef in coefs.items():
            if feat == "float_ratio":
                adjusted_coefs[feat] = -coef   # 낮을수록 좋으므로 음수 → 양수
            else:
                adjusted_coefs[feat] = coef

        # 양수 계수만 사용해 100점 비례 배분
        positive_coefs = {k: max(v, 0) for k, v in adjusted_coefs.items()}
        total_coef     = sum(positive_coefs.values())

        if total_coef <= 0:
            logger.warning("모든 계수가 음수 — 최적화 신뢰도 낮음")
            return {
                "optimized_weights":     CURRENT_WEIGHTS.copy(),
                "r2_score":              r2_cv,
                "n_samples":             n,
                "feature_coefficients":  coefs,
                "warning":               "계수 부호 이상 — 현재 배점 유지 권장",
            }

        optimized = {}
        for feat in available:
            raw_weight = positive_coefs.get(feat, 0) / total_coef * 100
            # 최소 5점 보장, 5점 단위 반올림
            optimized[feat] = max(5, round(raw_weight / 5) * 5)

        # 합계를 100으로 보정
        total = sum(optimized.values())
        if total != 100:
            largest = max(optimized, key=optimized.get)
            optimized[largest] += (100 - total)

        return {
            "optimized_weights":    optimized,
            "r2_score":             r2_cv,
            "n_samples":            n,
            "feature_coefficients": coefs,
        }

    def compare_with_current(self, optimized_weights: dict) -> pd.DataFrame:
        """
        현재 배점과 최적화된 배점을 비교합니다.

        Returns:
            비교 DataFrame
        """
        korean = {
            "institutional_competition": "기관 경쟁률",
            "lockup_ratio":              "의무확약 비율",
            "float_ratio":               "유통가능 물량",
            "offer_price_position":      "공모가 위치",
            "kosdaq_5d_momentum":        "시장 모멘텀",
        }
        rows = []
        for feat in CORE_FEATURES:
            current  = CURRENT_WEIGHTS.get(feat, 0)
            optimal  = optimized_weights.get(feat, current)
            diff     = optimal - current
            rows.append({
                "변수":         korean.get(feat, feat),
                "현재 배점":    current,
                "최적 배점":    optimal,
                "차이":         diff,
                "변경 방향":    "상향" if diff > 0 else ("하향" if diff < 0 else "유지"),
            })

        return pd.DataFrame(rows)

    def suggest_update(
        self,
        optimized_weights: Optional[dict] = None,
        threshold: int = 10,
    ) -> str:
        """
        현재 배점과 최적 배점의 차이가 threshold 이상인 항목에 대해
        업데이트를 제안하는 리포트를 생성합니다.

        Args:
            optimized_weights: optimize() 결과 (None이면 자동 계산)
            threshold:         변경 제안 최소 차이 (기본 10점)

        Returns:
            제안 문자열
        """
        if optimized_weights is None:
            try:
                result = self.optimize()
                optimized_weights = result["optimized_weights"]
                r2 = result.get("r2_score", 0)
                n  = result.get("n_samples", 0)
            except Exception as e:
                return f"최적화 실패: {e}"
        else:
            r2, n = None, None

        comparison = self.compare_with_current(optimized_weights)
        significant = comparison[comparison["차이"].abs() >= threshold]

        lines = [
            "=" * 48,
            "  스코어카드 배점 최적화 제안",
            "=" * 48,
        ]
        if n:
            lines.append(f"  기반 데이터: {n}건 | 모델 R²: {r2:.3f}")
        lines.append("")

        if significant.empty:
            lines.append(f"  현재 배점이 최적에 가깝습니다 (±{threshold}점 이내)")
            lines.append("  유지 권장")
        else:
            lines.append(f"  ±{threshold}점 이상 차이 항목:")
            lines.append("")
            for _, row in significant.iterrows():
                arrow = "↑" if row["차이"] > 0 else "↓"
                lines.append(
                    f"  {row['변수']:<16}: "
                    f"{row['현재 배점']}점 → {row['최적 배점']}점 "
                    f"({arrow}{abs(row['차이'])}점)"
                )
            lines.append("")
            lines.append("  적용 방법: python main.py ml-apply-weights")
            lines.append("  (config.py의 SCORECARD_WEIGHTS 자동 수정)")

        lines.append("=" * 48)
        return "\n".join(lines)

    def apply_suggested(self, optimized_weights: dict) -> None:
        """
        최적화된 배점을 config.py에 실제로 적용합니다.
        반드시 사용자 확인 후 호출해야 합니다.

        적용 후 기존 스코어와 비교하려면:
          python main.py backtest  (적용 전)
          → 적용 후 재실행 비교

        Args:
            optimized_weights: {변수명: 새 배점} dict
        """
        config_path = __import__("pathlib").Path(__file__).parent.parent / "config.py"

        with open(config_path, "r", encoding="utf-8") as f:
            content = f.read()

        # 각 항목의 weight 값 수정
        import re
        for feat, new_weight in optimized_weights.items():
            # "institutional_competition": { ... "weight": 25, 패턴 탐색
            pattern = rf'("{feat}"[^{{]*?"weight"\s*:\s*)(\d+)'
            replacement = rf'\g<1>{new_weight}'
            content, n = re.subn(pattern, replacement, content, count=1)
            if n:
                logger.info("배점 수정: %s → %d점", feat, new_weight)

        with open(config_path, "w", encoding="utf-8") as f:
            f.write(content)

        logger.info("config.py 배점 업데이트 완료")
        print("config.py 배점이 업데이트되었습니다.")
        print("변경 내용을 확인하려면: python main.py history 실행 후 비교하세요.")
