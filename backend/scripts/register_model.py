"""Регистрация версии модели в analytics.model_version (этап 3, FR-10, NFR-17).

Запуск из папки backend после ноутбука ml/notebooks/train.ipynb:
    python -m scripts.register_model                    # catboost-1.1, без активации
    python -m scripts.register_model --activate         # активировать (только если ROC-AUC ≥ 0,80)
    python -m scripts.register_model --version 1.0      # другая версия

ROC-AUC берётся из отчёта ml/reports/<алгоритм>-<версия>.json, который сохраняет ноутбук, —
то есть из замера на отложенной выборке, а не вводится руками. Активация через интерфейс (FR-11) —
вне MVP, поэтому версия переключается этим скриптом.
"""

import argparse
import json
import sys

from app.analytics.registry import ModelQualityError, register_model_version
from app.core.config import REPO_ROOT, get_settings
from app.core.db import get_sessionmaker

REPORTS_DIR = REPO_ROOT / "ml" / "reports"


def main() -> None:
    parser = argparse.ArgumentParser(description="Регистрация версии модели (NFR-17)")
    parser.add_argument("--algorithm", default="catboost")
    parser.add_argument("--version", default="1.1")
    parser.add_argument("--activate", action="store_true", help="сделать версию активной")
    args = parser.parse_args()

    name = f"{args.algorithm}-{args.version}"
    report = json.loads((REPORTS_DIR / f"{name}.json").read_text(encoding="utf-8"))
    if not (get_settings().model_dir / f"{name}.cbm").exists():
        sys.exit(f"Нет файла модели {name}.cbm: сначала выполните ml/notebooks/train.ipynb")
    roc_auc = report["metrics_test"]["roc_auc"]

    with get_sessionmaker()() as session:
        try:
            model = register_model_version(session, args.algorithm, args.version, roc_auc, args.activate)
        except ModelQualityError as exc:
            sys.exit(f"Отказ: {exc}")
    state = "активна" if model.is_active else "не активна"
    print(f"Версия {name}: model_version_id={model.model_version_id}, ROC-AUC={model.roc_auc}, {state}")


if __name__ == "__main__":
    main()
