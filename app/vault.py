"""Хранилище отчётов о запросах для app.portal.

LMDB содержит зашифрованный каталог небольшого учебного стенда, учётные
записи и журнал. Исходные таблицы PostgreSQL остаются у app.collector.
Копии вынесены в отдельный каталог. Каждая дельта ссылается на предыдущий
файл и содержит контрольную сумму восстановленного состояния.
"""

import hashlib
import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

import lmdb
from cryptography.fernet import Fernet, InvalidToken

from app.ecology import DEFAULTS, assess, expired


def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(pack(value)).hexdigest()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def account(password, role='analyst'):
    salt = secrets.token_hex(16)
    return dict(salt=salt, password=password_hash(password, salt), role=role)


def record(data, actor, action, measure=False):
    now = time.time()
    data['log'].append(dict(at=now, actor=actor, action=action))
    if measure:
        t = assess(data['items'].values(), data['policy'], now)['totals']
        data['history'].append(dict(at=now, index=t['index'], size=t['volume']))


class Vault:
    """Один процесс веб-сервера. Транзакция LMDB сериализует изменения."""

    def __init__(self):
        home = Path(os.getenv('MONITOR_HOME', '.monitor'))
        self.copies = Path(os.getenv('BACKUP_HOME', home / 'copies'))
        self.copies.mkdir(parents=True, exist_ok=True)
        home.mkdir(parents=True, exist_ok=True)
        try:
            self.cipher = Fernet(os.environ['MONITOR_KEY'].encode())
        except (KeyError, ValueError) as error:
            raise ValueError('Укажите постоянный ключ MONITOR_KEY по инструкции README.md.') from error
        self.db = lmdb.open(str(home), map_size=256 * 1024**2)
        try:
            with self.db.begin(write=True) as tx:
                if tx.get(b'catalog'):
                    self.decode(tx.get(b'catalog'))
                else:
                    password = os.environ.get('ADMIN_PASSWORD', '')
                    if not 12 <= len(password) <= 128:
                        raise ValueError('Задайте ADMIN_PASSWORD длиной от 12 до 128 символов.')
                    first = dict(users={'admin': account(password, 'admin')}, items={},
                                 policy=DEFAULTS, log=[], history=[], sessions={})
                    tx.put(b'catalog', self.cipher.encrypt(pack(first)))
        except Exception:
            self.db.close()
            raise

    def decode(self, raw):
        try:
            return json.loads(self.cipher.decrypt(raw))
        except InvalidToken:
            raise ValueError('Неверный ключ или нарушена целостность хранилища.') from None

    @contextmanager
    def open(self, edit=False):
        with self.db.begin(write=edit) as tx:
            data = self.decode(tx.get(b'catalog'))
            yield data
            if edit:
                tx.put(b'catalog', self.cipher.encrypt(pack(data)))

    def archive(self):
        # В архиве экземпляр сохраняется до подтверждения удаления.
        now = time.time()
        with self.open() as data:
            if not any(not r['archive'] and expired(r, data['policy'], now)
                       for r in data['items'].values()):
                return
        with self.open(True) as data:
            for r in data['items'].values():
                if not r['archive'] and expired(r, data['policy'], now):
                    r.update(archive=True, modified=now)
                    record(data, 'system', 'Архивирование ' + r['id'], True)

    def names(self):
        return sorted(p.stem for p in self.copies.glob('*.qwb') if p.stem.isdecimal())

    def recover(self, name):
        # До применения дельт проверяем все звенья вплоть до полной копии.
        chain, known = [], set(self.names())
        while name:
            if name not in known:
                raise ValueError('Отсутствует звено цепочки резервирования.')
            known.remove(name)
            block = self.decode((self.copies / (name + '.qwb')).read_bytes())
            if block['name'] != name:
                raise ValueError('Подмена файла копии.')
            chain.append(block)
            name = block['parent']
        items = {}
        for block in reversed(chain):
            for key in block['removed']:
                items.pop(key, None)
            items.update(block['changes'])
            state = dict(items=items, policy=block['policy'])
            if digest(state) != block['sha']:
                raise ValueError('Не совпадает SHA-256 копии.')
        return state

    def backup(self, data, incremental=False):
        """Сохраняются только отчёты и их настройки, без паролей и сеансов."""
        names = self.names()
        if incremental and not names:
            raise ValueError('Сначала создайте полную копию.')
        parent = names[-1] if incremental else None
        old = self.recover(parent)['items'] if parent else {}
        items = data['items']
        name = str(time.time_ns())
        block = dict(name=name, parent=parent, policy=data['policy'],
                     changes={k: v for k, v in items.items() if old.get(k) != v},
                     removed=sorted(old.keys() - items.keys()),
                     sha=digest(dict(items=items, policy=data['policy'])))
        # Прерванная запись не должна попадать в список доступных копий.
        path = self.copies / (name + '.tmp')
        path.write_bytes(self.cipher.encrypt(pack(block)))
        path.replace(path.with_suffix('.qwb'))
        return name
