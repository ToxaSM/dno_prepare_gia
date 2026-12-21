"""Switch the Examen home safely and keep previous participants' profiles."""

from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import backup_inventory
import btrfs_backups
import printers
import recovery
from setup_actions import EXAM_USER, LOCAL_PASSWD
from user_backups import CONFIG_PROGRAMS


HOME = Path('/home') / EXAM_USER
STORE = HOME.parent / '.dno-gia-participants'
UNIT = 'dno-gia-participant'
COPY_ID = re.compile(r'\d{8}-\d{6}-[a-f0-9]{12}\Z')
ACTIONS = {'template': 'participant-template', 'prepare': 'participant-prepare', 'restore': 'participant-restore'}
ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)


def store(create=False):
    if not STORE.exists() and not STORE.is_symlink() and not create:
        return None
    if STORE.resolve() != STORE:
        raise RuntimeError('Каталог копий участников является ссылкой.')
    if create:
        STORE.mkdir(mode=0o700, exist_ok=True)
    info = STORE.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise RuntimeError('Каталог копий участников должен принадлежать root и иметь права 0700.')
    return STORE


def account():
    try:
        value = pwd.getpwnam(EXAM_USER)
    except KeyError:
        raise RuntimeError('Учётная запись Examen не найдена. Сначала подготовьте компьютер к экзамену.') from None
    if (value.pw_uid == 0 or Path(value.pw_dir) != HOME or not HOME.is_dir() or HOME.resolve() != HOME
            or HOME.stat().st_uid != value.pw_uid
            or not any(line.partition(':')[0] == EXAM_USER for line in LOCAL_PASSWD.read_text().splitlines())):
        raise RuntimeError('Нужна обычная локальная учётная запись Examen с домашней папкой /home/Examen.')
    return value


def directory(path):
    return path.is_dir() and not path.is_symlink()


def station_paths(home):
    config = home / '.config'
    paths = {}
    if not config.exists() and not config.is_symlink():
        return paths
    if not directory(config):
        raise RuntimeError('Папка .config профиля Examen должна быть обычным каталогом.')
    for name in CONFIG_PROGRAMS:
        path = config / name
        if path.exists() or path.is_symlink():
            if not directory(path):
                raise RuntimeError(f'Конфигурация станции ГИА {name} должна быть обычным каталогом.')
            paths[name] = path
    return paths


def check_mounts(home):
    backup_inventory.reject_mounts((home,), 'Внутри профиля Examen есть точка монтирования. Отмонтируйте её.')


def copy_home(source, target):
    printers.checked('cp', '-a', '--reflink=auto', '--', str(source), str(target), timeout=1800)


def remove_station_paths(home):
    for path in station_paths(home).values():
        shutil.rmtree(path)


def current_station_paths(live, staged):
    remove_station_paths(staged)
    paths = station_paths(live)
    if paths:
        config = staged / '.config'
        if not config.is_dir():
            original = (live / '.config').stat()
            config.mkdir(mode=stat.S_IMODE(original.st_mode))
            os.chown(config, original.st_uid, original.st_gid)
        for name, path in paths.items():
            copy_home(path, config / name)


def available_template():
    return directory(STORE / 'template') and directory(STORE / 'template/home')


def ident(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def backup_row(folder):
    if not COPY_ID.fullmatch(folder.name) or not directory(folder) or not directory(folder / 'home'):
        return None
    try:
        item = json.loads((folder / 'copy.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    if ident(folder / 'home') != item['original']:
        return None
    return {'id': folder.name, 'date': item['date'], 'reason': item['reason']}


def job_status():
    root = store()
    if root is None:
        return None
    job = root / 'job.json'
    status = json.loads(job.read_text(encoding='utf-8')) if job.is_file() else None
    if status and status['state'] == 'running':
        unit = printers.command('systemctl', 'is-active', UNIT, timeout=5).stdout.strip()
        if unit not in {'active', 'activating', 'deactivating'}:
            status.update(state='error', detail=f'Операция прервана. Подробности: journalctl -u {UNIT}.')
    return status


def state():
    root = store()
    if root is None:
        return {'template': False, 'copies': [], 'job': None}
    rows = [row for item in sorted(root.iterdir(), reverse=True) if (row := backup_row(item))]
    sizes = backup_inventory.sizes(root / row['id'] for row in rows)
    for row in rows:
        row['bytes'] = sizes.get(root / row['id'])
    return {'template': available_template(), 'copies': rows, 'job': job_status()}


def delete_all(expected):
    with printers.locked(timeout=5):
        unit = printers.command('systemctl', 'is-active', UNIT, timeout=5).stdout.strip()
        if unit in {'active', 'activating', 'deactivating'}:
            raise RuntimeError('Дождитесь завершения операции с профилем Examen.')
        root = store()
        copies = {path.name: path for path in root.iterdir() if backup_row(path)} if root else {}
        if root:
            check_mounts(root)
        deleted = backup_inventory.delete_confirmed(copies, expected, shutil.rmtree)
        return {**state(), 'deleted': deleted}


def lookup(key):
    if not isinstance(key, str) or not COPY_ID.fullmatch(key):
        raise ValueError('Выберите копию участника.')
    path = STORE / key
    if store() is None or backup_row(path) is None:
        raise ValueError('Копия участника больше недоступна.')
    return path / 'home'


def session_rows():
    output = printers.checked('loginctl', 'list-sessions', '--no-legend', '--no-pager', timeout=10)
    return [line.split() for line in output.splitlines() if len(line.split()) >= 3]


def user_running(uid):
    result = printers.command('pgrep', '-u', str(uid), timeout=5)
    if result.returncode not in (0, 1):
        raise RuntimeError('Не удалось проверить запущенные процессы Examen.')
    return result.returncode == 0


def ensure_idle(uid):
    if user_running(uid):
        raise RuntimeError('В Examen снова появились процессы. Профиль защищён от замены во время сеанса.')


@contextmanager
def paused_session(user):
    rows = session_rows()
    local = [row for row in rows if len(row) >= 4 and row[3].startswith('seat')]
    pause_display = any(row[1] == str(user.pw_uid) for row in local)
    if pause_display and any(row[1] != str(user.pw_uid) for row in local):
        raise RuntimeError('На компьютере открыт другой графический сеанс. Завершите сеанс Examen вручную.')
    restore_display = pause_display and printers.command('systemctl', 'is-active', '--quiet', 'display-manager').returncode == 0
    try:
        if restore_display:
            printers.checked('systemctl', 'stop', 'display-manager', timeout=45)
        if any(row[1] == str(user.pw_uid) for row in rows) and user_running(user.pw_uid):
            printers.checked('loginctl', 'terminate-user', str(user.pw_uid), timeout=15)
        deadline = time.monotonic() + 15
        while user_running(user.pw_uid) and time.monotonic() < deadline:
            time.sleep(.2)
        ensure_idle(user.pw_uid)
        yield
    finally:
        if restore_display:
            printers.checked('systemctl', 'start', 'display-manager', timeout=45)


def write_template(user):
    with tempfile.TemporaryDirectory(prefix='.template-', dir=STORE) as temp:
        staging = Path(temp) / 'template'
        staging.mkdir(mode=0o700)
        copy_home(HOME, staging / 'home')
        remove_station_paths(staging / 'home')
        ensure_idle(user.pw_uid)
        active = STORE / 'template'
        if active.exists() or active.is_symlink():
            if not available_template():
                raise RuntimeError('Каталог эталона повреждён. Проверьте копии участников.')
            btrfs_backups.exchange(staging, active)
        else:
            staging.rename(active)


def clear_recent_projects(staged):
    # Only touch the private staging tree. The old home (including projects)
    # becomes the participant backup. Never follow paths supplied by an IDE.
    patterns = ['.config/JetBrains/PyCharm*/options/recentProjects.xml',
                '.PyCharm*/config/options/recentProjects.xml']
    patterns.extend(f'{folder}/{name}' for folder in ('.wing101*', '.wingpersonal*')
                    for name in ('recent-files', 'recent-projects', 'recent-visits'))
    count = 0
    for pattern in patterns:
        parents = [staged]
        for part in Path(pattern).parts[:-1]:
            parents = [child for parent in parents for child in parent.glob(part)
                       if not child.is_symlink() and child.is_dir()]
        for parent in parents:
            path = parent / Path(pattern).name
            if path.is_symlink() or path.is_file():
                path.unlink()
                count += 1
    return count


def switch_home(action, user, source):
    if source.stat().st_uid != user.pw_uid or source.stat().st_gid != HOME.stat().st_gid:
        raise RuntimeError('Владелец эталона или копии не совпадает с текущей учётной записью Examen.')
    now = datetime.now().astimezone()
    folder = STORE / (now.strftime('%Y%m%d-%H%M%S-') + uuid4().hex[:12])
    folder.mkdir(mode=0o700)
    staged = folder / 'home'
    original = ident(HOME)
    try:
        copy_home(source, staged)
        if action == 'prepare':
            print(f'Очищено файлов истории PyCharm и Wing: {clear_recent_projects(staged)}.', flush=True)
        current_station_paths(HOME, staged)
        btrfs_backups.write_json(folder / 'copy.json', {'date': now.isoformat(), 'original': original,
                                 'reason': 'Перед новым участником' if action == 'prepare' else 'Перед восстановлением'})
        check_mounts(HOME)
        ensure_idle(user.pw_uid)
        btrfs_backups.exchange(HOME, staged)
    except BaseException:
        if not staged.exists() or ident(staged) != original:
            shutil.rmtree(folder)
        raise
    return folder.name


def preflight(action, key=None):
    if action not in ACTIONS:
        raise ValueError('Неизвестное действие с профилем участника.')
    user = account()
    root = store(create=True)
    if root.stat().st_dev != HOME.stat().st_dev:
        raise RuntimeError('Папка Examen и хранилище копий должны находиться на одной файловой системе.')
    check_mounts(HOME)
    station_paths(HOME)
    if action == 'prepare' and not available_template():
        raise RuntimeError('Сначала сохраните эталон чистого профиля Examen.')
    if action == 'restore':
        lookup(key)
    return user


def schedule(action, key=None):
    preflight(action, key)
    job_id = uuid4().hex
    args = ['/usr/bin/systemd-run', '--no-block', '--collect', '--property=Type=exec',
            f'--unit={UNIT}', '/usr/bin/python3', '-Es', str(Path(__file__).resolve()), action, key or '', job_id]
    printers.checked(*args, timeout=15)
    return {'unit': UNIT, 'job_id': job_id}


def execute(action, key=None, *, job_id=None):
    if action not in ACTIONS:
        raise ValueError('Неизвестное действие с профилем участника.')
    store(create=True)
    job = {'id': job_id or uuid4().hex, 'action': action, 'date': datetime.now().astimezone().isoformat(), 'state': 'running'}
    btrfs_backups.write_json(STORE / 'job.json', job)
    try:
        user = preflight(action, key)
        with recovery.track(ACTIONS[action], EXAM_USER), printers.locked(timeout=5), paused_session(user):
            check_mounts(HOME)
            if action == 'template':
                write_template(user)
                detail = 'Эталон чистого профиля Examen сохранён.'
            else:
                source = STORE / 'template/home' if action == 'prepare' else lookup(key)
                saved = switch_home(action, user, source)
                result = 'подготовлен' if action == 'prepare' else 'восстановлен'
                detail = f'Профиль Examen {result}. Копия предыдущего профиля: {saved}.'
    except ERRORS as error:
        job.update(state='error', detail=str(error))
        raise
    else:
        job.update(state='success', detail=detail)
        print(detail, flush=True)
    finally:
        btrfs_backups.write_json(STORE / 'job.json', job)


def save_archive(destination, source):
    if not destination.is_absolute():
        raise ValueError('Выберите абсолютный путь для выгрузки копии.')
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.dno-participant-', delete=False) as output:
        temporary = Path(output.name)
        try:
            shutil.copyfileobj(source, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)


def export(key, destination):
    target = Path(destination)
    if not target.is_absolute() or '\0' in destination:
        raise ValueError('Выберите абсолютный путь для выгрузки копии.')
    with recovery.track('participant-export', EXAM_USER), printers.locked(timeout=5):
        source = lookup(key)
        with tempfile.TemporaryFile(dir=STORE) as archive:
            subprocess.run(['/usr/bin/tar', '--one-file-system', '-czf', '-', '-C', str(source), '.'],
                           stdout=archive, stderr=subprocess.PIPE, check=True, timeout=1800)
            archive.seek(0)
            uid = int(os.environ.get('PKEXEC_UID') or os.environ.get('SUDO_UID') or '0')
            if uid:
                result = subprocess.run(['/usr/bin/sudo', '-H', '-u', f'#{uid}', '--', '/usr/bin/python3', '-Es',
                                         str(Path(__file__).resolve()), 'write-export', destination], stdin=archive,
                                        capture_output=True, encoding='utf-8', timeout=1800)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or 'Не удалось сохранить архив в выбранную папку.')
            else:
                save_archive(target, archive)


if __name__ == '__main__':
    try:
        if len(sys.argv) == 3 and sys.argv[1] == 'write-export':
            save_archive(Path(sys.argv[2]), sys.stdin.buffer)
        elif os.geteuid() == 0 and len(sys.argv) == 4 and re.fullmatch(r'[a-f0-9]{32}', sys.argv[3]):
            execute(sys.argv[1], sys.argv[2] or None, job_id=sys.argv[3])
        elif os.geteuid() == 0 and 2 <= len(sys.argv) <= 3:
            execute(*sys.argv[1:])
        else:
            raise ValueError('Для замены профиля Examen требуются права администратора.')
    except ERRORS as error:
        sys.exit(str(error))
