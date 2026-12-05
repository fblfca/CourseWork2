-- Модель хранения мониторинга запросов PostgreSQL 18.
-- Дополняет бизнес-схему db/01_retail_schema.sql и используется будущим
-- сборщиком, API и интерфейсом. Сценарий db/tests/02_monitoring_schema_test.sql
-- проверяет связи и ограничения; порядок запуска описан в README.md.
-- Создаётся один раз в пустой базе; существующие таблицы не изменяются.

BEGIN;
CREATE SCHEMA monitoring;

-- Группа фиксирует общий момент съёмки и глобальный сброс статистики.
-- Значение stats_reset помогает будущему сборщику исключать интервалы,
-- пересекающие сброс pg_stat_statements; NULL означает неизвестное время.
CREATE TABLE monitoring.collection_batches (
    id BIGSERIAL PRIMARY KEY,
    captured_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    stats_reset TIMESTAMPTZ
);

-- Ключ запроса включает базу, роль и признак верхнего уровня: одного
-- query_id недостаточно для различения строк pg_stat_statements.
CREATE TABLE monitoring.query_snapshots (
    id BIGSERIAL PRIMARY KEY,
    batch_id BIGINT NOT NULL REFERENCES monitoring.collection_batches(id),
    database_id OID NOT NULL,
    user_id OID NOT NULL,
    query_id BIGINT NOT NULL,
    top_level BOOLEAN NOT NULL,
    query_text TEXT NOT NULL,
    calls BIGINT NOT NULL CHECK (calls >= 0),
    total_exec_ms DOUBLE PRECISION NOT NULL CHECK (total_exec_ms >= 0 AND total_exec_ms < 'Infinity'::double precision),
    mean_exec_ms DOUBLE PRECISION NOT NULL CHECK (mean_exec_ms >= 0 AND mean_exec_ms < 'Infinity'::double precision),
    shared_blks_read BIGINT NOT NULL CHECK (shared_blks_read >= 0),
    temp_blks_written BIGINT NOT NULL CHECK (temp_blks_written >= 0),
    UNIQUE (batch_id, database_id, user_id, query_id, top_level)
);

-- Пороговые значения относятся к интервалу между снимками, а не к
-- накопленному среднему времени из pg_stat_statements.
CREATE TABLE monitoring.detection_rules (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    metric_code VARCHAR(32) NOT NULL CHECK (metric_code IN
        ('mean_exec_ms', 'total_exec_ms', 'calls_per_minute', 'shared_blks_read', 'temp_blks_written')),
    operator VARCHAR(2) NOT NULL CHECK (operator IN ('>', '>=')),
    threshold DOUBLE PRECISION NOT NULL CHECK (threshold >= 0 AND threshold < 'Infinity'::double precision),
    severity VARCHAR(16) NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    enabled BOOLEAN NOT NULL DEFAULT TRUE
);

-- Уведомление ссылается на конечный снимок интервала и сработавшее правило.
-- Уникальность пары предотвращает повторную запись того же срабатывания.
CREATE TABLE monitoring.query_alerts (
    id BIGSERIAL PRIMARY KEY,
    snapshot_id BIGINT NOT NULL REFERENCES monitoring.query_snapshots(id),
    rule_id BIGINT NOT NULL REFERENCES monitoring.detection_rules(id),
    observed_value DOUBLE PRECISION NOT NULL CHECK (observed_value >= 0 AND observed_value < 'Infinity'::double precision),
    detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    status VARCHAR(16) NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'acknowledged', 'resolved')),
    UNIQUE (snapshot_id, rule_id)
);

-- Индексы помогают находить историю запроса и уведомления по времени.
CREATE INDEX query_snapshots_identity_idx ON monitoring.query_snapshots
    (database_id, user_id, query_id, top_level, batch_id);
CREATE INDEX collection_batches_captured_at_idx ON monitoring.collection_batches (captured_at);
CREATE INDEX query_alerts_detected_at_idx ON monitoring.query_alerts (detected_at);
COMMIT;
