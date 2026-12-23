"""Дополнительные маршруты веб-приложения мониторинга.

Подключаются из app.api. Проверка сеанса охватывает также исходные маршруты
и Swagger. Экран reports.html получает из app.ecology сводку по сохранённым
снимкам. Для служебных записей используется app.vault. Этот модуль только
читает monitoring.query_snapshots и не меняет механизм расчёта интервалов.
"""

import json
import os
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

import lmdb
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.ecology import assess, expired, inspect_data
from app.vault import account, digest, password_hash, record

router = APIRouter()
pages = Jinja2Templates(directory=Path(__file__).parent / 'templates')
pages.env.filters['date'] = lambda ts: datetime.fromtimestamp(ts).strftime('%d.%m.%Y %H:%M')


async def protect(request, call_next):
    path = request.url.path
    if path.startswith('/static/'):
        return await call_next(request)
    change = request.method not in ('GET', 'HEAD', 'OPTIONS')
    if change and request.headers.get('origin', '').rstrip('/') not in ('', str(request.base_url).rstrip('/')):
        return JSONResponse({'detail': 'Недопустимый источник запроса'}, 403)
    public = path in ('/login', '/api/login', '/api/register')
    try:
        if not public:
            vault = request.app.state.vault
            with vault.open() as data:
                session = data['sessions'].get(digest(request.cookies.get('session', '')))
                if not session or session['until'] <= time.time():
                    if path.startswith('/api/') or change:
                        return JSONResponse({'detail': 'Войдите в систему'}, 401)
                    return RedirectResponse('/login', 303)
                user = request.state.user = session['user']
                request.state.admin = data['users'][user]['role'] == 'admin'
                if change and path != '/logout' and not request.state.admin:
                    return JSONResponse({'detail': 'Действие доступно администратору'}, 403)
        response = await call_next(request)
        if change and response.status_code < 300 and path.startswith(('/api/rules', '/api/alerts', '/api/collections')):
            with vault.open(True) as data:
                record(data, user, request.method + ' ' + path)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except (lmdb.Error, OSError):
        return JSONResponse({'detail': 'Хранилище недоступно. Проверьте права и свободное место.'}, 503)


class Credentials(BaseModel):
    username: str = Field(pattern=r'^[A-Za-z0-9_]{3,32}$')
    password: str = Field(min_length=12, max_length=128)


@router.get('/login', include_in_schema=False)
def login_page(request: Request):
    return pages.TemplateResponse(request=request, name='reports.html', context={'page': 'login'})


@router.post('/api/register', status_code=201)
def register(request: Request, body: Credentials):
    name = body.username.lower()
    with request.app.state.vault.open(True) as data:
        if name in data['users']:
            raise HTTPException(409, 'Имя уже занято')
        data['users'][name] = account(body.password)
        record(data, name, 'Регистрация аналитика')
    return {'detail': 'Учётная запись создана. Нажмите «Войти».'}


@router.post('/api/login')
def login(request: Request, body: Credentials, response: Response):
    name = body.username.lower()
    now, token = time.time(), secrets.token_urlsafe(32)
    with request.app.state.vault.open(True) as data:
        user = data['users'].get(name)
        if not user or not secrets.compare_digest(user['password'], password_hash(body.password, user['salt'])):
            raise HTTPException(401, 'Проверьте имя и пароль')
        data['sessions'] = {k: v for k, v in data['sessions'].items() if v['until'] > now}
        data['sessions'][digest(token)] = dict(user=name, until=now + 28800)
        record(data, name, 'Вход')
    response.set_cookie('session', token, httponly=True, samesite='strict',
                        secure=request.url.scheme == 'https', max_age=28800)
    return {'role': user['role']}


@router.post('/logout', include_in_schema=False)
def logout(request: Request):
    with request.app.state.vault.open(True) as data:
        data['sessions'].pop(digest(request.cookies['session']), None)
        record(data, request.state.user, 'Выход')
    response = RedirectResponse('/login', 303)
    response.delete_cookie('session')
    return response


@router.get('/about', include_in_schema=False)
def about(request: Request):
    return pages.TemplateResponse(request=request, name='reports.html', context=dict(
        page='about', author=os.getenv('AUTHOR_NAME') or 'Никифоров М. А.',
        contact=os.getenv('AUTHOR_CONTACT') or 'https://github.com/fblfca'))


@router.get('/reports', include_in_schema=False)
def reports(request: Request):
    vault = request.app.state.vault
    vault.archive()
    with vault.open() as data:
        result = assess(data['items'].values(), data['policy'], time.time())
        context = dict(page='reports', **result, history=data['history'][-16:],
                       policy=data['policy'], users=len(data['users']))
        if request.state.admin:
            context.update(roles={k: v['role'] for k, v in data['users'].items()},
                           copies=vault.names()[::-1], log=data['log'][::-1])
    return pages.TemplateResponse(request=request, name='reports.html', context=context)


# Отчёт связан с последней группой сбора. Тексты SQL не копируются в файл.
class Report(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    series: str = Field(min_length=1, max_length=80)
    department: str = Field(min_length=1, max_length=60)
    category: Literal['Снимок', 'Контроль']


@router.post('/api/reports', status_code=201)
def capture(request: Request, body: Report):
    with request.app.state.db.connect() as conn:
        rows = conn.execute(text("""
            SELECT batch_id, database_id, user_id, top_level, query_id::text AS query_id,
                   calls, total_exec_ms, mean_exec_ms, shared_blks_read, temp_blks_written
            FROM monitoring.query_snapshots
            WHERE batch_id = (SELECT max(id) FROM monitoring.collection_batches)
            ORDER BY id
        """)).mappings().all()
    if not rows:
        raise HTTPException(409, 'Сначала соберите непустой снимок.')
    content = json.dumps([dict(r) for r in rows], default=str, ensure_ascii=False)
    now, key = time.time(), secrets.token_hex(8)
    with request.app.state.vault.open(True) as data:
        repeated = any(r['batch'] == rows[0]['batch_id'] for r in data['items'].values())
        data['items'][key] = dict(id=key, **body.model_dump(), batch=rows[0]['batch_id'],
            owner=request.state.user, created=now, modified=now, access=now, archive=False,
            origin='Копия' if repeated else 'Основной', kind='json', content=content,
            **inspect_data(content))
        record(data, request.state.user, 'Сохранение отчёта ' + key, True)
    return {'id': key}


def find(data, key):
    if key not in data['items']:
        raise HTTPException(404, 'Отчёт не найден')
    return data['items'][key]


@router.get('/api/reports/{key}')
def download(request: Request, key: str):
    with request.app.state.vault.open(True) as data:
        row = find(data, key)
        row['access'] = time.time()
        record(data, request.state.user, 'Чтение ' + key, True)
        return Response(row['content'], media_type='application/json',
                        headers={'Content-Disposition': f'attachment; filename="{key}.json"'})


@router.put('/api/reports/{key}')
def edit(request: Request, key: str, body: Report):
    with request.app.state.vault.open(True) as data:
        row = find(data, key)
        if row['archive']:
            raise HTTPException(409, 'Архив закрыт для изменений.')
        row.update(**body.model_dump(), modified=time.time())
        record(data, request.state.user, 'Изменение метаданных ' + key, True)


@router.delete('/api/reports/{key}')
def remove(request: Request, key: str, confirm: bool = False):
    vault = request.app.state.vault
    with vault.open(True) as data:
        row = find(data, key)
        if not confirm or not row['archive'] or not expired(row, data['policy'], time.time()):
            raise HTTPException(409, 'Подтвердите удаление архивного отчёта с истекшим сроком.')
        vault.backup(data)
        del data['items'][key]
        record(data, request.state.user, 'Удаление после создания копии ' + key, True)


class Policy(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    dark: int = Field(ge=1, le=3650)
    snapshot: int = Field(ge=1, le=3650)
    control: int = Field(ge=1, le=3650)
    budget: int = Field(gt=0, le=10**15)
    energy: float = Field(ge=0, le=10**6)
    price: float = Field(ge=0, le=10**6)


@router.put('/api/policy')
def set_policy(request: Request, body: Policy):
    with request.app.state.vault.open(True) as data:
        data['policy'] = dict(retention={'Снимок': body.snapshot, 'Контроль': body.control},
                              **body.model_dump(exclude={'snapshot', 'control'}))
        record(data, request.state.user, 'Параметры хранения ' + str(data['policy']), True)


@router.put('/api/roles/{name}')
def role(request: Request, name: str, role: Literal['admin', 'analyst']):
    with request.app.state.vault.open(True) as data:
        if name == request.state.user or name not in data['users']:
            raise HTTPException(409, 'Выберите другого пользователя.')
        data['users'][name]['role'] = role
        record(data, request.state.user, f'Роль {name} → {role}')


# При восстановлении не меняются полномочия, журнал и исходные снимки SQL.
@router.post('/api/backups/{action}')
def backup(request: Request, action: Literal['full', 'delta', 'verify', 'restore'],
           name: str = '', confirm: bool = False):
    vault = request.app.state.vault
    with vault.open(True) as data:
        try:
            if action in ('full', 'delta'):
                name = vault.backup(data, action == 'delta')
            else:
                if not name:
                    raise ValueError('Выберите копию.')
                state = vault.recover(name)
                if action == 'restore':
                    if not confirm:
                        raise ValueError('Подтвердите восстановление.')
                    vault.backup(data)
                    data.update(state)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        record(data, request.state.user, f'Копирование / {action} / {name}', action == 'restore')
        return {'name': name, 'count': len(data['items']) if action != 'verify' else len(state['items'])}
