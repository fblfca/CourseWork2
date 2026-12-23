"""Оценка отчётов мониторинга SQL и формирование рекомендаций.

Модуль получает расшифрованные записи каталога из app.vault. Он не меняет
файлы и не подключается к PostgreSQL. Результат используется в app.portal
для таблицы, диаграмм и отчёта. Все размеры измерены до шифрования.
"""

import hashlib
import json
import math
import zlib
from collections import Counter


DAY = 86400
DEFAULTS = dict(dark=30, budget=1048576, price=3.0, energy=0.02,
                retention={'Снимок': 30, 'Контроль': 90})


def inspect_data(content):
    """Проверить структуру выгрузки и посчитать дефекты на уровне строк."""
    raw = content.encode()
    try:
        rows = json.loads(content)
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError('Требуется непустой массив JSON.') from None
    flags = Counter()
    for r in rows:
        missing = any(r.get(k) is None or not str(r[k]).strip()
                      for k in ('query_id', 'calls', 'total_exec_ms'))
        invalid, anomaly = None in r, False
        if not missing:
            try:
                query = int(str(r['query_id']))
                calls = int(str(r['calls']))
                elapsed = float(str(r['total_exec_ms']))
                invalid |= not (-2**63 <= query < 2**63 and calls >= 0
                                and math.isfinite(elapsed) and elapsed >= 0)
                anomaly = calls == 0 and elapsed > 0
                if 'mean_exec_ms' in r:
                    mean = float(str(r['mean_exec_ms']))
                    invalid |= not math.isfinite(mean) or mean < 0
                    anomaly |= not math.isclose(mean, elapsed / max(calls, 1), abs_tol=.001)
            except (TypeError, ValueError, OverflowError):
                invalid = True
        flags.update(missing=int(missing), invalid=int(invalid), anomaly=int(anomaly),
                     bad=int(missing or invalid or anomaly))
    return dict(size=len(raw), packed=len(zlib.compress(raw)), sha=hashlib.sha256(raw).hexdigest(),
                rows=len(rows), **flags)


def age(row, now, field='created'):
    return max(0, (now - row[field]) / DAY)


def expired(row, policy, now):
    return age(row, now) >= policy['retention'][row['category']]


def assess(objects, policy, now):
    """Одна каноническая копия на SHA-256. Пересечения считаются один раз."""
    groups = {k: Counter() for k in ('kind', 'category', 'department')}
    seen, versions, items = {}, {}, []
    for r in objects:
        key = (r['owner'], r['series'].casefold())
        versions.setdefault(key, set()).add(r['sha'])
    for obj in sorted(objects, key=lambda x: (x['created'], x['id'])):
        r = {k: v for k, v in obj.items() if k != 'content'}
        r['duplicate'] = seen.get(r['sha'])
        seen.setdefault(r['sha'], r['id'])
        r['versions'] = len(versions[r['owner'], r['series'].casefold()])
        r['age'] = age(r, now)
        r['dark'] = age(r, now, 'access') >= policy['dark']
        r['expired'] = expired(r, policy, now)
        r['candidate'] = bool(r['duplicate'] or r['dark'] or r['expired'])
        for key in groups:
            groups[key][r[key]] += r['size']
        items.append(r)
    count = len(items)
    volume = sum(r['size'] for r in items)
    rows = sum(r['rows'] for r in items)
    share = lambda key: sum(bool(r[key]) for r in items) / max(1, count)
    part = lambda key: sum(r[key] for r in items) / max(1, rows)
    size = lambda key: sum(r['size'] for r in items if r[key])
    duplicate, dark, overdue = share('duplicate'), share('dark'), share('expired')
    copies = sum(r['origin'] != 'Основной' for r in items) / max(1, count)
    factor = min(1, volume / policy['budget'])
    # Бюджет, повторное хранение, актуальность и ошибки строк имеют разные единицы.
    penalty = .15 * factor + .30 * (duplicate + copies) / 2
    penalty += .25 * (dark + overdue) / 2 + .30 * part('bad')
    def costs(n):
        return dict(bytes=n, rub=n / 1e9 * policy['price'], kwh=n / 1e9 * policy['energy'])
    actions = []
    for key, advice in [('duplicate', 'Сверить копии и сохранить первый экземпляр'),
                        ('dark', 'Проверить востребованность и перенести в архив'),
                        ('expired', 'Согласовать удаление после проверки срока')]:
        if share(key):
            actions.append(dict(action=advice, **costs(size(key))))
    if part('bad'):
        actions.append(dict(action='Исправить строки с дефектами и повторить проверку', **costs(0)))
    # Экономия относится к активному хранилищу. Копии и архив оплачиваются отдельно.
    return dict(items=items, totals=dict(count=count, rows=rows, volume=volume, groups=groups,
                index=round(100 * (1 - penalty), 2) if count else None,
                duplicate=duplicate, copies=copies, dark=dark, expired=overdue,
                compression=volume / max(1, sum(r['packed'] for r in items)),
                average_age=sum(r['age'] for r in items) / max(1, count),
                max_age=max((r['age'] for r in items), default=0),
                **{k: part(k) for k in ('missing', 'invalid', 'anomaly', 'bad')},
                total=costs(volume), excess=costs(size('duplicate')), stale=costs(size('dark')),
                potential=costs(size('candidate')), actions=actions))

