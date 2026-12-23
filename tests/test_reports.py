"""Проверки разграничения прав и жизненного цикла отчётов app.portal.

Файлы и ключи создаются через conftest.py. Вместо рабочей базы передаётся
заранее определённый результат запроса к monitoring.query_snapshots. Проверка
восстановления проходит через те же маршруты, что и страница reports.html.
"""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from app.api import app
from app.ecology import DAY, assess, inspect_data

REPORT = dict(series='Нагрузка', category='Снимок', department='ИТ')


def test_permissions(client, credentials):
    client.post('/logout')
    assert client.get('/api/rules').status_code == 401
    assert client.get('/docs').url.path == '/login'
    invalid = client.post('/api/login', json=dict(username='admin', password='tooShort'))
    assert invalid.status_code == 422 and 'tooShort' not in invalid.text
    analyst = {**credentials, 'username': 'reader'}
    assert client.post('/api/register', json=analyst).status_code == 201
    assert client.post('/api/login', json=analyst).json()['role'] == 'analyst'
    assert client.post('/api/collections').status_code == 403
    page = client.get('/reports')
    assert page.status_code == 200 and 'Изменить полномочия' not in page.text
    assert client.post('/api/reports', json=REPORT).status_code == 403
    assert client.get('/about').status_code == 200
    assert client.put('/api/roles/reader?role=admin').status_code == 403
    client.post('/api/login', json=credentials)
    assert client.put('/api/roles/admin?role=analyst').status_code == 409
    assert client.put('/api/roles/reader?role=admin').status_code == 200
    assert client.post('/api/login', json=analyst).json()['role'] == 'admin'


@pytest.fixture
def capture(client, monkeypatch):
    # Фиксированный исходный снимок позволяет воспроизвести дубликат побайтно.
    db = Mock()
    db.execute.return_value.mappings.return_value.all.return_value = [
        dict(query_id='-2', batch_id=7, calls=4, total_exec_ms=120, mean_exec_ms=30)]
    monkeypatch.setattr(app.state.db, 'connect', lambda: nullcontext(db))
    return lambda: client.post('/api/reports', json=REPORT).json()['id']


def test_retention_and_overlaps(client, capture):
    key, second = capture(), capture()
    url = '/api/reports/' + key
    assert client.get(url).json()[0]['calls'] == 4
    assert client.delete(url + '?confirm=true').status_code == 409
    with app.state.vault.open(True) as data:
        items = data['items']
        now = items[second]['created']
        t = assess(items.values(), data['policy'], now + 31 * DAY)['totals']
        assert t['duplicate'] == .5 and t['expired'] == 1
        assert t['potential']['bytes'] == t['volume']
        items[key]['created'] -= 31 * DAY
    assert 'Архив' in client.get('/reports').text
    assert client.delete(url).status_code == 409
    assert client.delete(url + '?confirm=true').status_code == 200
    assert client.get(url).status_code == 404
    assert client.get('/api/reports/' + second).status_code == 200


def test_backup_chain(client, capture):
    first = capture()
    path = '/api/backups/'
    assert client.post(path + 'delta').status_code == 409
    full = client.post(path + 'full').json()['name']
    second = capture()
    client.put('/api/reports/' + first, json={**REPORT, 'series': 'Правка'})
    delta = client.post(path + 'delta').json()['name']
    assert client.post(path + 'verify?name=' + delta).json()['count'] == 2
    assert client.post(path + 'restore?name=' + full).status_code == 409
    assert client.post(path + 'restore?confirm=true&name=' + full).json()['count'] == 1
    assert client.get('/api/reports/' + second).status_code == 404
    assert client.post(path + 'restore?confirm=true&name=' + delta).json()['count'] == 2
    assert 'Правка' in client.get('/reports').text
    # Повреждение родительского файла делает дельту непригодной для восстановления.
    (app.state.vault.copies / (full + '.qwb')).write_bytes(b'broken')
    assert client.post(path + 'restore?confirm=true&name=' + delta).status_code == 409
    assert client.get('/api/reports/' + second).status_code == 200


def test_quality():
    result = inspect_data('[{},{"query_id":2,"calls":-1,"total_exec_ms":3},'
                          '{"query_id":2,"calls":2,"total_exec_ms":4,"mean_exec_ms":1}]')
    assert result['bad'] == 3
    assert result['invalid'] == result['missing'] == result['anomaly'] == 1
    # Некорректная структура документа отличается от пропуска значения в строке.
    with pytest.raises(ValueError):
        inspect_data('{}')
