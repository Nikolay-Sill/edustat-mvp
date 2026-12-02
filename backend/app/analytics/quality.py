"""Качество модели прогноза: ROC-AUC и полнота для HIGH (NFR-16), уровни риска (FR-08).

ROC-AUC считается здесь без scikit-learn, через ранги (статистика Манна — Уитни): это вероятность
того, что случайно выбранный «должник» получит от модели более высокую вероятность риска, чем
случайно выбранный успевающий. В ноутбуке результат сверяется с sklearn.metrics.roc_auc_score.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.core.config import get_settings

# Целевые значения NFR-16 и порог активации NFR-17
NFR16_ROC_AUC = 0.80
NFR16_RECALL_HIGH = 0.75
NFR17_MIN_ROC_AUC = 0.80


@dataclass(frozen=True)
class Thresholds:
    """Пороги уровней риска (FR-08): LOW < medium ≤ MEDIUM < high ≤ HIGH."""

    medium: float
    high: float

    @classmethod
    def from_settings(cls) -> "Thresholds":
        settings = get_settings()
        return cls(medium=settings.risk_threshold_medium, high=settings.risk_threshold_high)


def risk_level(probability: float, thresholds: Thresholds | None = None) -> str:
    """Уровень риска по порогам из конфига (по умолчанию LOW < 0,30 ≤ MEDIUM < 0,40 ≤ HIGH)."""
    t = thresholds or Thresholds.from_settings()
    if probability >= t.high:
        return "HIGH"
    return "MEDIUM" if probability >= t.medium else "LOW"


def choose_high_threshold(y_true, y_score, min_recall: float = NFR16_RECALL_HIGH,
                          step: float = 0.05) -> float:
    """Правило выбора порога HIGH, зафиксированное до проверки на отложенной выборке:
    наибольший порог с шагом step, при котором recall для HIGH не ниже min_recall.

    Вызывается только на данных обучения (в ноутбуке — 2013J при модели, обученной на 2013B).
    Если бы порог выбирался на выборке, где потом меряется качество, recall на ней был бы
    подогнан и перестал бы что-либо говорить о будущих семестрах."""
    y = np.asarray(y_true, dtype=int)
    p = np.asarray(y_score, dtype=float)
    for threshold in np.round(np.arange(1 - step, 0, -step), 2):
        if (p[y == 1] >= threshold).mean() >= min_recall:
            return float(threshold)
    return step


def roc_auc(y_true, y_score) -> float:
    y = np.asarray(y_true, dtype=int)
    ranks = pd.Series(np.asarray(y_score, dtype=float)).rank(method="average").to_numpy()
    n_pos, n_neg = int(y.sum()), int(len(y) - y.sum())
    if n_pos == 0 or n_neg == 0:
        raise ValueError("ROC-AUC не определён: в выборке только один класс")
    return float((ranks[y == 1].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def evaluate(y_true, y_score, thresholds: Thresholds | None = None) -> dict:
    """Метрики на отложенной выборке при заданных порогах (по умолчанию — из конфига)."""
    t = thresholds or Thresholds.from_settings()
    y = np.asarray(y_true, dtype=int)
    p = np.asarray(y_score, dtype=float)
    high = p >= t.high
    levels = pd.Series([risk_level(v, t) for v in p]).value_counts(normalize=True)
    return {
        "n": int(len(y)),
        "thresholds": {"medium": t.medium, "high": t.high},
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
