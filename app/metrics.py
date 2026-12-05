'''Расчёт интервальных метрик и применение пороговых правил.

Модуль не обращается к базе: app.collector передаёт ему последовательные
снимки и правила из monitoring. Чистые функции проверяются в tests/test_metrics.py.
Новые, исчезнувшие и сброшенные записи не образуют достоверный интервал.
'''

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping


@dataclass(frozen=True)
class Counters:
    '''Накопленные счётчики одной записи pg_stat_statements.'''

    calls: int
    total_exec_ms: float
    shared_blks_read: int
    temp_blks_written: int
    stats_since: datetime | None


@dataclass(frozen=True)
class Rule:
    '''Одно активное условие сравнения интервальной метрики с порогом.'''

    id: int
    metric_code: str
    operator: str
    threshold: float


def interval_metrics(previous: Counters, current: Counters, seconds: float) -> dict[str, float] | None:
    '''Вернуть метрики за интервал либо None, если сравнение недостоверно.'''
    if seconds <= 0 or previous.stats_since is None or previous.stats_since != current.stats_since:
        return None

    # Уменьшение любого накопленного счётчика указывает на сброс или потерю записи.
    calls = current.calls - previous.calls
    elapsed = current.total_exec_ms - previous.total_exec_ms
    shared = current.shared_blks_read - previous.shared_blks_read
    temporary = current.temp_blks_written - previous.temp_blks_written
    if calls <= 0 or elapsed < 0 or shared < 0 or temporary < 0:
        return None

    return {
        'mean_exec_ms': elapsed / calls,
        'total_exec_ms': elapsed,
        'calls_per_minute': calls * 60 / seconds,
        'shared_blks_read': shared,
        'temp_blks_written': temporary,
    }


def matches(rule: Rule, metrics: Mapping[str, float]) -> bool:
    '''Проверить порог; неизвестное правило считается ошибкой конфигурации.'''
    value = metrics[rule.metric_code]
    if rule.operator == '>':
        return value > rule.threshold
    if rule.operator == '>=':
        return value >= rule.threshold
    raise ValueError(f'Неизвестный оператор правила: {rule.operator}')


# Дополнительные правила должны использовать интервальные, а не накопленные значения.
