"""Настройки приложения: читаются из переменных окружения с префиксом EDUSTAT_ или из backend/.env."""

import secrets
from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config.py → корень репозитория
REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EDUSTAT_", env_file=".env", extra="ignore")

    # Значения по умолчанию совпадают с docker-compose.yml — проект запускается без .env
    database_url: str = "postgresql+psycopg://edustat:edustat@localhost:55432/edustat"
    test_database_url: str = "postgresql+psycopg://edustat:edustat@localhost:55432/edustat_test"
    # При локальном запуске без .env перезапуск процесса аннулирует выданные токены.
    jwt_secret: SecretStr = Field(default_factory=lambda: SecretStr(secrets.token_hex(32)), min_length=32)
    report_dir: Path = REPO_ROOT / "reports_out"
    log_level: str = "INFO"

    # Префикс API из раздела servers в edustat-openapi.yaml
    api_prefix: str = "/api/v1"

    # --- Загрузка из «LMS» на датасете OULAD (этап 2, FR-01 – FR-03) ---
    # Сырые CSV OULAD и подготовленное подмножество (scripts/prepare_oulad.py); обе папки в .gitignore
    oulad_raw_dir: Path = REPO_ROOT / "data" / "raw" / "archive"
    oulad_interim_dir: Path = REPO_ROOT / "data" / "interim"
    # Источник в sync_job.lms_source; другие значения POST /sync-jobs не принимает
    lms_source: str = "oulad"
    # Какие презентации курсов грузим (обоснование выбора — docs/deviations.md)
    oulad_presentations: list[str] = ["DDD-2013J", "DDD-2014J", "AAA-2014J"]
    # Даты в OULAD — номера дней от начала презентации. Реальная дата = начало семестра + день.
    # Сдвиг на текущие учебные годы: 2013J — прошлый год (обучение модели), 2014J — текущий семестр.
    # Весенние презентации (B) нужны только для обучения модели (этап 3) и в БД не грузятся.
    presentation_start: dict[str, date] = {
        "2013B": date(2025, 2, 1), "2013J": date(2025, 9, 1),
        "2014B": date(2026, 2, 1), "2014J": date(2026, 9, 1)}
    # «Сегодня» для исторических данных: LMS отдаёт только записи не позже этой даты, и от неё же
    # считаются окна «за 7/14 дней». 2026-10-30 — 60-й день семестра 2014J (дни 0–59): в этой точке
    # обучена модель прогноза (дата среза, app/analytics/features.py). См. docs/deviations.md
    simulation_date: date = date(2026, 10, 30)

    # --- Модель прогноза (этап 3, NFR-16, NFR-17) ---
    # Обученные модели — в .gitignore; в git попадает только отчёт о качестве (ml/reports)
    model_dir: Path = REPO_ROOT / "ml" / "models"
    # Пороги уровней риска (FR-08): LOW < medium ≤ MEDIUM < high ≤ HIGH. В документации HIGH = 0,60;
    # 0,40 выбрано правилом на данных 2013 (recall для HIGH ≥ 0,75, NFR-16) для модели catboost-1.1 —
    # см. ml/notebooks/train.ipynb и docs/deviations.md. Порог действующей модели — в её отчёте ml/reports
    risk_threshold_medium: float = 0.30
    risk_threshold_high: float = 0.40

    @model_validator(mode="after")
    def _check_thresholds(self) -> "Settings":
        if not 0 < self.risk_threshold_medium < self.risk_threshold_high < 1:
            raise ValueError("Пороги риска: нужно 0 < EDUSTAT_RISK_THRESHOLD_MEDIUM < "
                             "EDUSTAT_RISK_THRESHOLD_HIGH < 1")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
