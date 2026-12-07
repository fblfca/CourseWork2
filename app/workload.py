'''Контрольные запросы к синтетической базе торговой сети.

Запускается вручную командой python -m app.workload после db/05_seed_retail.sql.
Использует отдельное подключение WORKLOAD_DATABASE_URL, чтобы роль сборщика из
app.collector не исключила тестовые запросы из мониторинга. Запросы только
читают retail; числа повторений ограничены. Инструкция приведена в README.md.
'''

from __future__ import annotations

import argparse
import os
import time

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError


# Профили различаются объёмом чтения и группировки, но не гарантируют конкретное
# время выполнения: оно зависит от PostgreSQL, кэша и оборудования.
QUERIES = {
    'quick': text('''
        /* coursework_workload_quick */
        SELECT id, name, price FROM retail.products WHERE sku = :sku
    '''),
    'summary': text('''
        /* coursework_workload_summary */
        SELECT s.store_id, count(*) AS sales_count, sum(s.total_amount) AS revenue
        FROM retail.sales s JOIN retail.stores st ON st.id = s.store_id
        GROUP BY s.store_id ORDER BY revenue DESC
    '''),
    'heavy': text('''
        /* coursework_workload_heavy */
        SELECT s.store_id, p.category_id, sum(i.quantity * i.unit_price) AS turnover
        FROM retail.sales s JOIN retail.sale_items i ON i.sale_id = s.id
        JOIN retail.products p ON p.id = i.product_id
        CROSS JOIN generate_series(1, 20) AS repetition(n)
        GROUP BY s.store_id, p.category_id ORDER BY turnover DESC
    '''),
}


def run_workload(url: str, profile: str, cycles: int) -> list[tuple[str, float]]:
    '''Выполнить выбранные запросы и вернуть время каждого вызова в миллисекундах.'''
    engine = create_engine(url, pool_pre_ping=True, connect_args={'connect_timeout': 5})
    results = []
    try:
        with engine.connect() as conn:
            if not conn.execute(text('SELECT EXISTS (SELECT 1 FROM retail.products)')).scalar_one():
                raise ValueError('Бизнес-таблицы пусты; сначала заполните учебную базу')
            names = list(QUERIES) if profile == 'all' else [profile]
            for _ in range(cycles):
                for name in names:
                    started = time.perf_counter()
                    conn.execute(QUERIES[name], {'sku': 'DEMO-0001'} if name == 'quick' else {}).all()
                    results.append((name, (time.perf_counter() - started) * 1000))
        return results
    finally:
        engine.dispose()


def main() -> int:
    '''Разобрать параметры нагрузки и сообщить только безопасную диагностику.'''
    parser = argparse.ArgumentParser(description='Контрольные запросы торговой сети')
    parser.add_argument('--profile', choices=['all', *QUERIES], default='all')
    parser.add_argument('--cycles', type=int, default=3, help='число повторений каждого запроса, от 1 до 100')
    args = parser.parse_args()
    if not 1 <= args.cycles <= 100:
        parser.error('число повторений должно быть от 1 до 100')
    url = os.getenv('WORKLOAD_DATABASE_URL')
    if not url:
        print('Укажите WORKLOAD_DATABASE_URL для отдельной роли нагрузки')
        return 1
    try:
        for name, elapsed in run_workload(url, args.profile, args.cycles):
            print(f'{name}: {elapsed:.2f} мс')
    except (SQLAlchemyError, ValueError) as error:
        # SQL и строка подключения не выводятся: они могут содержать пароль.
        print(f'Не удалось выполнить нагрузку ({type(error).__name__}). Проверьте подключение и учебные данные.')
        return 1
    return 0


# Сбор статистики выполняется отдельно, до и после этих контрольных запросов.
if __name__ == '__main__':
    raise SystemExit(main())
