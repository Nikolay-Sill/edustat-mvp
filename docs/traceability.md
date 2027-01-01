# Трассировка требований EduStat

Источник — [таблица 3.1, с. 8–10](specs/EduStat_проектная_документация.pdf#page=8).
Из 25 FR у 20 есть реализация в пределах MVP, для FR-23 проверяется только замена SSO. Остальные четыре отложены.
Ограничения указаны в строках и в [журнале решений](deviations.md). Префикс [API](specs/edustat-openapi.yaml) — `/api/v1`.
У фоновых операций приведены точки запуска или чтения результата. Тесты внутренних расчётов могут обращаться к модулю напрямую.

| FR | Что проверяем в MVP | Метод API | Модуль | Примеры автотестов |
|---|---|---|---|---|
| FR-01 | Инкрементальная загрузка без расписания | `POST /sync-jobs` | [integration](../backend/app/integration) | [test_incremental_sync_loads_only_new_days](../backend/tests/test_integration.py#L218) |
| FR-02 | Ручной запуск и журнал | `POST, GET /sync-jobs` | [integration](../backend/app/integration) | [test_start_sync_returns_202_running_then_success](../backend/tests/test_integration.py#L162), [test_sync_journal_filters_by_status_and_paginates](../backend/tests/test_integration.py#L309) |
| FR-03 | Сопоставление, дедупликация и журнал ошибок | `POST /sync-jobs` | [integration](../backend/app/integration) | [test_loaded_records_are_mapped_to_contingent](../backend/tests/test_integration.py#L173), [test_repeated_sync_does_not_create_duplicates](../backend/tests/test_integration.py#L208), [test_rejected_records_go_to_sync_error](../backend/tests/test_integration.py#L232) |
| FR-04 | Уведомление о сбое в кабинете | `POST /sync-jobs, GET /notifications` | [integration](../backend/app/integration), [notifications](../backend/app/notifications) | [test_failed_sync_is_logged_without_partial_data](../backend/tests/test_integration.py#L243), [test_stale_running_job_does_not_block_new_sync](../backend/tests/test_integration.py#L275) |
| FR-05 | Справочники и закрепления, запись скриптом seed | `GET /groups, GET /subjects, GET /students, GET /students/{student_id}` | [academic](../backend/app/academic), [scripts](../backend/scripts) | [test_seed_is_idempotent](../backend/tests/test_academic.py#L110), [test_subjects_filter_by_group_uses_staff_subject](../backend/tests/test_academic.py#L100), [test_student_card](../backend/tests/test_academic.py#L63) |
| FR-06 | Метрики по паре студент и дисциплина | `POST /sync-jobs (расчёт), GET /groups/{group_id}/metrics (агрегат)` | [analytics](../backend/app/analytics) | [test_scores_and_submitted_share](../backend/tests/test_analytics.py#L81), [test_activity_windows_7_and_14_days_and_drop](../backend/tests/test_analytics.py#L66) |
| FR-07 | Прогноз по затронутым парам | `POST /sync-jobs, POST /predictions/recalculate` | [integration](../backend/app/integration), [analytics](../backend/app/analytics) | [test_sync_creates_prediction_for_every_pair](../backend/tests/test_predictions.py#L96), [test_incremental_sync_recalculates_only_affected_students](../backend/tests/test_predictions.py#L106), [test_recalculate_returns_202_with_task_id_and_respects_scope](../backend/tests/test_predictions.py#L298) |
| FR-08 | Настраиваемые пороги | `GET /risk-groups` | [analytics](../backend/app/analytics) | [test_risk_level_uses_thresholds_from_config](../backend/tests/test_predictions.py#L128) |
| FR-09 | Три фактора SHAP для сотрудника | `GET /students/{student_id}/predictions, GET /risk-groups` | [analytics](../backend/app/analytics) | [test_each_prediction_has_three_factors_with_codes_and_units](../backend/tests/test_predictions.py#L170), [test_top_factors_prefer_risk_raising_and_skip_missing_values](../backend/tests/test_predictions.py#L200) |
| FR-10 | История с версией модели | `GET /students/{student_id}/predictions` | [analytics](../backend/app/analytics) | [test_prediction_history_with_model_version](../backend/tests/test_predictions.py#L215) |
| FR-12 | Группа риска, фильтры и сортировка | `GET /risk-groups` | [analytics](../backend/app/analytics) | [test_teacher_scope](../backend/tests/test_access.py#L102), [test_forbidden](../backend/tests/test_access.py#L120), [test_risk_fields](../backend/tests/test_access.py#L138), [test_filter_and_sort](../backend/tests/test_access.py#L149) |
| FR-13 | HIGH открывает случай и уведомляет в кабинете | `POST /sync-jobs, GET /risk-cases, GET /notifications, PATCH /notifications/{notification_id}` | [risk_cases](../backend/app/risk_cases), [notifications](../backend/app/notifications) | [test_high_and_notifications](../backend/tests/test_risk_cases.py#L73), [test_unique_open_pair](../backend/tests/test_risk_cases.py#L173) |
| FR-14 | Статус, мера и комментарий | `GET, PATCH /risk-cases/{risk_case_id}` | [risk_cases](../backend/app/risk_cases) | [test_matrix](../backend/tests/test_risk_cases.py#L28), [test_escalation](../backend/tests/test_risk_cases.py#L101) |
| FR-15 | Передача с комментарием | `PATCH /risk-cases/{risk_case_id}` | [risk_cases](../backend/app/risk_cases) | [test_escalation](../backend/tests/test_risk_cases.py#L101) |
| FR-16 | Решение деканата и архив | `GET /risk-cases, PATCH /risk-cases/{risk_case_id}` | [risk_cases](../backend/app/risk_cases) | [test_escalation](../backend/tests/test_risk_cases.py#L101), [test_dean_archive](../backend/tests/test_stage7.py#L77) |
| FR-17 | Ложное срабатывание и выборка для дообучения | `PATCH /risk-cases/{risk_case_id}, представление risk_case_feedback` | [risk_cases](../backend/app/risk_cases) | [test_false_positive](../backend/tests/test_risk_cases.py#L135) |
| FR-18 | Дашборд, распределение и динамика | `GET /groups/{group_id}/metrics` | [analytics](../backend/app/analytics), [frontend](../frontend) | [test_group_metrics](../backend/tests/test_predictions.py#L393), [test_weekly_metrics](../backend/tests/test_stage7.py#L117) |
| FR-21 | Фоновые XLSX, уведомление и скачивание | `POST /reports, GET /reports/{report_id}, GET /reports/{report_id}/file, GET /notifications` | [reporting](../backend/app/reporting), [notifications](../backend/app/notifications) | [test_accepted_before_generation](../backend/tests/test_stage7.py#L197), [test_faculty_report](../backend/tests/test_stage7.py#L218), [test_retention](../backend/tests/test_stage7.py#L258) |
| FR-22 | Поиск по ФИО и почте | `GET /students?search=…` | [academic](../backend/app/academic) | [test_search](../backend/tests/test_stage7.py#L45) |
| FR-23 | Локальный вход вместо SSO | `POST /auth/login, GET /auth/me` | [auth](../backend/app/auth) | [test_login](../backend/tests/test_access.py#L33), [test_protected_routes](../backend/tests/test_access.py#L55), [test_profile](../backend/tests/test_stage7.py#L25) |
| FR-24 | Три роли и закрепления | `Все защищённые методы, GET /auth/me` | [auth](../backend/app/auth), [core](../backend/app/core) | [test_role_access](../backend/tests/test_access_matrix.py#L79), [test_contract_roles](../backend/tests/test_access_matrix.py#L47), [test_teacher_scope](../backend/tests/test_access.py#L102), [test_forbidden](../backend/tests/test_access.py#L120) |

[Браузерные проверки](../frontend/tests/stage7.spec.ts) дополняют API для дашборда, поиска, отчётов, архива и управления.
[Итоги по US-01–03 и NFR-01](test-results.md).

## За границами MVP

| FR | Что исключено и почему | Основание |
|---|---|---|
| FR-01 | Нет запуска каждые 6 часов. Изменения загружает мок-коннектор при ручном запуске. | [Этап 2](../ROADMAP.md#этап-2-загрузка-данных-из-lms) |
| FR-04, FR-13 | Нет почтовой доставки. В FR-04 канал не задан, требование покрывает SYNC_FAILED. В FR-13 прямо требуются оба канала, покрыт один. | [Решения 26, 38](deviations.md) |
| FR-11 | Переключение версии через интерфейс и управляемый откат отложены. Активация доступна скриптом. | [Границы MVP](../ROADMAP.md#вне-mvp-осознанно) |
| FR-19 | Сводная аналитика деканата отложена после группового дашборда, несмотря на приоритет M. | [Приоритеты](../ROADMAP.md#вне-mvp-осознанно) |
| FR-20 | Кабинет студента имеет приоритет S. Поэтому факторы FR-09 видят сотрудники, а в FR-24 отсутствует четвёртая роль. | [Приоритеты](../ROADMAP.md#вне-mvp-осознанно) |
| FR-21 | Из двух форматов оставлен XLSX для US-03. PDF отложен. | [Решение 31](deviations.md) |
| FR-23 | Вузовский SSO требует внешнего провайдера. Локальный JWT не подтверждает OIDC. | [Решение 23](deviations.md) |
| FR-25 | Аудит просмотров и изменений отложен. Журнал синхронизаций охватывает только задания загрузки. | [Границы MVP](../ROADMAP.md#вне-mvp-осознанно) |
