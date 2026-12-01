"""Настройки приложения: читаются из переменных окружения с префиксом EDUSTAT_ или из backend/.env."""

from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config.py → корень репозитория
REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EDUSTAT_", env_file=".env", extra="ignore")

    # Значения по умолчанию совпадают с docker-compose.yml — проект запускается без .env
    database_url: str = "postgresql+psycopg://edustat:edustat@localhost:55432/edustat"
    test_database_url: str = "postgresql+psycopg://edustat:edustat@localhost:55432/edustat_test"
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
    presentation_start: dict[str, date] = {"2013J": date(2025, 9, 1), "2014J": date(2026, 9, 1)}
    # «Сегодня» для исторических данных: LMS отдаёт только записи не позже этой даты, и от неё же
    # считаются окна «за 7/14/30 дней». 2026-11-30 — 90-й день семестра 2014J. См. docs/deviations.md
    simulation_date: date = date(2026, 11, 30)


@lru_cache
def get_settings() -> Settings:
    return Settings()
