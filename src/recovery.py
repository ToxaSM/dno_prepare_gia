"""Keep a host-local record of preparation actions and their reversible changes."""

import base64
from contextlib import contextmanager
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
from uuid import uuid4

import btrfs_backups
import printers
import setup_actions
from user_backups import UserBackups


STORE = Path('/var/lib/dno-gia/recovery')
ID = re.compile(r'\d{20}-[0-9a-f]{12}\Z')
FILE_LIMIT = 1024 * 1024
SYSTEM_FILES = {
    'autologin': (Path('/etc/sddm.conf'),),
    'power-saving': (Path('/etc/systemd/sleep.conf.d/99-dno-gia.conf'),),
}
USER_FILES = {
    'power-saving': ('powermanagementprofilesrc',),
    'kde-desktops': ('kwinrc',),
    'automount': ('kded_device_automounterrc', 'kded5rc', 'kded6rc', 'autostart/dno-gia-usb.desktop'),
}
USER_BACKUPS = {'desktop-backup': 'desktop', 'gia-configs': 'configs',
                'restore-desktop': 'desktop', 'restore-configs': 'configs'}
SHORTCUT_ACTIONS = {'shortcuts-stations', 'shortcuts-ides', 'shortcuts-extra'}
PACKAGE_ACTIONS = {*setup_actions.SETTINGS, 'station-gia9', 'station-gia11', 'station-written-gia9',
                   'station-koge', 'station-install', 'usb-repair', 'webcam-recorder'}
NON_REVERSIBLE = {'sync-time', 'set-clock', 'reboot', 'test-print', 'backup-create', 'backup-delete', 'backup-restore',
                  'backup-delete-all', 'delete-desktop-backups', 'delete-configs-backups', 'participant-delete-all',
                  'scanner-settings', 'printer-settings'}
ACTION_ERRORS = (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError)


def store_directory():
    if STORE.resolve() != STORE:
        raise RuntimeError('Каталог истории восстановления является ссылкой.')
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = STORE.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise RuntimeError('Неверные права каталога истории восстановления.')
    return STORE


@contextmanager
def locked():
    lock = store_directory() / '.lock'
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'rb') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Сейчас выполняется изменение или восстановление настроек.') from None
        yield


def file_state(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > FILE_LIMIT:
            raise RuntimeError(f'Нельзя сохранить состояние файла {path.name}.')
        data = source.read(FILE_LIMIT + 1)
    if len(data) > FILE_LIMIT:
        raise RuntimeError(f'Размер файла {path.name} превышает предел для истории.')
    return {'data': base64.b64encode(data).decode('ascii'), 'mode': stat.S_IMODE(info.st_mode),
            'owner': [info.st_uid, info.st_gid]}


def restore_file(path, state):
    if state is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    setup_actions.write_file(path, base64.b64decode(state['data'], validate=True), state['mode'], state['owner'])


def restore_files(paths, before, after):
    paths = {str(path): path for path in paths}
    if paths.keys() != before.keys() or paths.keys() != after.keys():
        raise RuntimeError('Состав файлов для восстановления изменился.')
    changed = [key for key in before if before[key] != after[key]]
    if any(file_state(paths[key]) not in (before[key], after[key]) for key in changed):
        raise RuntimeError('Настройки были изменены после подготовки. Текущие файлы сохранены.')
    for key in changed:
        restore_file(paths[key], before[key])


def user_paths(action):
    home = Path.home().resolve()
    return [UserBackups().contained(home / '.config' / key) for key in USER_FILES.get(action, ())]


def shortcut_desktop(backups):
    desktop = backups.desktop()
    if desktop.is_dir():
        return desktop
    localized = backups.home / 'Рабочий стол'
    return backups.contained(localized if localized.is_dir() else backups.home / 'Desktop')


def user_state(action):
    if action in USER_FILES:
        return {str(path): file_state(path) for path in user_paths(action)}
    backups = UserBackups()
    if action in USER_BACKUPS:
        return [list(row) for row in backups.rows(USER_BACKUPS[action])]
    if action in SHORTCUT_ACTIONS:
        result = {}
        desktop = shortcut_desktop(backups)
        for path in desktop.glob('*.desktop'):
            if not path.is_symlink() and path.is_file():
                entry = file_state(path)
                if entry is not None:
                    result[path.name] = hashlib.sha256(entry['data'].encode('ascii')).hexdigest()
        return {'desktop': str(desktop), 'files': result}
    raise ValueError('Неизвестное пользовательское действие.')


def user_restore(action, before, after):
    if action in USER_FILES:
        restore_files(user_paths(action), before, after)
        if action == 'automount':
            env = dict(os.environ, XDG_RUNTIME_DIR=f'/run/user/{os.getuid()}')
            subprocess.run(['systemctl', '--user', 'stop', 'dno-gia-usb-automount.service'],
                           env=env, timeout=5, capture_output=True)
        return 'Выйдите из сеанса KDE и войдите снова, чтобы применить настройки.'
    backups = UserBackups()
    if action in USER_BACKUPS:
        kind = USER_BACKUPS[action]
        added = [(stamp, program) for stamp, date, program in after if [stamp, date, program] not in before]
        present = {(stamp, program) for stamp, _, program in backups.rows(kind)}
        if not set(added).issubset(present):
            raise RuntimeError('Одна из резервных копий больше недоступна.')
        for stamp, program in added:
            backups.restore(kind, stamp, program)
        return 'Текущие файлы сохранены в отдельные резервные копии.'
    if action in SHORTCUT_ACTIONS:
        current = user_state(action)
        if current['desktop'] != after['desktop'] or before['desktop'] != after['desktop']:
            raise RuntimeError('Папка рабочего стола изменилась после подготовки.')
        files = current['files']
        created = after['files'].keys() - before['files'].keys()
        if any(key in files and files[key] != after['files'][key] for key in created):
            raise RuntimeError('Ярлыки были изменены после подготовки. Текущие ярлыки сохранены.')
        for key in created & files.keys():
            (Path(current['desktop']) / key).unlink()
        return ''
    raise ValueError('Неизвестное пользовательское действие.')


def user_command(user, operation, action, payload=None, *, config=None):
    if not user or pwd.getpwnam(user).pw_uid == 0:
        raise RuntimeError('Не определена обычная учётная запись для восстановления.')
    environment = ['/usr/bin/env', f'XDG_CONFIG_HOME={config}'] if config else []
    result = subprocess.run(['/usr/bin/sudo', '-H', '-u', user, '--', *environment, '/usr/bin/python3', '-Es',
                             str(Path(__file__).resolve()), operation, action], input=json.dumps(payload),
                            capture_output=True, encoding='utf-8', timeout=120)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'Не удалось прочитать или восстановить пользовательские настройки.')
    return json.loads(result.stdout)


def rpm_state():
    import dnf

    listing = printers.checked('rpm', '-qa', '--qf', '%{NAME}-%{EPOCHNUM}:%{VERSION}-%{RELEASE}.%{ARCH}\n', timeout=45)
    with dnf.Base() as base:
        last = base.history.last()
        return {'digest': hashlib.sha256('\n'.join(sorted(listing.splitlines())).encode()).hexdigest(),
                'transaction': last.tid if last else 0}


def system_paths(action):
    if action == 'refind':
        path = setup_actions.refind_config()
        return (path,) if path else ()
    if action == 'machine-id':
        return (Path('/etc/hostname'), *setup_actions.machine_id_paths())
    return SYSTEM_FILES.get(action, ())


def network_record():
    state = file_state(setup_actions.NETWORK_STATE)
    if state is None and setup_actions.NETWORK_TIMER.exists():
        return {'timer': file_state(setup_actions.NETWORK_TIMER)}
    return state


def capture(action, user, config=None):
    if action == 'network-disable':
        return {'network': network_record()}
    if action in PACKAGE_ACTIONS:
        return {'rpm': rpm_state()}
    result = {}
    if action in SYSTEM_FILES or action in {'machine-id', 'refind'}:
        result['files'] = {str(path): file_state(path) for path in system_paths(action)}
    if user and (action in USER_FILES or action in USER_BACKUPS or action in SHORTCUT_ACTIONS):
        result['user'] = user_command(user, 'capture', action, config=config)
        result['uid'] = pwd.getpwnam(user).pw_uid
    return result


def write(entry):
    btrfs_backups.write_json(STORE / (entry['id'] + '.json'), entry)
    fd = os.open(STORE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def perform(action, operation, *, user=None, snapshot=None, config=None):
    with track(action, user, snapshot, config=config) as entry:
        result = operation()
        if type(result) is int and result:
            entry['status'] = 'warning' if result == 2 else 'error'
        return result


@contextmanager
def track(action, user=None, snapshot=None, *, config=None):
    with locked():
        now = datetime.now().astimezone()
        latest = max((int(path.stem.split('-', 1)[0]) for path in STORE.glob('*.json') if ID.fullmatch(path.stem)), default=0)
        sequence = max(int(now.strftime('%Y%m%d%H%M%S%f')), latest + 1)
        key = f'{sequence:020d}-{uuid4().hex[:12]}'
        entry = {'id': key, 'time': now.isoformat(), 'action': action, 'user': user,
                 'snapshot': snapshot, 'status': 'started', 'method': 'unavailable'}
        if config:
            entry['config'] = config
        try:
            entry['before'] = capture(action, user, config)
        except (*ACTION_ERRORS, ImportError) as error:
            entry['problem'] = str(error)
        write(entry)
        try:
            yield entry
        except BaseException:
            entry['status'] = 'error'
            raise
        finally:
            if entry['status'] == 'started':
                entry['status'] = 'success'
            if 'before' in entry:
                try:
                    after = entry['after'] = capture(action, user, config)
                    before = entry['before']
                    same_rpm = 'rpm' in before and before['rpm']['digest'] == after['rpm']['digest']
                    if before and (before == after or same_rpm):
                        entry['method'] = 'unchanged'
                    elif 'network' in before and before['network'] is None and after['network'] is not None:
                        entry['method'] = 'direct'
                    elif 'rpm' in before and after['rpm']['transaction'] == before['rpm']['transaction'] + 1:
                        entry['method'] = 'direct'
                    elif before and ('files' in before or 'user' in before):
                        entry['method'] = 'direct'
                except (*ACTION_ERRORS, ImportError) as error:
                    entry['problem'] = str(error)
            if entry['method'] == 'unavailable' and entry.get('snapshot') and action not in NON_REVERSIBLE:
                entry['method'] = 'snapshot'
            write(entry)


def entries():
    for path in sorted(store_directory().glob('*.json'), reverse=True):
        if not ID.fullmatch(path.stem) or path.is_symlink():
            continue
        value = json.loads(path.read_text(encoding='utf-8'))
        if value.get('id') == path.stem:
            yield value


def list_actions():
    fields = ('id', 'time', 'action', 'user', 'snapshot', 'status', 'method', 'problem', 'undo')
    return [{key: entry[key] for key in fields if key in entry} for entry in entries()]


def undo_entry(entry):
    before, after = entry['before'], entry['after']
    action = entry['action']
    if 'network' in before:
        current = network_record()
        if current == before['network']:
            return 'Сеть уже восстановлена.'
        if current != after['network']:
            raise RuntimeError('Сохранённое состояние сети изменилось после этой операции.')
        setup_actions.restore_network(quiet=True)
    if 'rpm' in before:
        with printers.locked(timeout=5):
            current = rpm_state()['digest']
            if current == before['rpm']['digest']:
                return 'Состав пакетов уже восстановлен.'
            if current != after['rpm']['digest']:
                raise RuntimeError('Состав пакетов изменился после операции. Транзакция DNF не отменена.')
            printers.checked('dnf', '-y', '--setopt=clean_requirements_on_remove=False', 'history', 'undo',
                             str(after['rpm']['transaction']), timeout=1800)
            if rpm_state()['digest'] != before['rpm']['digest']:
                raise RuntimeError('DNF выполнил отмену, но исходный состав пакетов восстановлен не полностью.')
    if 'user' in before and pwd.getpwnam(entry['user']).pw_uid != before['uid']:
        raise RuntimeError('Учётная запись была заменена после этой операции.')
    if 'files' in before:
        restore_files(system_paths(action), before['files'], after['files'])
    if 'user' in before:
        return user_command(entry['user'], 'restore', action, [before['user'], after['user']], config=entry.get('config'))
    if action == 'machine-id':
        return 'Исходные файлы имени ПК и machine-id восстановлены. Перезагрузите компьютер.'
    return ''


def undo(*, entry_id=None, actions=None, user=None):
    with locked():
        selected = []
        for entry in entries():
            if entry_id is not None and entry['id'] != entry_id:
                continue
            if user is not None and entry.get('user') not in (user, None):
                continue
            if actions is not None and entry['action'] not in actions:
                continue
            if entry.get('undo') or entry['method'] == 'unchanged':
                continue
            selected.append(entry)
        if entry_id is not None and not selected:
            raise ValueError('Выбранное действие уже отменено или недоступно.')
        report = []
        for entry in selected:
            outcome = {'id': entry['id'], 'action': entry['action'], 'ok': False}
            if entry['method'] != 'direct':
                outcome['detail'] = ('Для отмены используйте системную копию ' + entry['snapshot']
                                     if entry['method'] == 'snapshot' else 'Нет данных для точечной отмены.')
            else:
                try:
                    outcome['detail'] = undo_entry(entry)
                except (*ACTION_ERRORS, ImportError) as error:
                    outcome['detail'] = str(error)
                else:
                    outcome['ok'] = True
                    entry['undo'] = datetime.now().astimezone().isoformat()
                    write(entry)
            report.append(outcome)
        if actions is not None:
            for action in sorted(set(actions) - {entry['action'] for entry in selected}):
                report.append({'action': action, 'ok': None, 'detail': 'Нет активных записей для отмены на этом ПК.'})
        return report


def read_profile(source, allowed):
    fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('Выберите обычный файл профиля отмены.')
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError('Профиль отмены должен быть размером до 64 КиБ.')
    request = json.loads(data)
    if (not isinstance(request, dict) or type(request.get('version')) is not int
            or request['version'] != 1 or request.get('mode') != 'undo'):
        raise ValueError('Неизвестный формат профиля отмены.')
    actions = request.get('actions')
    if not isinstance(actions, list) or not actions or any(not isinstance(key, str) or key not in allowed for key in actions):
        raise ValueError('Профиль отмены содержит неизвестные действия.')
    return actions


if __name__ == '__main__':
    if os.geteuid() == 0:
        sys.exit('Пользовательские файлы восстанавливаются без прав root.')
    try:
        operation, action = sys.argv[1:]
        if operation == 'capture':
            result = user_state(action)
        elif operation == 'restore':
            result = user_restore(action, *json.load(sys.stdin))
        elif operation == 'restore-backup' and action in {'restore-desktop', 'restore-configs'}:
            saved = UserBackups().restore(USER_BACKUPS[action], *json.load(sys.stdin))
            result = str(saved) if saved else None
        elif operation == 'delete-backups' and action in {'desktop', 'configs'}:
            result = UserBackups().delete_all(action, json.load(sys.stdin))
        else:
            raise ValueError('Неизвестная операция восстановления.')
        print(json.dumps(result, ensure_ascii=False))
    except ACTION_ERRORS as error:
        sys.exit(str(error))
