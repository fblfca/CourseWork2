"""Проверки расчёта интервальных показателей и пороговых правил.

Тестирует независимый от PostgreSQL модуль app.metrics: среднее и частоту,
граничные значения и сбросы счётчиков. Интеграционные проверки сборщика
настоящей базой находятся в tests/test_collector_integration.py.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.metrics import Counters, Rule, interval_metrics, matches

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
OLD = Counters(10, 100, 4, 2, START)
NEW = Counters(14, 220, 10, 5, START)


def test_interval_uses_deltas_not_cumulative_mean():
    # Среднее и частота считаются только по четырём новым вызовам.
    assert interval_metrics(OLD, NEW, 120) == {
        "mean_exec_ms": 30, "total_exec_ms": 120, "calls_per_minute": 2,
        "shared_blks_read": 6, "temp_blks_written": 3,
    }


@pytest.mark.parametrize("current,seconds", [
    (NEW, 0),
    (Counters(10, 100, 4, 2, START), 60),
    (Counters(9, 120, 4, 2, START), 60),
    (Counters(11, 99, 4, 2, START), 60),
    (Counters(11, 120, 3, 2, START), 60),
    (Counters(11, 120, 4, 1, START), 60),
    (Counters(11, 120, 4, 2, START + timedelta(seconds=1)), 60),
    (Counters(11, 120, 4, 2, None), 60),
])
def test_invalid_intervals_do_not_produce_metrics(current, seconds):
    assert interval_metrics(OLD, current, seconds) is None


def test_rule_operators_and_invalid_operator():
    # Равенство входит только в нестрогое сравнение.
    values = {"mean_exec_ms": 30}
    assert matches(Rule(1, "mean_exec_ms", ">=", 30), values)
    assert not matches(Rule(1, "mean_exec_ms", ">", 30), values)
    with pytest.raises(ValueError):
        matches(Rule(1, "mean_exec_ms", "=", 30), values)


# Инварианты работы с транзакциями и реальными сбросами проверяются отдельно.
