"""Синтетическая модель для API и браузерных тестов прогнозов."""

from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostClassifier

from app.analytics.features import FEATURES


def train_test_model(path: Path) -> None:
    """Маленькая модель на синтетических признаках: риск растёт с пропусками и падает с активностью."""
    rng = np.random.default_rng(7)
    n = 400
    x = pd.DataFrame(rng.uniform(0, 1, (n, len(FEATURES))), columns=FEATURES)
    x["missed_assignments"] = rng.integers(0, 3, n)
    x["actions_14d"] = rng.integers(0, 30, n)
    x["avg_score_pct"] = rng.uniform(0, 100, n)
    logit = 1.5 * x["missed_assignments"] - 0.15 * x["actions_14d"] - 0.02 * (x["avg_score_pct"] - 50)
    y = (rng.uniform(0, 1, n) < 1 / (1 + np.exp(-logit))).astype(int)
    model = CatBoostClassifier(iterations=30, depth=3, verbose=False, random_seed=7,
                               allow_writing_files=False)
    model.fit(x, y)
    model.save_model(str(path / "catboost-9.9.cbm"))
