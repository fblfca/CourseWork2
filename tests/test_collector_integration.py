"""Интеграционная проверка сбора на выделенной учебной базе PostgreSQL 18.

Использует app.collector и SQL-схемы проекта; переменные TEST_DATABASE_URL и
TEST_COLLECTOR_URL задают подключение администратора и роли сборщика. База
обязательно называется coursework_test: тест очищает в ней данные мониторинга
и сбрасывает pg_stat_statements. Без обеих переменных тест пропускается.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.collector import LOCK_KEY, collect_once

ADMIN_URL = os.getenv("TEST_DATABASE_URL")
COLLECTOR_URL = os.getenv("TEST_COLLECTOR_URL")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not ADMIN_URL or not COLLECTOR_URL, reason="Не настроена выделенная тестовая база"
)]


def test_collect_detect_and_handle_resets():
    # Защита от случайного запуска очищающего теста на пользовательской базе.
    assert make_url(ADMIN_URL).database == "coursework_test"
    assert make_url(COLLECTOR_URL).database == "coursework_test"
    admin = create_engine(ADMIN_URL)
    collector = create_engine(COLLECTOR_URL)
    try:
        with admin.begin() as conn:
            conn.execute(text("TRUNCATE monitoring.query_alerts, monitoring.query_snapshots, monitoring.collection_batches, monitoring.detection_rules RESTART IDENTITY CASCADE"))
            conn.execute(text("SELECT pg_stat_statements_reset()"))
            conn.execute(text("""
                INSERT INTO monitoring.detection_rules (name, metric_code, operator, threshold, severity, enabled)
                VALUES ('Тест', 'total_exec_ms', '>=', 0, 'warning', TRUE),
                       ('Выключено', 'total_exec_ms', '>=', 0, 'warning', FALSE)
            """))
            conn.execute(text("SELECT pg_sleep(0.01)"))
        count, alerts = collect_once(collector)
        assert count > 0 and alerts == 0
        with admin.begin() as conn:
            conn.execute(text("SELECT pg_sleep(0.01)"))
        _, alerts = collect_once(collector)
        assert alerts > 0
        with admin.connect() as conn:
            query = conn.execute(text("""
                SELECT s.user_id, s.database_id, s.query_id
                  FROM monitoring.query_alerts a
                  JOIN monitoring.query_snapshots s ON s.id = a.snapshot_id
                 WHERE s.query_text LIKE 'SELECT pg_sleep%' LIMIT 1
            """)).one()
            assert conn.execute(text("SELECT count(*) FROM monitoring.query_alerts WHERE rule_id = 2")).scalar_one() == 0

        # Сбрасываем только один запрос и выполняем его больше раз, чем было
        # раньше: обнаружить сброс по уменьшению calls в этом случае невозможно.
        with admin.begin() as conn:
            conn.execute(text("SELECT pg_stat_statements_reset(CAST(:u AS oid), CAST(:d AS oid), :q)"),
                         {"u": query.user_id, "d": query.database_id, "q": query.query_id})
            for _ in range(5):
                conn.execute(text("SELECT pg_sleep(0.01)"))
        collect_once(collector)
        with admin.connect() as conn:
            assert conn.execute(text("""
                SELECT count(*) FROM monitoring.query_alerts a
                JOIN monitoring.query_snapshots s ON s.id = a.snapshot_id
                WHERE s.batch_id = (SELECT max(id) FROM monitoring.collection_batches)
                  AND s.query_id = :q
            """), {"q": query.query_id}).scalar_one() == 0

        # Общий сброс делает следующую группу исходной точкой для всех записей.
        with admin.begin() as conn:
            conn.execute(text("SELECT pg_stat_statements_reset()"))
            conn.execute(text("SELECT pg_sleep(0.01)"))
        assert collect_once(collector)[1] == 0
    finally:
        collector.dispose()
        admin.dispose()


def test_advisory_lock_prevents_overlapping_collections():
    # Вторая транзакция не должна создавать частично записанную группу.
    assert make_url(ADMIN_URL).database == "coursework_test"
    assert make_url(COLLECTOR_URL).database == "coursework_test"
    admin = create_engine(ADMIN_URL)
    collector = create_engine(COLLECTOR_URL)
    try:
        with admin.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})
            with pytest.raises(RuntimeError, match="Другой сбор"):
                collect_once(collector)
    finally:
        collector.dispose()
        admin.dispose()


# Тест запускается исключительно по явной настройке тестовой базы.
