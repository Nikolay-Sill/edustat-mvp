-- Связь с парой нужна для уникальности открытого случая (US-02).
ALTER TABLE analytics.risk_case
    ADD COLUMN student_id INTEGER,
    ADD COLUMN subject_id INTEGER,
    ADD COLUMN dean_decision TEXT,
    ADD COLUMN in_progress_at TIMESTAMPTZ,
    ADD COLUMN reminded_at TIMESTAMPTZ;

UPDATE analytics.risk_case c
SET student_id = p.student_id, subject_id = p.subject_id,
    in_progress_at = CASE WHEN c.status = 'IN_PROGRESS' THEN c.created_at END
FROM analytics.prediction p WHERE p.prediction_id = c.prediction_id;

ALTER TABLE analytics.prediction
    ADD CONSTRAINT uq_prediction_pair UNIQUE (prediction_id, student_id, subject_id);

ALTER TABLE analytics.risk_case
    ALTER COLUMN student_id SET NOT NULL,
    ALTER COLUMN subject_id SET NOT NULL,
    ADD CONSTRAINT fk_case_prediction_pair FOREIGN KEY (prediction_id, student_id, subject_id)
        REFERENCES analytics.prediction (prediction_id, student_id, subject_id);

CREATE UNIQUE INDEX uq_open_risk_case_pair ON analytics.risk_case (student_id, subject_id)
    WHERE status IN ('NEW', 'IN_PROGRESS', 'ESCALATED');

-- Исходы для последующего дообучения. Исход случая сам по себе не равен оценке за экзамен.
CREATE VIEW analytics.risk_case_feedback AS
SELECT c.risk_case_id, c.student_id, c.subject_id, c.prediction_id, p.model_version_id,
       p.risk_probability, p.risk_level, p.created_at AS predicted_at, c.status, c.closed_at
FROM analytics.risk_case c JOIN analytics.prediction p USING (prediction_id)
WHERE c.status IN ('RESOLVED', 'FALSE_POSITIVE');
