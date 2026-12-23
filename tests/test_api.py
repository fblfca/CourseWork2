'''Проверки REST API мониторинга и его работы с PostgreSQL.

Проверяет валидацию и документацию без базы, а операции и расчёт рейтинга —
на отдельном экземпляре через TEST_DATABASE_URL и TEST_COLLECTOR_URL. Как и
tests/test_collector_integration.py, интеграционный тест очищает мониторинг
в базе coursework_test; без переменных окружения он пропускается.
'''

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.api import app


def test_validation_and_openapi(client):
    # Некорректный запрос отклоняется до обращения к базе данных.
    from app.api import db_engine
    app.dependency_overrides[db_engine] = lambda: None
    try:
        assert client.get('/openapi.json').status_code == 200
        assert client.post('/api/rules', json={'name': 'ошибка'}).status_code == 422
        assert client.get('/api/intervals?metric=unknown').status_code == 422
        assert client.get('/api/intervals?limit=999').status_code == 422
        assert client.patch('/api/alerts/1', json={'status': 'invalid'}).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_dashboard_and_local_resources(client):
    # Шаблон и стили доступны локально без подключения к внешним серверам.
    response = client.get('/')
    assert response.status_code == 200 and 'Обзор запросов' in response.text
    assert client.get('/static/dashboard.js').status_code == 200
    assert client.get('/static/dashboard.css').status_code == 200
    assert client.get('/static/editorial.css').status_code == 200
    assert client.get('/static/vendor/bootstrap.min.css').status_code == 200


def test_compose_connection_settings_preserve_passwords(monkeypatch):
    # Спецсимволы паролей не должны менять адрес или имя пользователя.
    from app.api import connection_urls
    monkeypatch.delenv('API_DATABASE_URL', raising=False)
    monkeypatch.delenv('COLLECTOR_DATABASE_URL', raising=False)
    monkeypatch.setenv('PGHOST', 'db')
    monkeypatch.setenv('PGPASSWORD', 'admin@:/#')
    monkeypatch.setenv('COLLECTOR_PASSWORD', 'collector@:/#')
    api_url, collector_url = connection_urls()
    assert api_url.host == collector_url.host == 'db'
    assert api_url.password == 'admin@:/#'
    assert collector_url.password == 'collector@:/#'
    assert collector_url.username == 'monitor_collector'
    monkeypatch.setenv('API_DATABASE_URL', 'postgresql+psycopg://localhost/test')
    with pytest.raises(RuntimeError):
        connection_urls()


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL') or not os.getenv('TEST_COLLECTOR_URL'),
                    reason='Не настроена выделенная тестовая база')
def test_api_on_postgres(monkeypatch, credentials):
    admin_url = os.environ['TEST_DATABASE_URL']
    collector_url = os.environ['TEST_COLLECTOR_URL']
    assert make_url(admin_url).database == 'coursework_test'
    assert make_url(collector_url).database == 'coursework_test'
    monkeypatch.setenv('API_DATABASE_URL', admin_url)
    monkeypatch.setenv('COLLECTOR_DATABASE_URL', collector_url)
    admin = create_engine(admin_url)
    try:
        with admin.begin() as conn:
            conn.execute(text('TRUNCATE monitoring.query_alerts, monitoring.query_snapshots, monitoring.collection_batches, monitoring.detection_rules RESTART IDENTITY CASCADE'))
            # Два последовательных снимка дают 4 выполнения и 120 мс за минуту.
            conn.execute(text("""
                INSERT INTO monitoring.collection_batches (id,captured_at,stats_reset)
                VALUES (1,'2026-01-01 12:00+00','2026-01-01 00:00+00'),
                       (2,'2026-01-01 12:01+00','2026-01-01 00:00+00')
            """))
            conn.execute(text("""
                INSERT INTO monitoring.query_snapshots
                 (batch_id,database_id,user_id,query_id,top_level,query_text,calls,total_exec_ms,mean_exec_ms,shared_blks_read,temp_blks_written,stats_since)
                VALUES (1,1,1,123,true,'SELECT $1',10,100,10,4,2,'2026-01-01 00:00+00'),
                       (2,1,1,123,true,'SELECT $1',14,220,15,10,5,'2026-01-01 00:00+00')
            """))
            conn.execute(text("SELECT setval('monitoring.collection_batches_id_seq', 2)"))
        with TestClient(app) as client:
            assert client.post("/api/login", json=credentials).status_code == 200
            assert client.get('/api/status').json()['extension_installed'] is True
            data = client.get('/api/intervals?metric=mean_exec_ms&start=2026-01-01T12:01:00Z').json()
            assert len(data) == 1 and data[0]['mean_exec_ms'] == 30
            assert data[0]['calls_per_minute'] == 4 and data[0]['query_id'] == '123'
            assert client.get('/api/intervals?minimum=121').json() == []
            assert client.get('/api/snapshots/1').json()['query_id'] == '123'
            assert client.get('/api/snapshots/99999').status_code == 404
            rule = {'name': 'Время', 'metric_code': 'total_exec_ms', 'operator': '>=',
                    'threshold': 10, 'severity': 'warning', 'enabled': True}
            response = client.post('/api/rules', json=rule)
            assert response.status_code == 201
            rule_id = response.json()['id']
            assert client.put(f'/api/rules/{rule_id}', json={**rule, 'threshold': 20}).json()['threshold'] == 20
            assert client.put('/api/rules/99999', json=rule).status_code == 404
            assert len(client.get('/api/rules').json()) == 1
            with admin.begin() as conn:
                conn.execute(text('INSERT INTO monitoring.query_alerts (snapshot_id,rule_id,observed_value) VALUES (2,:id,120)'), {'id': rule_id})
            alerts = client.get('/api/alerts').json()
            assert len(alerts) == 1 and alerts[0]['status'] == 'new'
            assert client.get('/api/alerts?end=2020-01-01T00:00:00Z').json() == []
            assert client.patch(f"/api/alerts/{alerts[0]['id']}", json={'status': 'resolved'}).status_code == 200
            assert client.get('/api/alerts?status=new').json() == []
            assert client.patch('/api/alerts/99999', json={'status': 'new'}).status_code == 404
            assert client.post('/api/collections').status_code == 201
    finally:
        admin.dispose()


# Для тестирования API не требуется запускать HTTP-сервер отдельно.
