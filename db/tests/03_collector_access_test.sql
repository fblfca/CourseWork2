-- Проверка прав роли monitor_collector и доступности pg_stat_statements.
-- Роль и расширение создаются скриптом db/03_init_collector.sh при первом
-- запуске Compose; порядок запуска тестов и подключение описаны в README.md.
-- Тест выполняется администратором и не изменяет данные или права.

\set ON_ERROR_STOP on
DO $$
BEGIN
    -- Проверяем минимальные полномочия для предстоящего сбора статистики.
    IF NOT pg_has_role('monitor_collector', 'pg_read_all_stats', 'MEMBER') THEN
        RAISE EXCEPTION 'Роли сборщика недоступна полная статистика';
    END IF;
    IF NOT has_table_privilege('monitor_collector', 'monitoring.query_snapshots', 'INSERT') THEN
        RAISE EXCEPTION 'Роль сборщика не может записывать снимки';
    END IF;
    IF has_table_privilege('monitor_collector', 'retail.products', 'INSERT') THEN
        RAISE EXCEPTION 'Роль сборщика может изменять бизнес-данные';
    END IF;
    IF has_table_privilege('monitor_collector', 'monitoring.detection_rules', 'UPDATE') THEN
        RAISE EXCEPTION 'Роль сборщика может изменять правила';
    END IF;
END $$;

-- Чтение представления выполняется от имени той самой роли сборщика.
SET ROLE monitor_collector;
SELECT count(*) AS visible_statements FROM public.pg_stat_statements;
RESET ROLE;
\echo Проверка доступа сборщика успешно завершена.
