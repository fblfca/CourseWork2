"""Загрузка учебной истории QueryWatch в уже работающий Docker Compose.

Запускается из корня проекта обычным Python. Для пустой сети используется
db/05_seed_retail.sql. Расчёты и хранение выполняются внутри web с помощью
app.metrics, app.ecology и app.vault. Файл передаётся по stdin, пересобирать
образ после изменения сценариев не нужно. Пароли в сценарии отсутствуют.

Группы с отрицательными номерами предшествуют всем реальным замерам.
Повторная загрузка сохраняет правки в интерфейсе, статусы и резервные копии.
"""

import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone


def launch():
    """Заполнить пустую сеть и передать конфигурацию процессу внутри web."""
    root = Path(__file__).resolve().parents[2]
    env_file = root / '.env'
    config = env_file.read_text(encoding='utf-8-sig')
    compose = ['docker', 'compose', 'exec', '-T']
    psql = compose + ['db', 'psql', '-U', 'postgres', '-d', 'coursework', '-v', 'ON_ERROR_STOP=1']
    if subprocess.check_output(psql + ['-Atc', 'SELECT NOT EXISTS (SELECT FROM retail.stores)'],
                               cwd=root).strip() == b't':
        subprocess.run(psql + ['-f', '/project-workload/05_seed_retail.sql'], cwd=root, check=True)

    # Учётная запись для второго окна браузера. Пароль остаётся в локальном .env.
    found = re.search(r'^DEMO_ANALYST_PASSWORD=(.*)$', config, re.M)
    password = found.group(1).strip().strip('"\'') if found else secrets.token_urlsafe(18)
    if not 12 <= len(password) <= 128:
        raise ValueError('Проверьте длину DEMO_ANALYST_PASSWORD в .env (12–128 знаков)')
    if not found:
        with env_file.open('a', encoding='utf-8') as dest:
            dest.write(f'\n# Пароль учебного аналитика demo_analyst\nDEMO_ANALYST_PASSWORD={password}\n')
    subprocess.run(compose + ['-e', 'DEMO_ANALYST_PASSWORD', 'web', 'python', '-', '--container'],
                   input=Path(__file__).read_bytes(), env=dict(os.environ, DEMO_ANALYST_PASSWORD=password),
                   cwd=root, check=True)


# Пять профилей. Цифры моделируют нагрузку сети, SQL здесь не исполняется.
# Колонки каждого профиля: вызовы, суммарные мс, чтение, временная запись.
QUERIES = [
    '/* Демо · Цена */ SELECT price FROM retail.products WHERE sku = $1',
    '/* Демо · Чеки */ SELECT store_id, sum(total_amount) FROM retail.sales GROUP BY store_id',
    '/* Демо · Дефицит */ SELECT store_id, product_id FROM retail.inventory WHERE quantity < $1',
    '/* Демо · Сортировка */ SELECT product_id, sum(quantity) FROM retail.sale_items '
    'GROUP BY product_id ORDER BY sum(quantity) DESC',
    '/* Демо · Категории */ SELECT p.category_id, sum(i.unit_price * i.quantity) '
    'FROM retail.sale_items i JOIN retail.products p ON i.product_id=p.id GROUP BY p.category_id',
]
PROFILES = {
    'quiet': [(300, 12, 0, 0), (3, 21, 0, 0), (8, 24, 2, 0), (1, 8, 0, 0), (2, 18, 0, 0)],
    'sale': [(6000, 480, 0, 0), (8, 96, 3, 0), (30, 90, 8, 0), (2, 50, 0, 12), (3, 180, 9, 0)],
    'peak': [(12000, 960, 0, 0), (5, 100, 0, 0), (40, 240, 512, 0),
             (4, 800, 64, 768), (2, 3200, 128, 0)],
    'after': [(1500, 60, 0, 0), (5, 50, 0, 0), (40, 80, 16, 0), (4, 32, 0, 0), (2, 16, 0, 0)],
}
# Возраст в днях, начало пятиминутки по Москве, профиль, статус события.
DAYS = [
    (105, 10, 'quiet', 'resolved'), (64, 14, 'sale', 'resolved'),
    (38, 17, 'quiet', 'resolved'), (21, 18, 'peak', 'resolved'),
    (14, 18, 'after', 'resolved'), (7, 11, 'sale', 'acknowledged'),
    (4, 15, 'quiet', 'acknowledged'), (3, 18, 'sale', 'acknowledged'),
    (2, 18, 'peak', 'new'), (1, 18, 'after', 'new'),
]
RULES = [
    ('Долгий вызов', 'mean_exec_ms', '>=', 10, 'warning', True),
    ('Нагрузка за интервал', 'total_exec_ms', '>', 100, 'critical', True),
    ('Частые обращения', 'calls_per_minute', '>=', 1000, 'info', True),
    ('Запись временных блоков', 'temp_blks_written', '>', 0, 'warning', True),
    ('Чтение блоков', 'shared_blks_read', '>=', 1, 'info', True),
    ('Проверка всех запросов', 'calls_per_minute', '>', 0, 'info', False),
]
FIRST = -2 * len(DAYS)


def load_sql(db):
    """Сохранить обе точки каждого интервала, выведя события из разностей."""
    from app.collector import LOCK_KEY
    from app.metrics import Counters, Rule, interval_metrics, matches

    db.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK_KEY,))
    existing = db.execute('SELECT count(*) FROM monitoring.collection_batches WHERE id BETWEEN %s AND -1',
                          (FIRST,)).fetchone()[0]
    if existing:
        count = db.execute("""SELECT count(*) FROM monitoring.query_snapshots
                              WHERE batch_id BETWEEN %s AND -1 AND starts_with(query_text, %s)""",
                           (FIRST, '/* Демо · ')).fetchone()[0]
        if existing != -FIRST or count != -FIRST * len(QUERIES):
            raise RuntimeError('Диапазон учебных групп занят или заполнен не полностью')
        print('Учебные интервалы уже загружены.')
        return

    active = []
    for label, metric, op, threshold, severity, enabled in RULES:
        name = 'Демо · ' + label
        row = db.execute('''SELECT id, metric_code, operator, threshold, enabled
                            FROM monitoring.detection_rules WHERE name=%s ORDER BY id LIMIT 1''',
                         (name,)).fetchone()
        if not row:
            row = db.execute('''INSERT INTO monitoring.detection_rules
                (name,metric_code,operator,threshold,severity,enabled) VALUES (%s,%s,%s,%s,%s,%s)
                RETURNING id,metric_code,operator,threshold,enabled''',
                (name, metric, op, threshold, severity, enabled)).fetchone()
        if row[4]:
            active.append(Rule(*row[:4]))

    # Между днями меняется stats_reset. Система не сравнивает разные смены.
    today = datetime.now(timezone(timedelta(hours=3))).replace(minute=0, second=0, microsecond=0)
    for index, (days, hour, profile, status) in enumerate(DAYS):
        start = today.replace(hour=hour) - timedelta(days=days)
        batch = FIRST + index * 2
        for step in (0, 1):
            at = start + timedelta(minutes=5 * step)
            db.execute('''INSERT INTO monitoring.collection_batches(id,captured_at,stats_reset)
                          VALUES (%s,%s,%s)''', (batch + step, at, start))
            for number, (sql, values) in enumerate(zip(QUERIES, PROFILES[profile], strict=True)):
                calls, elapsed, read, temp = values
                before = Counters(10, 5, 0, 0, start)
                current = Counters(10 + calls, 5 + elapsed, read, temp, start) if step else before
                sid = db.execute('''INSERT INTO monitoring.query_snapshots
                    (batch_id,database_id,user_id,query_id,top_level,query_text,calls,total_exec_ms,
                     mean_exec_ms,shared_blks_read,temp_blks_written,stats_since)
                    SELECT %s, oid, (SELECT oid FROM pg_roles WHERE rolname=current_user), %s,
                           true,%s,%s,%s,%s,%s,%s,%s FROM pg_database WHERE datname=current_database()
                    RETURNING id''', (batch + step, -91001 - number, sql, current.calls,
                    current.total_exec_ms, current.total_exec_ms / current.calls,
                    current.shared_blks_read, current.temp_blks_written, start)).fetchone()[0]
                if step:
                    metrics = interval_metrics(before, current, (at - start).total_seconds())
                    for rule in active:
                        if matches(rule, metrics):
                            db.execute('''INSERT INTO monitoring.query_alerts
                                (snapshot_id,rule_id,observed_value,detected_at,status)
                                VALUES (%s,%s,%s,%s,%s)''', (sid, rule.id, metrics[rule.metric_code], at, status))
    print('Добавлено учебных групп:', -FIRST)


# Берём те же поля, что и при экспорте из app.portal. Содержимое хранится
# в зашифрованном каталоге, отдельные JSON с паролями или SQL не создаются.
def export_batch(db, batch):
    from psycopg.rows import dict_row

    with db.cursor(row_factory=dict_row) as cur:
        cur.execute('''SELECT batch_id,database_id,user_id,top_level,query_id::text AS query_id,
                       calls,total_exec_ms,mean_exec_ms,shared_blks_read,temp_blks_written
                       FROM monitoring.query_snapshots WHERE batch_id=%s ORDER BY id''', (batch,))
        content = json.dumps(cur.fetchall(), ensure_ascii=False)
    created = db.execute('SELECT captured_at FROM monitoring.collection_batches WHERE id=%s',
                         (batch,)).fetchone()[0]
    return content, created.timestamp()


def load_reports(db):
    """Добавить отчёты, роли и две проверяемые точки восстановления один раз."""
    from app.ecology import inspect_data, expired
    from app.vault import Vault, account, record

    vault = Vault()
    try:
        with vault.open(True) as data:
            if data.get('demo_history_v1'):
                print('Каталог уже заполнен. Изменения пользователя сохранены.')
                return
            if 'demo_analyst' not in data['users']:
                data['users']['demo_analyst'] = account(os.environ['DEMO_ANALYST_PASSWORD'])
                record(data, 'admin', 'Демо · регистрация demo_analyst')
            # Вторая выгрузка группы -3 совпадает с первой побайтно.
            reports = [
                (-19, 'Годовая сверка', 'Бухгалтерия', 'Контроль'),
                (-17, 'Остатки', 'Склад', 'Снимок'),
                (-15, 'Сверка чеков', 'Бухгалтерия', 'Контроль'),
                (-5, 'Вечерняя смена', 'Кассы', 'Снимок'),
                (-3, 'Вечерняя смена', 'Кассы', 'Снимок'),
                (-3, 'Вечерняя смена', 'Кассы', 'Снимок'),
                (-1, 'После оптимизации', 'Аналитика', 'Контроль'),
            ]
            for index, (batch, title, department, category) in enumerate(reports):
                content, stamp = export_batch(db, batch)
                key = f'demo{index:012d}'
                if key in data['items']:
                    raise RuntimeError('Занят ключ учебного отчёта ' + key)
                created = stamp + index
                repeated = any(item['batch'] == batch for item in data['items'].values())
                row = dict(id=key, series='Демо · ' + title, department=department, category=category,
                           owner='admin', batch=batch, created=created, access=created, modified=created,
                           origin='Копия' if repeated else 'Основной', kind='json', content=content,
                           **inspect_data(content))
                row['archive'] = expired(row, data['policy'], time.time())
                data['items'][key] = row
                record(data, 'admin', 'Демо · выгрузка ' + key, True)
                if index == 3:
                    full = vault.backup(data)
                    print('Полная копия:', full, 'отчётов:', len(vault.recover(full)['items']))
            delta = vault.backup(data, incremental=True)
            print('Инкрементальная копия:', delta, 'отчётов:', len(vault.recover(delta)['items']))
            data['demo_history_v1'] = True
            record(data, 'admin', f'Демо · проверены копии {full} и {delta}')
    finally:
        vault.db.close()


def populate():
    """Сначала фиксируем PostgreSQL, затем отдельно дополняем каталог LMDB."""
    import psycopg

    with psycopg.connect(connect_timeout=5) as db:
        with db.transaction():
            load_sql(db)
        load_reports(db)


# На компьютере нужен только Python. Драйверы и библиотека LMDB есть в web.
if __name__ == '__main__':
    if sys.argv[1:] == ['--container']:
        populate()
    else:
        launch()
