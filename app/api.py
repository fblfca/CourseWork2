'''REST API системы мониторинга запросов PostgreSQL.

Предоставляет интервальные метрики, снимки, правила, уведомления, состояние
источника и ручной сбор. Данные хранятся в таблицах db/02_monitoring_schema.sql;
для ручного сбора используется app.collector. API_DATABASE_URL и
COLLECTOR_DATABASE_URL задают отдельные подключения через переменные окружения;
для Compose также поддерживаются настройки PGHOST, PGPORT, PGDATABASE,
PGUSER, PGPASSWORD и COLLECTOR_PASSWORD без ручного кодирования паролей.
Проверки находятся в tests/test_api.py, инструкция запуска — в README.md.
'''

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

import lmdb
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import URL, create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.collector import collect_once
from app.portal import protect, router
from app.vault import Vault

Metric = Literal['mean_exec_ms', 'total_exec_ms', 'calls_per_minute', 'shared_blks_read', 'temp_blks_written']
Status = Literal['new', 'acknowledged', 'resolved']


class RuleInput(BaseModel):
    '''Полный набор изменяемых полей порогового правила.'''
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    metric_code: Metric
    operator: Literal['>', '>=']
    threshold: float = Field(ge=0)
    severity: Literal['info', 'warning', 'critical']
    enabled: bool = True


class AlertStatus(BaseModel):
    '''Новый статус одного уведомления.'''
    model_config = ConfigDict(extra='forbid')
    status: Status


async def archive_loop(vault):
    # Временный отказ диска не отменяет следующие проверки срока хранения.
    while True:
        try:
            vault.archive()
        except (lmdb.Error, OSError, ValueError):
            logging.getLogger(__name__).exception('Ошибка архивирования отчётов')
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Подключения создаются при запуске сервера и закрываются при остановке.
    api_url, collector_url = connection_urls()
    app.state.db = create_engine(api_url, pool_pre_ping=True, connect_args={'connect_timeout': 5})
    app.state.collector = create_engine(collector_url, pool_pre_ping=True, connect_args={'connect_timeout': 5})
    app.state.vault = Vault()
    archive_task = asyncio.create_task(archive_loop(app.state.vault))
    try:
        yield
    finally:
        archive_task.cancel()
        with suppress(asyncio.CancelledError):
            await archive_task
        app.state.vault.db.close()
        app.state.db.dispose()
        app.state.collector.dispose()


def connection_urls():
    '''Получить два подключения без вывода секретов и потери спецсимволов.'''
    api_url, collector_url = os.getenv('API_DATABASE_URL'), os.getenv('COLLECTOR_DATABASE_URL')
    if api_url or collector_url:
        if not api_url or not collector_url:
            raise RuntimeError('Задайте обе строки подключения API и сборщика')
        return api_url, collector_url
    admin_password, collector_password = os.getenv('PGPASSWORD'), os.getenv('COLLECTOR_PASSWORD')
    if not admin_password or not collector_password:
        raise RuntimeError('Задайте пароли API и сборщика в переменных окружения')
    common = {'drivername': 'postgresql+psycopg', 'host': os.getenv('PGHOST', '127.0.0.1'),
              'port': int(os.getenv('PGPORT', '5432')), 'database': os.getenv('PGDATABASE', 'coursework')}
    return (URL.create(username=os.getenv('PGUSER', 'postgres'), password=admin_password, **common),
            URL.create(username='monitor_collector', password=collector_password, **common))


app = FastAPI(title='Мониторинг запросов', version='0.1.0', lifespan=lifespan)

app.middleware('http')(protect)
app.include_router(router)

# HTML-страница и локальные ресурсы используют тот же сервер и API.
BASE_DIR = Path(__file__).resolve().parent
app.mount('/static', StaticFiles(directory=BASE_DIR / 'static'), name='static')
templates = Jinja2Templates(directory=BASE_DIR / 'templates')


@app.get('/', include_in_schema=False)
def dashboard(request: Request):
    '''Отобразить рабочую страницу мониторинга.'''
    return templates.TemplateResponse(request=request, name='dashboard.html')


def db_engine(request: Request) -> Engine:
    return request.app.state.db


def collector_engine(request: Request) -> Engine:
    return request.app.state.collector


DB = Annotated[Engine, Depends(db_engine)]
CollectorDB = Annotated[Engine, Depends(collector_engine)]


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    # Стандартный ответ валидации может содержать введённый пароль.
    if request.url.path in ('/api/login', '/api/register'):
        return JSONResponse({'detail': 'Имя должно содержать 3–32 символа, пароль – 12–128.'}, 422)
    return await request_validation_exception_handler(request, error)


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, error: SQLAlchemyError):
    # Не возвращаем SQL и параметры клиенту: они могут содержать данные запросов.
    return JSONResponse(status_code=503, content={'detail': 'Ошибка доступа к базе данных'})


def _one_or_404(row):
    if row is None:
        raise HTTPException(404, 'Запись не найдена')
    return dict(row)


@app.get('/api/status')
def status(db: DB):
    '''Проверить подключение, расширение и время последнего сбора.'''
    with db.connect() as conn:
        return dict(conn.execute(text('''
            SELECT current_database() AS database_name,
                   EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements') AS extension_installed,
                   current_setting('shared_preload_libraries') AS shared_preload_libraries,
                   (SELECT max(captured_at) FROM monitoring.collection_batches) AS last_collection_at
        ''')).mappings().one())


@app.post('/api/collections', status_code=201)
def create_collection(collector: CollectorDB):
    '''Выполнить один цикл с правами отдельной роли сборщика.'''
    try:
        snapshots, alerts = collect_once(collector)
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error
    return {'snapshots': snapshots, 'alerts': alerts}


@app.get('/api/rules')
def list_rules(db: DB):
    with db.connect() as conn:
        return [dict(row) for row in conn.execute(text('SELECT * FROM monitoring.detection_rules ORDER BY id')).mappings()]


@app.post('/api/rules', status_code=201)
def create_rule(rule: RuleInput, db: DB):
    with db.begin() as conn:
        row = conn.execute(text('''
            INSERT INTO monitoring.detection_rules (name, metric_code, operator, threshold, severity, enabled)
            VALUES (:name, :metric_code, :operator, :threshold, :severity, :enabled) RETURNING *
        '''), rule.model_dump()).mappings().one()
        return dict(row)


@app.put('/api/rules/{rule_id}')
def update_rule(rule_id: int, rule: RuleInput, db: DB):
    # Изменение правила сохраняет связанные уведомления и их значения.
    with db.begin() as conn:
        row = conn.execute(text('''
            UPDATE monitoring.detection_rules SET name=:name, metric_code=:metric_code,
              operator=:operator, threshold=:threshold, severity=:severity, enabled=:enabled
            WHERE id=:id RETURNING *
        '''), {**rule.model_dump(), 'id': rule_id}).mappings().first()
        return _one_or_404(row)


@app.get('/api/alerts')
def list_alerts(db: DB, status: Status | None = None, start: AwareDatetime | None = None,
                end: AwareDatetime | None = None, limit: int = Query(50, ge=1, le=200),
                offset: int = Query(0, ge=0)):
    if start and end and start > end:
        raise HTTPException(422, 'Начало периода позже его окончания')
    with db.connect() as conn:
        rows = conn.execute(text('''
            SELECT a.*, r.name AS rule_name, r.metric_code, r.severity,
                   s.query_text, CAST(s.query_id AS text) AS query_id
            FROM monitoring.query_alerts a JOIN monitoring.detection_rules r ON r.id=a.rule_id
            JOIN monitoring.query_snapshots s ON s.id=a.snapshot_id
            WHERE (CAST(:status AS text) IS NULL OR a.status=:status)
              AND (CAST(:start AS timestamptz) IS NULL OR a.detected_at>=:start)
              AND (CAST(:end AS timestamptz) IS NULL OR a.detected_at<=:end)
            ORDER BY a.detected_at DESC, a.id DESC LIMIT :limit OFFSET :offset
        '''), {'status': status, 'start': start, 'end': end, 'limit': limit, 'offset': offset}).mappings()
        return [dict(row) for row in rows]


@app.patch('/api/alerts/{alert_id}')
def update_alert(alert_id: int, change: AlertStatus, db: DB):
    with db.begin() as conn:
        row = conn.execute(text('''
            UPDATE monitoring.query_alerts SET status=:status WHERE id=:id RETURNING *
        '''), {'status': change.status, 'id': alert_id}).mappings().first()
        return _one_or_404(row)


@app.get('/api/snapshots/{snapshot_id}')
def snapshot_detail(snapshot_id: int, db: DB):
    with db.connect() as conn:
        row = conn.execute(text('''
            SELECT s.id, s.batch_id, s.database_id, s.user_id, CAST(s.query_id AS text) AS query_id,
                   s.top_level, s.query_text, s.calls, s.total_exec_ms, s.mean_exec_ms,
                   s.shared_blks_read, s.temp_blks_written, s.stats_since, b.captured_at
              FROM monitoring.query_snapshots s JOIN monitoring.collection_batches b ON b.id=s.batch_id
             WHERE s.id=:id
        '''), {'id': snapshot_id}).mappings().first()
        return _one_or_404(row)


# Рейтинг вычисляет разности только между соседними группами: период фильтруется
# после соединения, чтобы начальная граница не теряла предыдущий снимок.
@app.get('/api/intervals')
def list_intervals(db: DB, metric: Metric = 'total_exec_ms', start: AwareDatetime | None = None,
                   end: AwareDatetime | None = None, minimum: float = Query(0, ge=0, allow_inf_nan=False),
                   limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    if start and end and start > end:
        raise HTTPException(422, 'Начало периода позже его окончания')
    # Имя сортируемой колонки ограничено Literal, остальные значения передаются параметрами.
    statement = text(f'''
        WITH batches AS (
            SELECT id, captured_at, stats_reset,
                   lag(id) OVER (ORDER BY id) AS previous_id,
                   lag(captured_at) OVER (ORDER BY id) AS previous_at,
                   lag(stats_reset) OVER (ORDER BY id) AS previous_reset
            FROM monitoring.collection_batches
        ), intervals AS (
            SELECT s.id AS snapshot_id, s.query_text, CAST(s.query_id AS text) AS query_id,
                   s.database_id, s.user_id, s.top_level, b.previous_at AS interval_start,
                   b.captured_at AS interval_end, s.calls-p.calls AS calls,
                   s.total_exec_ms-p.total_exec_ms AS total_exec_ms,
                   (s.total_exec_ms-p.total_exec_ms)/(s.calls-p.calls) AS mean_exec_ms,
                   (s.calls-p.calls)*60.0/EXTRACT(EPOCH FROM (b.captured_at-b.previous_at)) AS calls_per_minute,
                   s.shared_blks_read-p.shared_blks_read AS shared_blks_read,
                   s.temp_blks_written-p.temp_blks_written AS temp_blks_written
            FROM batches b JOIN monitoring.query_snapshots s ON s.batch_id=b.id
            JOIN monitoring.query_snapshots p ON p.batch_id=b.previous_id
             AND (p.database_id,p.user_id,p.query_id,p.top_level)=(s.database_id,s.user_id,s.query_id,s.top_level)
            WHERE b.stats_reset IS NOT NULL AND b.stats_reset=b.previous_reset
              AND s.stats_since IS NOT NULL AND s.stats_since=p.stats_since
              AND b.captured_at>b.previous_at AND s.calls>p.calls
              AND s.total_exec_ms>=p.total_exec_ms AND s.shared_blks_read>=p.shared_blks_read
              AND s.temp_blks_written>=p.temp_blks_written
        )
        SELECT * FROM intervals WHERE (CAST(:start AS timestamptz) IS NULL OR interval_end>=:start)
          AND (CAST(:end AS timestamptz) IS NULL OR interval_end<=:end) AND {metric}>=:minimum
        ORDER BY {metric} DESC, snapshot_id DESC LIMIT :limit OFFSET :offset
    ''')
    with db.connect() as conn:
        return [dict(row) for row in conn.execute(statement, {'start': start, 'end': end, 'minimum': minimum,
                                                                'limit': limit, 'offset': offset}).mappings()]


# Правила и статусы меняются только через явные запросы клиента; регистрации нет.
