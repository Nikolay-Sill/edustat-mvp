# EduStat MVP

Прототип информационной системы аналитики успеваемости обучающихся **EduStat**.
Реализован по собственной проектной документации (требования, UML/IDEF0/DFD,
модель данных, OpenAPI 3.0) — см. папку `docs/`.

> Это **MVP-прототип**, а не промышленная система: реализованы требования
> с приоритетом M из ядра сценария «прогноз → группа риска → работа со случаем».
> Отклонения от целевой архитектуры перечислены ниже и в `docs/deviations.md`.

## Что умеет MVP

| Сценарий | Требования |
|---|---|
| Загрузка цифрового следа из «LMS» (мок-коннектор на датасете OULAD), журнал синхронизаций | FR-01, FR-02, FR-03 |
| Справочники групп, студентов, дисциплин, преподавателей и закреплений | FR-05 |
| Метрики студента, ML-прогноз задолженности, уровни риска, история прогнозов, 3 главных фактора | FR-06 – FR-10 |
| Группа риска с фильтрами; преподаватель видит только свои группы | FR-12, FR-24 |
| Случай риска: статусы, мера поддержки, передача в деканат, ложное срабатывание | FR-13 – FR-17 |
| Дашборд группы, поиск студента, фоновый отчёт в XLSX | FR-18, FR-21, FR-22 |

## Стек

| Слой | Целевая архитектура (документация) | MVP |
|---|---|---|
| Сервисы | 7 микросервисов, Java + Python | Модульный монолит на Python 3.12 + FastAPI |
| Связь сервисов | Apache Kafka | Вызовы между модулями + фоновые задачи |
| Данные | PostgreSQL 16, база на сервис, MinIO | PostgreSQL 16, одна база, схемы по модулям; файлы на диске |
| Безопасность | Keycloak, SSO (OAuth 2.0 / OIDC) | JWT-логин по паролю, роли из `academic.staff` |
| ML | CatBoost + MLflow | CatBoost + SHAP, модель в файле, версия в `analytics.model_version` |
| Клиент | React + TypeScript + ECharts | React + TypeScript + ECharts (или Streamlit как запасной вариант) |
| Инфраструктура | Kubernetes, GitLab CI/CD, Prometheus | Docker Compose, GitHub Actions (линтер + тесты) |

## Структура репозитория

```
edustat-mvp/
├── README.md
├── ROADMAP.md                  # план по этапам с привязкой к FR
├── docker-compose.yml          # PostgreSQL 16 + автоприменение миграций
├── db/
│   ├── migrations/
│   │   ├── V1__init_schema.sql     # 11 таблиц из Рисунка 6.1 (= edustat_schema.sql)
│   │   └── V2__mvp_extensions.sql  # факторы прогноза, уведомления, отчёты, пользователи
│   └── queries/edustat_queries.sql # проверочные запросы из раздела 6.3
├── backend/
│   ├── app/
│   │   ├── core/           # конфиг, подключение к БД, ошибки RFC 7807, пагинация
│   │   ├── auth/           # логин, JWT, проверка ролей и закреплений (FR-24)
│   │   ├── academic/       # справочники (FR-05), поиск студента (FR-22)
│   │   ├── integration/    # мок-коннектор LMS, sync_job, очистка данных (FR-01–03)
│   │   ├── analytics/      # метрики, прогноз, уровни риска, факторы (FR-06–10)
│   │   ├── risk_cases/     # группа риска и случаи риска (FR-12–17)
│   │   ├── notifications/  # уведомления в кабинете (FR-13)
│   │   └── reporting/      # дашборд группы, отчёт XLSX (FR-18, FR-21)
│   └── tests/acceptance/   # тесты по критериям приёмки US-01 – US-03
├── ml/
│   ├── notebooks/          # EDA и обучение модели на OULAD
│   └── models/             # обученные модели (в .gitignore)
├── data/raw/               # сюда кладётся OULAD (в .gitignore)
├── frontend/               # React-клиент
├── load-tests/             # сценарии k6
└── docs/
    ├── specs/              # проектная документация, edustat-openapi.yaml, диаграммы
    └── deviations.md       # журнал отклонений от спецификации
```

## Запуск

Нужны Docker и Python 3.12. Команды — из корня репозитория.

```bash
# 1. База: PostgreSQL 16 на порту 55432, миграции V1 и V2 применяются при первом запуске
docker compose up -d db

# 2. Backend
cd backend
python -m venv .venv
.venv/Scripts/activate          # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"          # для обучения модели (этап 3): pip install -e ".[dev,ml]"
cp .env.example .env            # необязательно: значения по умолчанию совпадают с docker-compose.yml

# 3. Справочники и 30 демо-студентов (повторный запуск не создаёт дублей)
python -m scripts.seed

# 4. Данные «LMS» (этап 2): CSV OULAD лежат в data/raw/archive
python -m scripts.prepare_oulad       # подмножество DDD-2013J, DDD-2014J, AAA-2014J → data/interim
python -m scripts.import_contingent   # студенты (синтетические ФИО) и группы из OULAD

# 5. Модель прогноза (этап 3): обучение и замер качества — в ноутбуке, затем регистрация версии
jupyter nbconvert --to notebook --execute --inplace ../ml/notebooks/train.ipynb   # ~1 мин
python -m scripts.register_model --activate   # catboost-1.1 → analytics.model_version (только при ROC-AUC ≥ 0,80)

# 6. API: Swagger UI — http://localhost:8000/docs
uvicorn app.main:app --reload
# Синхронизация: POST /api/v1/sync-jobs {"lms_source": "oulad"} → 202, журнал — GET /api/v1/sync-jobs

# 7. Тесты: создают отдельную базу edustat_test и прогоняют на ней миграции
pytest
```

Миграции из `db/migrations` применяются автоматически только при создании тома БД.
Если база уже была создана раньше, примените новые миграции вручную, например:
`docker compose exec -T db psql -U edustat -d edustat -f - < db/migrations/V4__assessment_plan.sql`.
После V4 один раз выполните полную синхронизацию (`POST /sync-jobs` с `"updated_from": "2020-01-01T00:00:00Z"`):
она загрузит план контроля и свяжет с ним уже загруженные оценки.

Если порт 55432 занят, задайте другой: `EDUSTAT_DB_PORT=55433 docker compose up -d db`
и тот же порт в `EDUSTAT_DATABASE_URL` / `EDUSTAT_TEST_DATABASE_URL` в `backend/.env`.

> **Пока без авторизации.** Спецификация требует JWT для всех методов, а преподаватель
> должен видеть только свои группы (FR-24). Это реализуется на этапе 5; до него методы открыты.

## Данные

Используется открытый датасет **OULAD** (Open University Learning Analytics Dataset,
лицензия CC BY 4.0). Персональные данные в нём обезличены; ФИО и e-mail для интерфейса
генерируются синтетически. Сопоставление таблиц — в `ROADMAP.md`, этап 2.

Даты OULAD — дни от начала курса; они переводятся в реальные даты от начала семестра
(`EDUSTAT_PRESENTATION_START`), а «сегодня» для исторических данных задаёт
`EDUSTAT_SIMULATION_DATE` (по умолчанию 2026-10-30, 60-й день семестра — дата среза модели).
Подробнее — `docs/deviations.md`, пп. 2–9, 12–13.
Пороги уровней риска — `EDUSTAT_RISK_THRESHOLD_MEDIUM` (0,30) и `EDUSTAT_RISK_THRESHOLD_HIGH` (0,40, п. 16).

## Модель прогноза (этап 3)

Признаки — метрики FR-06 и 4 дополнительных признака из `backend/app/analytics/features.py`: один код
для ноутбука обучения и для сервиса. Обучение — на презентациях OULAD 2013, проверка — на 2014,
признаки по первым 60 дням курса; набор признаков и порог HIGH выбираются только по данным 2013.

| Версия | Признаки | Порог HIGH | ROC-AUC (2014) | recall HIGH (2014) | Статус |
|---|---|---|---|---|---|
| `catboost-1.0` | 9 (FR-06) | 0,60 | 0,7996 | 0,532 | не активна (NFR-17) |
| `catboost-1.1` | 13 | 0,40 | **0,8020** | **0,7455** | **активна** |

NFR-16 выполнено частично: ROC-AUC ≥ 0,80, recall для HIGH ниже цели на 0,0045. Разбор — в выводе
ноутбука `ml/notebooks/train.ipynb` и в `docs/deviations.md`, пп. 14–17.
