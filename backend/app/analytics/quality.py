"""Качество модели прогноза: ROC-AUC и полнота для HIGH (NFR-16), уровни риска (FR-08).

ROC-AUC считается здесь без scikit-learn, через ранги (статистика Манна — Уитни): это вероятность
того, что случайно выбранный «должник» получит от модели более высокую вероятность риска, чем
случайно выбранный успевающий. В ноутбуке результат сверяется с sklearn.metrics.roc_auc_score.
"""

import numpy as np
import pandas as pd

# Пороги уровней риска (FR-08, раздел 3 документации). На этапе 4 они переедут в конфиг
MEDIUM_THRESHOLD = 0.30
HIGH_THRESHOLD = 0.60

# Целевые значения NFR-16 и порог активации NFR-17
NFR16_ROC_AUC = 0.80
NFR16_RECALL_HIGH = 0.75
NFR17_MIN_ROC_AUC = 0.80


def risk_level(probability: float) -> str:
    """LOW — меньше 0,30; MEDIUM — 0,30–0,59; HIGH — 0,60 и выше."""
    if probability >= HIGH_THRESHOLD:
        return "HIGH"
    return "MEDIUM" if probability >= MEDIUM_THRESHOLD else "LOW"


def roc_auc(y_true, y_score) -> float:
    y = np.asarray(y_true, dtype=int)
    ranks = pd.Series(np.asarray(y_score, dtype=float)).rank(method="average").to_numpy()
    n_pos, n_neg = int(y.sum()), int(len(y) - y.sum())
    if n_pos == 0 or n_neg == 0:
        raise ValueError("ROC-AUC не определён: в выборке только один класс")
    return float((ranks[y == 1].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def evaluate(y_true, y_score) -> dict:
    """Метрики на отложенной выборке. Порог HIGH фиксирован требованием FR-08 и не подбирается."""
    y = np.asarray(y_true, dtype=int)
    p = np.asarray(y_score, dtype=float)
    high = p >= HIGH_THRESHOLD
    levels = pd.Series([risk_level(v) for v in p]).value_counts(normalize=True)
    return {
        "n": int(len(y)),
        "positive_rate": round(float(y.mean()), 4),
        "roc_auc": round(roc_auc(y, p), 4),
        # recall для HIGH: какая доля реальных «должников» попала в HIGH
        "recall_high": round(float(high[y == 1].mean()), 4),
        # precision для HIGH: какая доля HIGH — реальные «должники» (цена ложных тревог)
        "precision_high": round(float(y[high].mean()), 4) if high.any() else None,
        "level_share": {lvl: round(float(levels.get(lvl, 0.0)), 4) for lvl in ("LOW", "MEDIUM", "HIGH")},
    }


def meets_nfr16(metrics: dict) -> bool:
    return metrics["roc_auc"] >= NFR16_ROC_AUC and metrics["recall_high"] >= NFR16_RECALL_HIGH
