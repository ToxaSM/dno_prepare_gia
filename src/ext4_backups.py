"""File-level recovery archives for installations with an ext4 root."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from uuid import uuid4

import backup_inventory
import printers


STORE = Path('/var/lib/dno-gia/system-backups')
GIB = 1024 ** 3
MIB = 1024 ** 2
COPY = re.compile(r'mos12-(\d{8}T\d{12}Z)-[0-9a-f]{8}\.tar\.gz')
EXCLUDED = ('/dev', '/proc', '/sys', '/run', '/tmp', '/var/tmp', '/var/log', '/var/cache', '/mnt', '/media')
LOCAL_FS = {'ext4', 'ext3', 'ext2', 'xfs', 'btrfs', 'vfat', 'fat', 'f2fs'}


def store_parent():
    parent = STORE
    while not parent.exists() and not parent.is_symlink():
        parent = parent.parent
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or parent.resolve() != parent:
        raise RuntimeError('Каталог системных архивов должен принадлежать root и иметь безопасные права.')
    return parent


def source_mounts():
    response = printers.checked('findmnt', '--json', '--list', '--output', 'TARGET,FSTYPE,MAJ:MIN,FSROOT')
    mounts = json.loads(response)['filesystems']
    if not any(row['target'] == '/' and row['fstype'] == 'ext4' for row in mounts):
        raise RuntimeError('Файловый архив доступен для системы с корневым разделом ext4.')
    excluded = {*EXCLUDED, str(STORE)}
    included = []
    seen = set()
    for row in sorted(mounts, key=lambda row: (len(Path(row['target']).parts), row['fsroot'] != '/')):
        target = row['target']
        if any(target == path or target.startswith(path + '/') for path in EXCLUDED):
            continue
        if target == str(STORE) or target.startswith(str(STORE) + '/'):
            continue
        if row['fstype'] not in LOCAL_FS or row['maj:min'] in seen:
            if target != '/':
                excluded.add(target)
            continue
        seen.add(row['maj:min'])
        included.append(target)
    if '/home' in excluded:
        raise RuntimeError('Отдельная файловая система /home недоступна для системного архива.')
    return included, sorted(excluded)


def estimate():
    sources, _ = source_mounts()
    used = 0
    devices = set()
    for source in sources:
        size = os.statvfs(source)
        used += (size.f_blocks - size.f_bfree) * size.f_frsize
        devices.add(os.stat(source).st_dev)
    parent = store_parent()
    if parent.stat().st_dev in devices:
        used = max(0, used - sum(path.stat().st_blocks * 512 for path in archives()))
    available = shutil.disk_usage(parent).free
    # Budget against occupied blocks, without relying on compression.
    required = (used * 112 + 99) // 100 + GIB
    return {'used': used, 'required': required, 'free': available, 'fits': available >= required,
            'large': used >= 20 * GIB or required * 4 > available, 'path': str(STORE),
            'minutes_fast': max(1, (used + 100 * MIB * 60 - 1) // (100 * MIB * 60)),
            'minutes_slow': max(1, (used + 25 * MIB * 60 - 1) // (25 * MIB * 60))}


def estimate_message(plan):
    def size(key):
        return f'{plan[key] / GIB:.1f} ГиБ'
    return (f'Данные для копирования: около {size("used")}.\n'
            f'Для архива с запасом требуется {size("required")} без учёта сжатия.\n'
            f'Свободно: {size("free")}. Ориентировочно {plan["minutes_fast"]}–{plan["minutes_slow"]} мин.\n'
            f'Каталог: {plan["path"]}. Фактический размер зависит от сжатия, время — от скорости диска.')


def archives():
    store_parent()
    if not STORE.is_dir():
        return []
    return sorted((entry for entry in STORE.iterdir() if COPY.fullmatch(entry.name)
                   and stat.S_ISREG(entry.lstat().st_mode)), reverse=True)


def state():
    rows = []
    for file in archives():
        stamp = COPY.fullmatch(file.name)[1]
        date = datetime.strptime(stamp, '%Y%m%dT%H%M%S%fZ').replace(tzinfo=timezone.utc)
        rows.append({'id': file.name, 'date': date.isoformat(), 'reason': 'Архив ext4', 'bytes': file.stat().st_blocks * 512,
                     'contents': 'Файловый архив'})
    return {'copies': rows, 'status': '', 'problem': '', 'kind': 'ext4', 'audit': ''}


def write_archive(args, partial):
    with tempfile.TemporaryFile() as errors, partial.open('wb') as output:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors) as process:
            try:
                while chunk := process.stdout.read(4 * MIB):
                    if shutil.disk_usage(STORE).free < GIB // 2 + len(chunk):
                        raise RuntimeError('Свободное место заканчивается. Создание архива остановлено.')
                    output.write(chunk)
            finally:
                if process.poll() is None and not process.stdout.closed:
                    process.stdout.close()
            code = process.wait()
        if code:
            errors.seek(0, os.SEEK_END)
            errors.seek(max(0, errors.tell() - 4096))
            detail = '\n'.join(errors.read().decode('utf-8', 'replace').strip().splitlines()[-4:])
            raise RuntimeError('Не удалось создать файловый архив. ' + detail)
        output.flush()
        os.fsync(output.fileno())


def create(keep_one=False):
    plan = estimate()
    if not plan['fits']:
        raise RuntimeError('Недостаточно места для нового архива. ' + estimate_message(plan))
    sources, excluded = source_mounts()
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    store_parent()
    previous = archives() if keep_one else ()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    final = STORE / f'mos12-{stamp}-{uuid4().hex[:8]}.tar.gz'
    with tempfile.NamedTemporaryFile(dir=STORE, prefix='.copy-', delete=False) as handle:
        partial = Path(handle.name)
    try:
        excludes = [f'--exclude=./{name.lstrip("/")}' for name in excluded]
        paths = ['.' if name == '/' else f'./{name.lstrip("/")}' for name in sources]
        args = ['/usr/bin/tar', '--create', '--gzip', '--file=-', '--directory=/', '--one-file-system',
                '--format=pax', '--acls', '--xattrs', '--xattrs-include=*', '--selinux', '--sparse',
                '--anchored', '--no-wildcards', *excludes, '--', *paths]
        write_archive(args, partial)
        subprocess.run(['/usr/bin/gzip', '-t', '--', str(partial)], check=True, stdin=subprocess.DEVNULL)
        partial.replace(final)
        directory = os.open(STORE, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        for file in previous:
            try:
                file.unlink(missing_ok=True)
            except OSError as error:
                print(f'Новая копия сохранена. Не удалось удалить старый архив {file.name}: {error}', file=sys.stderr)
    finally:
        partial.unlink(missing_ok=True)
    return final.name


def execute(request):
    with printers.locked():
        action = request['action']
        if action == 'create':
            create(request.get('keep_one_backup') is True)
        elif action == 'delete':
            file = next((path for path in archives() if path.name == request['id']), None)
            if file is None:
                raise ValueError('Архив не найден.')
            file.unlink()
        elif action == 'delete-all':
            copies = {file.name: file for file in archives()}
            deleted = backup_inventory.delete_confirmed(copies, request['ids'], lambda file: file.unlink())
            return {**state(), 'deleted': deleted}
        elif action != 'list':
            raise ValueError('Архив ext4 восстанавливается из среды восстановления.')
        return state()
