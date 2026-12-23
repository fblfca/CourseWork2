'''Проверка синтетических данных и нагрузки на отдельном экземпляре PostgreSQL.

Сценарий db/05_seed_retail.sql и модуль app.workload проверяются вместе со
сборщиком app.collector и REST API. Нужны TEST_DATABASE_URL и
TEST_COLLECTOR_URL; база должна называться coursework_test и содержать пустую
бизнес-схему. Без переменных окружения тест пропускается. Тест добавляет
данные и правило в тестовую базу, поэтому её нельзя использовать для работы.
'''

import os
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.api import app
from app.collector import collect_once
from app.workload import run_workload


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL') or not os.getenv('TEST_COLLECTOR_URL'),
                    reason='Не настроена выделенная тестовая база')
def test_seed_workload_and_monitoring(monkeypatch, credentials):
    admin_url, collector_url = os.environ['TEST_DATABASE_URL'], os.environ['TEST_COLLECTOR_URL']
    assert make_url(admin_url).database == 'coursework_test'
    assert make_url(collector_url).database == 'coursework_test'
    admin, collector = create_engine(admin_url), create_engine(collector_url)
    try:
        # Сам сценарий проверяет пустоту всех бизнес-таблиц и блокирует записи.
        sql = Path('db/05_seed_retail.sql').read_text(encoding='utf-8')
        with admin.connect() as conn:
            conn.connection.driver_connection.execute(sql)
        with admin.connect() as conn:
            assert conn.execute(text('SELECT count(*) FROM retail.stores')).scalar_one() == 5
            assert conn.execute(text('SELECT count(*) FROM retail.products')).scalar_one() == 400
            assert conn.execute(text('SELECT count(*) FROM retail.sales')).scalar_one() == 2000
            assert conn.execute(text('SELECT count(*) FROM retail.sale_items')).scalar_one() == 6000
            assert conn.execute(text('''
                SELECT count(*) FROM retail.sales s WHERE s.total_amount <>
                (SELECT sum(i.quantity * i.unit_price) FROM retail.sale_items i WHERE i.sale_id = s.id)
            ''')).scalar_one() == 0
        # Повторный запуск запрещён и оставляет данные без изменений.
        with pytest.raises(psycopg.errors.RaiseException, match='пустых бизнес-таблицах'):
            with admin.connect() as conn:
                conn.connection.driver_connection.execute(sql)
        with admin.connect() as conn:
            assert conn.execute(text('SELECT count(*) FROM retail.sales')).scalar_one() == 2000
        with admin.begin() as conn:
            conn.execute(text("INSERT INTO monitoring.detection_rules (name,metric_code,operator,threshold,severity) VALUES ('Тест нагрузки','calls_per_minute','>=',0,'warning')"))
        assert len(run_workload(admin_url, 'all', 1)) == 3
        collect_once(collector)
        assert len(run_workload(admin_url, 'all', 2)) == 6
        assert collect_once(collector)[1] > 0

        # На API проверяется наличие всех трёх контрольных профилей в рейтинге.
        monkeypatch.setenv('API_DATABASE_URL', admin_url)
        monkeypatch.setenv('COLLECTOR_DATABASE_URL', collector_url)
        with TestClient(app) as client:
            assert client.post("/api/login", json=credentials).status_code == 200
            response = client.get('/api/intervals?metric=calls_per_minute&limit=200')
            assert response.status_code == 200
            queries = [item['query_text'] for item in response.json()]
            # PostgreSQL может исключать начальные комментарии из текста запроса.
            for fragment in ('SELECT id, name, price FROM retail.products',
                             'count(*) AS sales_count', 'CROSS JOIN generate_series'):
                assert any(fragment in query for query in queries), fragment
    finally:
        collector.dispose()
        admin.dispose()


# Повторная проверка требует нового пустого тестового экземпляра.
