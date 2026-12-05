-- Миграция для корректного распознавания сброса отдельного запроса.
-- Применяется после db/02_monitoring_schema.sql, автоматически новым томам
-- через compose.yaml и вручную существующим базам по инструкции в README.md.
-- app.collector сравнивает stats_since последовательных снимков; старые
-- строки с NULL считаются исходной точкой и не создают уведомлений.

BEGIN;
ALTER TABLE monitoring.query_snapshots
    ADD COLUMN IF NOT EXISTS stats_since TIMESTAMPTZ;
-- Повторное применение не изменяет ранее сохранённые снимки.
COMMIT;
