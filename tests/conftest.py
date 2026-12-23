"""Изоляция веб-тестов от рабочих ключей и пользовательского каталога.

Для каждого теста API создаётся отдельный путь LMDB. Настройки PostgreSQL
для интеграционных проверок задаются отдельно в test_api и test_workload_integration.
"""

import secrets

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.api import app


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    # Даже при наличии .env резервные копии останутся внутри tmp_path.
    password = secrets.token_urlsafe(24)
    monkeypatch.setenv('ADMIN_PASSWORD', password)
    monkeypatch.setenv('MONITOR_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('MONITOR_HOME', str(tmp_path / 'catalog'))
    monkeypatch.setenv('BACKUP_HOME', str(tmp_path / 'backups'))
    return {'username': 'admin', 'password': password}


@pytest.fixture
def client(credentials, monkeypatch):
    # Для тестов без обращения к SQL движок создаётся лениво.
    for name in ('API_DATABASE_URL', 'COLLECTOR_DATABASE_URL'):
        monkeypatch.setenv(name, 'postgresql+psycopg://localhost/coursework_test')
    with TestClient(app) as session:
        assert session.post('/api/login', json=credentials).status_code == 200
        yield session
    # Завершение lifespan закрывает файлы LMDB.
