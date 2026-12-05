-- Проверка структуры мониторинга, связей и ограничений на PostgreSQL.
-- Запускается через psql после db/02_monitoring_schema.sql; инструкция в README.md.
-- Данные в конце откатываются, однако значения последовательностей изменятся.
-- Скрипт проверяет модель хранения, а не ещё не реализованный сборщик.

\set ON_ERROR_STOP on
BEGIN;
DO $$
DECLARE
    v_batch BIGINT;
    v_snapshot BIGINT;
    v_rule BIGINT;
BEGIN
    -- Сохраняем один снимок и срабатывание правила в связанной цепочке.
    INSERT INTO monitoring.collection_batches DEFAULT VALUES RETURNING id INTO v_batch;
    INSERT INTO monitoring.query_snapshots
        (batch_id, database_id, user_id, query_id, top_level, query_text,
         calls, total_exec_ms, mean_exec_ms, shared_blks_read, temp_blks_written)
    VALUES (v_batch, 1, 2, -3, TRUE, 'SELECT $1', 10, 50, 5, 2, 0)
    RETURNING id INTO v_snapshot;
    INSERT INTO monitoring.detection_rules (name, metric_code, operator, threshold, severity)
    VALUES ('Медленный запрос', 'mean_exec_ms', '>=', 4, 'warning') RETURNING id INTO v_rule;
    INSERT INTO monitoring.query_alerts (snapshot_id, rule_id, observed_value)
    VALUES (v_snapshot, v_rule, 5);

    -- Неверные значения должны приводить к ошибкам соответствующих ограничений.
    BEGIN
        INSERT INTO monitoring.detection_rules (name, metric_code, operator, threshold, severity)
        VALUES ('Ошибка', 'unknown', '>', 1, 'warning');
        RAISE EXCEPTION 'Неизвестная метрика не была отклонена';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO monitoring.detection_rules (name, metric_code, operator, threshold, severity)
        VALUES ('Ошибка', 'mean_exec_ms', '>', 'NaN', 'warning');
        RAISE EXCEPTION 'Некорректный порог не был отклонён';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO monitoring.query_alerts (snapshot_id, rule_id, observed_value)
        VALUES (v_snapshot, v_rule, 5);
        RAISE EXCEPTION 'Дублирующее уведомление не было отклонено';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    BEGIN
        DELETE FROM monitoring.collection_batches WHERE id = v_batch;
        RAISE EXCEPTION 'Удаление связанной группы снимков не было отклонено';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        UPDATE monitoring.query_snapshots SET calls = -1 WHERE id = v_snapshot;
        RAISE EXCEPTION 'Отрицательное количество вызовов не было отклонено';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
END $$;

-- Сохраняем схему, но удаляем тестовые данные откатом транзакции.
ROLLBACK;
\echo Проверка схемы мониторинга успешно завершена.
