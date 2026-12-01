-- =====================================================================
-- EduStat MVP — V3: дополнения для загрузки данных из LMS (этап 2, FR-01 – FR-03)
-- Каждое изменение записано в docs/deviations.md.
-- =====================================================================

-- SyncJob.error_message есть в edustat-openapi.yaml, но не было в БД.
-- Заполняется только для FAILED: причина, по которой синхронизация прервана.
ALTER TABLE integration.sync_job
    ADD COLUMN error_message TEXT NULL;

-- Не больше одной выполняющейся синхронизации на источник: POST /sync-jobs → 409 Conflict.
-- Проверка в коде даёт понятную ошибку, индекс защищает от гонки двух одновременных запросов.
CREATE UNIQUE INDEX uq_sync_job_single_running
    ON integration.sync_job (lms_source) WHERE status = 'RUNNING';

-- В OULAD (studentVle) активность — это число кликов за день по материалу (sum_click).
-- Хранить каждый клик отдельной строкой — в несколько раз больше строк без пользы для метрик,
-- поэтому одна строка activity = агрегат «студент × материал × день», а число действий — здесь.
ALTER TABLE integration.activity
    ADD COLUMN action_count INTEGER NOT NULL DEFAULT 1,
    ADD CONSTRAINT ck_activity_action_count CHECK (action_count > 0);

-- Журнал отбракованных записей (FR-03): запись из LMS не загружена, причина и исходные данные.
CREATE TABLE integration.sync_error (
    sync_error_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sync_job_id    BIGINT       NOT NULL REFERENCES integration.sync_job (sync_job_id),
    lms_record_id  VARCHAR(50)  NULL,
    reason         VARCHAR(50)  NOT NULL,
    payload        JSONB        NULL,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_sync_error_reason CHECK (reason IN
        ('UNKNOWN_STUDENT', 'UNKNOWN_COURSE', 'MISSING_SCORE', 'INVALID_SCORE', 'UNKNOWN_ACTIVITY_TYPE'))
);
CREATE INDEX ix_sync_error_job ON integration.sync_error (sync_job_id);
