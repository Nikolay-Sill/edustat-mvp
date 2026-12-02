"""Реестр версий модели (FR-10, NFR-17). Активация через интерфейс (FR-11) — вне MVP,
версия регистрируется и переключается скриптом scripts/register_model.py."""

from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.analytics.models import ModelVersion
from app.analytics.quality import NFR17_MIN_ROC_AUC


class ModelQualityError(ValueError):
    """NFR-17: версию с ROC-AUC ниже 0,80 нельзя активировать."""


def register_model_version(session: Session, algorithm: str, version: str, roc_auc: float,
                           activate: bool = False) -> ModelVersion:
    """Записывает версию в analytics.model_version; повторная регистрация возвращает существующую.

    Проверка NFR-17 сделана дважды: здесь — чтобы дать понятную ошибку, и ограничением
    ck_model_active_quality в БД — чтобы её нельзя было обойти прямым UPDATE.
    """
    # NUMERIC(4,3): отбрасываем знаки сами (вниз), чтобы 0,7996 не округлилось в БД до «проходных» 0,800
    auc = Decimal(str(roc_auc)).quantize(Decimal("0.001"), rounding=ROUND_DOWN)
    if activate and auc < Decimal(str(NFR17_MIN_ROC_AUC)):
        raise ModelQualityError(
            f"ROC-AUC {roc_auc:.4f} ниже {NFR17_MIN_ROC_AUC:.2f}: версию нельзя активировать (NFR-17)")

    model = session.scalars(select(ModelVersion).filter_by(algorithm=algorithm, version=version)).first()
    if model is None:
        model = ModelVersion(algorithm=algorithm, version=version, roc_auc=auc, is_active=False)
        session.add(model)
        session.flush()
    if activate and not model.is_active:
        # Активной может быть только одна версия (uq_model_version_single_active): сначала снять флаг
        session.execute(update(ModelVersion).where(ModelVersion.is_active).values(is_active=False))
        session.flush()
        model.is_active = True
    session.commit()
    return model
