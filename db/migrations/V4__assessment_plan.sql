-- =====================================================================
-- EduStat MVP — V4: план контроля дисциплины (этап 3, FR-06)
-- Изменение записано в docs/deviations.md.
-- =====================================================================

-- FR-06 требует «долю сданных заданий». В exam_result есть только сданные работы, а чтобы
-- посчитать долю, нужен знаменатель — какие задания и к какому сроку были назначены.
-- План контроля приходит из LMS вместе с цифровым следом (курс публикует его в начале семестра).
CREATE TABLE integration.assessment (
    assessment_id      INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_id         INTEGER      NOT NULL REFERENCES academic.subject (subject_id),
    sync_job_id        BIGINT       NOT NULL REFERENCES integration.sync_job (sync_job_id),
    lms_assessment_id  VARCHAR(50)  NOT NULL,
    assessment_type    VARCHAR(30)  NOT NULL,
    due_at             TIMESTAMPTZ  NOT NULL,
    weight             NUMERIC(5,2) NOT NULL DEFAULT 0,
    CONSTRAINT uq_assessment_lms UNIQUE (lms_assessment_id),         -- защита от дублей (FR-03)
    CONSTRAINT ck_assessment_type CHECK (assessment_type IN ('TEST', 'CONTROL_WORK', 'MIDTERM', 'EXAM')),
    CONSTRAINT ck_assessment_weight CHECK (weight BETWEEN 0 AND 100)
);
CREATE INDEX ix_assessment_subject_due ON integration.assessment (subject_id, due_at);

-- Связь «результат → задание плана»: без неё нельзя понять, какое из назначенных заданий сдано.
-- NULL — результат пришёл без задания в плане (например, у экзамена в LMS не указан срок).
ALTER TABLE integration.exam_result
    ADD COLUMN assessment_id INTEGER NULL REFERENCES integration.assessment (assessment_id);
CREATE INDEX ix_exam_result_assessment ON integration.exam_result (assessment_id);
