'''Сбор статистики PostgreSQL и создание уведомлений по интервальным правилам.

Запускается командой python -m app.collector; настройки подключения берутся из
PGHOST, PGPORT, PGDATABASE, PGUSER и PGPASSWORD. Таблицы создаются скриптами
db/02_monitoring_schema.sql и db/04_snapshot_stats_since.sql; вычисления
делегированы app.metrics. Один цикл атомарно сохраняет группу снимков и
уведомления, а блокировка PostgreSQL не допускает параллельных циклов.
'''

from __future__ import annotations

import argparse
import logging
import math
import os
import time

from sqlalchemy import URL, create_engine, text
from sqlalchemy.engine import Connection, Engine

from app.metrics import Counters, Rule, interval_metrics, matches

LOG = logging.getLogger('collector')
LOCK_KEY = 738_210_451


def make_engine() -> Engine:
    '''Создать пул соединений, не помещая пароль в текстовый URL.'''
    password = os.environ.get('PGPASSWORD')
    if not password:
        raise ValueError('Укажите пароль роли сборщика в PGPASSWORD')
    url = URL.create(
        'postgresql+psycopg',
        username=os.getenv('PGUSER', 'monitor_collector'),
        password=password,
        host=os.getenv('PGHOST', '127.0.0.1'),
        port=int(os.getenv('PGPORT', '5432')),
        database=os.getenv('PGDATABASE', 'coursework'),
    )
    return create_engine(url, pool_pre_ping=True, connect_args={'connect_timeout': 5})


def _info(conn: Connection) -> tuple:
    '''Получить маркеры глобального сброса и удаления записей расширения.'''
    return tuple(conn.execute(text('SELECT stats_reset, dealloc FROM public.pg_stat_statements_info')).one())


def _counters(row: dict) -> Counters:
    return Counters(*(row[name] for name in (
        'calls', 'total_exec_ms', 'shared_blks_read', 'temp_blks_written', 'stats_since'
    )))


def collect_once(engine: Engine) -> tuple[int, int]:
    '''Атомарно сохранить снимок текущей базы и вернуть числа снимков и уведомлений.'''
    with engine.begin() as conn:
        # Блокировка действует до конца транзакции и не требует отдельной таблицы.
        if not conn.execute(text('SELECT pg_try_advisory_xact_lock(:key)'), {'key': LOCK_KEY}).scalar_one():
            raise RuntimeError('Другой сбор уже выполняется')
        before = _info(conn)
        rows = [dict(row) for row in conn.execute(text('''
            SELECT dbid AS database_id, userid AS user_id, queryid AS query_id,
                   toplevel AS top_level, COALESCE(query, '[текст недоступен]') AS query_text,
                   calls, total_exec_time AS total_exec_ms, mean_exec_time AS mean_exec_ms,
                   shared_blks_read, temp_blks_written, stats_since
              FROM public.pg_stat_statements
             WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
               AND userid <> (SELECT oid FROM pg_roles WHERE rolname = current_user)
               AND queryid IS NOT NULL
        ''')).mappings()]
        after = _info(conn)
        if before != after:
            raise RuntimeError('Статистика изменилась во время съёмки; цикл будет повторён')
        captured_at = conn.execute(text('SELECT clock_timestamp()')).scalar_one()

        # Используется именно предыдущая группа: пропавшая запись не сравнивается
        # со старым снимком через произвольное число пропущенных интервалов.
        previous_batch = conn.execute(text('''
            SELECT id, captured_at, stats_reset FROM monitoring.collection_batches
            ORDER BY id DESC LIMIT 1
        ''')).mappings().first()
        batch_id = conn.execute(text('''
            INSERT INTO monitoring.collection_batches (captured_at, stats_reset)
            VALUES (:captured_at, :stats_reset) RETURNING id
        '''), {'captured_at': captured_at, 'stats_reset': after[0]}).scalar_one()
        if rows:
            conn.execute(text('''
                INSERT INTO monitoring.query_snapshots
                    (batch_id, database_id, user_id, query_id, top_level, query_text,
                     calls, total_exec_ms, mean_exec_ms, shared_blks_read, temp_blks_written, stats_since)
                VALUES (:batch_id, :database_id, :user_id, :query_id, :top_level, :query_text,
                        :calls, :total_exec_ms, :mean_exec_ms, :shared_blks_read, :temp_blks_written, :stats_since)
            '''), [{**row, 'batch_id': batch_id} for row in rows])

        # Сброс всей статистики и первый снимок не дают достоверных интервалов.
        if previous_batch is None or after[0] is None or previous_batch['stats_reset'] != after[0]:
            return len(rows), 0
        seconds = (captured_at - previous_batch['captured_at']).total_seconds()
        old_rows = conn.execute(text('''
            SELECT database_id, user_id, query_id, top_level, calls, total_exec_ms,
                   shared_blks_read, temp_blks_written, stats_since
              FROM monitoring.query_snapshots WHERE batch_id = :batch_id
        '''), {'batch_id': previous_batch['id']}).mappings()
        key_names = ('database_id', 'user_id', 'query_id', 'top_level')
        old = {tuple(row[name] for name in key_names): _counters(row) for row in old_rows}
        rules = [Rule(**row) for row in conn.execute(text('''
            SELECT id, metric_code, operator, threshold FROM monitoring.detection_rules WHERE enabled
        ''')).mappings()]
        current_ids = {
            tuple(row[name] for name in key_names): row['id']
            for row in conn.execute(text('''
                SELECT id, database_id, user_id, query_id, top_level
                  FROM monitoring.query_snapshots WHERE batch_id = :batch_id
            '''), {'batch_id': batch_id}).mappings()
        }
        alerts = []
        for row in rows:
            key = tuple(row[name] for name in key_names)
            if key not in old:
                continue
            metrics = interval_metrics(old[key], _counters(row), seconds)
            if metrics is not None:
                alerts.extend({'snapshot_id': current_ids[key], 'rule_id': rule.id,
                               'observed_value': metrics[rule.metric_code]}
                              for rule in rules if matches(rule, metrics))
        if alerts:
            conn.execute(text('''
                INSERT INTO monitoring.query_alerts (snapshot_id, rule_id, observed_value)
                VALUES (:snapshot_id, :rule_id, :observed_value)
            '''), alerts)
        return len(rows), len(alerts)


def main() -> int:
    '''Выполнить один цикл или запускать циклы с фиксированной паузой.'''
    parser = argparse.ArgumentParser(description='Сбор статистики PostgreSQL')
    parser.add_argument('--once', action='store_true', help='выполнить один цикл и завершиться')
    parser.add_argument('--interval', type=float, default=60, help='пауза между циклами в секундах')
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error('интервал должен быть положительным')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        engine = make_engine()
    except (ValueError, TypeError) as error:
        LOG.error('Ошибка настройки: %s', error)
        return 1
    try:
        while True:
            try:
                snapshots, alerts = collect_once(engine)
                LOG.info('Сохранено снимков: %s; уведомлений: %s', snapshots, alerts)
            except Exception as error:
                # Текст SQL и параметры могут содержать запросы и секреты: не пишем их в журнал.
                LOG.error('Сбор не выполнен (%s). Проверьте подключение, расширение и миграции.', type(error).__name__)
                if args.once:
                    return 1
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        LOG.info('Сбор остановлен')
        return 0
    finally:
        engine.dispose()


if __name__ == '__main__':
    raise SystemExit(main())
