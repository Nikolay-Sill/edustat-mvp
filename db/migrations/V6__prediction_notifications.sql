-- FR-04, FR-07. Сохраняем пять прежних типов и добавляем исходы расчёта прогнозов.
ALTER TABLE notification.notification
    DROP CONSTRAINT ck_notification_type,
    ADD CONSTRAINT ck_notification_type CHECK (type IN (
        'RISK_DETECTED', 'RISK_CASE_OVERDUE', 'RISK_ESCALATED', 'REPORT_READY',
        'SYNC_FAILED', 'PREDICTION_FAILED', 'PREDICTION_COMPLETED'
    ));
