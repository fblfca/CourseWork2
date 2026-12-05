#!/bin/sh
# Инициализирует pg_stat_statements и роль сборщика при первом создании тома.
# Используется официальным образом PostgreSQL через compose.yaml после
# db/02_monitoring_schema.sql. Пароль берётся из окружения, а не из Git;
# доступ к таблицам monitoring ограничен операциями будущего сборщика.
# Повторно на существующем томе скрипты инициализации не запускаются.

set -eu
: "${COLLECTOR_PASSWORD:?Задайте COLLECTOR_PASSWORD в .env}"

# psql получает пароль через переменную окружения, без подстановки в shell.
psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 <<'SQL'
\getenv collector_password COLLECTOR_PASSWORD
CREATE EXTENSION pg_stat_statements;
CREATE ROLE monitor_collector LOGIN PASSWORD :'collector_password';
GRANT pg_read_all_stats TO monitor_collector;

-- Сборщик видит статистику и правила, записывает снимки и уведомления,
-- но не изменяет бизнес-данные и не управляет настройками правил.
GRANT USAGE ON SCHEMA monitoring TO monitor_collector;
GRANT SELECT, INSERT ON monitoring.collection_batches, monitoring.query_snapshots, monitoring.query_alerts TO monitor_collector;
GRANT SELECT ON monitoring.detection_rules TO monitor_collector;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA monitoring TO monitor_collector;
SQL
# Дальнейшая настройка доступа приложения будет добавлена вместе с API.
