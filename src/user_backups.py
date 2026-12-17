"""List and restore backups produced by desktop-backup and gia-configs."""

from contextlib import contextmanager
from datetime import datetime
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

import backup_inventory


DESKTOP_PREFIX = '.desktop_backup_'
CONFIG_PROGRAMS = ('EGKR_MSK', 'GIA09_PPE_MSK', 'GIA11_PPE', 'koge', 'Koge')
STAMP = re.compile(r'(\d{8}_\d{6})(?:_(\d{9}))?\Z')
LEGACY_CONFIG_STAMP = re.compile(r'\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\Z')


class UserBackups:
    def __init__(self):
        self.home = Path.home().resolve()
        self.config = Path(os.environ.get('XDG_CONFIG_HOME') or self.home / '.config')
        self.config_store = self.config / 'DNO_GIA_BACKUP'

    def contained(self, path):
        if self.home not in path.resolve().parents:
            raise ValueError('Путь должен находиться внутри домашней папки пользователя.')
        return path

    @staticmethod
    def directory(path):
        return path.is_dir() and not path.is_symlink()

    @staticmethod
    def date(kind, stamp):
        try:
            match = STAMP.fullmatch(stamp)
            if match:
                return datetime.strptime(match[1], '%Y%m%d_%H%M%S'), int(match[2] or 0)
            if kind == 'configs' and LEGACY_CONFIG_STAMP.fullmatch(stamp):
                return datetime.strptime(stamp, '%Y-%m-%d_%H-%M-%S'), 0
        except ValueError:
            pass
        return None

    def rows(self, kind):
        entries = []
        if kind == 'desktop':
            for path in self.home.glob(DESKTOP_PREFIX + '*'):
                stamp = path.name[len(DESKTOP_PREFIX):]
                date = self.date(kind, stamp)
                if date and self.directory(path):
                    entries.append((date, stamp, ''))
        elif kind == 'configs':
            parent = self.contained(self.config_store)
            if not self.directory(parent):
                return
            for folder in parent.iterdir():
                date = self.date(kind, folder.name)
                if not date or not self.directory(folder):
                    continue
                for program in CONFIG_PROGRAMS:
                    if self.directory(folder / program):
                        entries.append((date, folder.name, program))
        else:
            raise ValueError('Неизвестный вид резервных копий.')
        for (date, _), stamp, program in sorted(entries, key=lambda entry: entry[0], reverse=True):
            yield stamp, date.strftime('%d.%m.%Y %H:%M:%S'), program

    def desktop(self):
        try:
            output = subprocess.check_output(['xdg-user-dir', 'DESKTOP'], text=True, timeout=4).strip()
        except (OSError, subprocess.SubprocessError):
            output = ''
        path = Path(output) if output else self.home
        if path.is_absolute() and self.home in path.parents:
            return self.contained(path)
        localized = self.home / 'Рабочий стол'
        return self.contained(localized if localized.is_dir() else self.home / 'Desktop')

    def paths(self, kind, rows):
        return {f'{stamp}:{program}': self.contained(self.home / (DESKTOP_PREFIX + stamp) if kind == 'desktop'
                                                     else self.config_store / stamp / program)
                for stamp, _, program in rows}

    def inventory(self, kind):
        rows = list(self.rows(kind))
        paths = self.paths(kind, rows)
        sizes = backup_inventory.sizes(paths.values())
        return [{'id': f'{stamp}:{program}', 'stamp': stamp, 'date': date, 'program': program,
                 'bytes': sizes.get(paths[f'{stamp}:{program}'])} for stamp, date, program in rows]

    @contextmanager
    def locked(self):
        fd = os.open(self.home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError('Рабочий стол или конфигурации уже изменяются другой операцией.') from None
            yield
        finally:
            os.close(fd)

    def restore(self, kind, stamp, program=''):
        if os.geteuid() == 0:
            raise RuntimeError('Откройте программу из учётной записи, которой принадлежат резервные копии.')
        with self.locked():
            return self.restore_locked(kind, stamp, program)

    def delete_all(self, kind, expected):
        if os.geteuid() == 0:
            raise RuntimeError('Откройте программу из учётной записи, которой принадлежат резервные копии.')
        with self.locked():
            paths = self.paths(kind, self.rows(kind))
            backup_inventory.reject_mounts(paths.values(), 'В одной из копий есть точка монтирования. Сначала отмонтируйте её.')

            def remove(path):
                shutil.rmtree(path)
                if kind == 'configs' and not any(path.parent.iterdir()):
                    path.parent.rmdir()

            return {'deleted': backup_inventory.delete_confirmed(paths, expected, remove)}

    def restore_locked(self, kind, stamp, program):
        date = self.date(kind, stamp)
        if date is None:
            raise ValueError('Неверная дата резервной копии.')
        seconds, nanos = divmod(time.time_ns(), 10**9)
        now = datetime.fromtimestamp(seconds).strftime('%Y%m%d_%H%M%S_') + f'{nanos:09d}'
        if kind == 'desktop' and not program:
            source = self.home / (DESKTOP_PREFIX + stamp)
            target = self.desktop()
            saved = self.home / (DESKTOP_PREFIX + now)
        elif kind == 'configs' and program in CONFIG_PROGRAMS:
            source = self.config_store / stamp / program
            target = self.config / program
            saved = self.config_store / now / program
        else:
            raise ValueError('Неизвестная резервная копия или программа.')
        if not any(row[0] == stamp and row[2] == program for row in self.rows(kind)):
            raise ValueError('Резервная копия исчезла. Обновите таблицу.')
        for path in (source, target, saved):
            self.contained(path)
        if kind == 'desktop' and target.relative_to(self.home).parts[0].startswith(DESKTOP_PREFIX):
            raise RuntimeError('Путь рабочего стола указывает на архив. Проверьте настройки рабочего стола.')
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise RuntimeError('Рабочая папка заменена ссылкой или файлом. Восстановление отменено.')
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.dno-gia-restore-', dir=target.parent) as directory:
            stage = Path(directory) / 'contents'
            shutil.copytree(source, stage, symlinks=True)
            preserved = target.exists()
            if preserved:
                if kind == 'configs':
                    saved.parent.mkdir(mode=0o700)
                if os.path.lexists(saved):
                    raise RuntimeError('Копия с той же датой уже существует. Повторите попытку.')
                target.rename(saved)
            try:
                stage.rename(target)
            except OSError:
                if preserved:
                    saved.rename(target)
                raise
        return saved if preserved else None
