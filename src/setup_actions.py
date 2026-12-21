"""Individual setup-gia actions and their reversible network changes."""

import base64
from functools import cmp_to_key
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from uuid import uuid4

import printers
import startup_diagnostics as diagnostics


SETUP_PATHS = (Path('/usr/sbin/setup-gia'), Path('/usr/sbin/setup-gia-9'))
SETTINGS = {'disable-updates': ('rosa-update-system', 'rosa-update-system-nopass'),
            'disable-mos-identify': ('mos-identify',),
            'disable-mos-appstore': ('mos-appstore', 'mos-appstore-service'),
            'disable-sounds': ('oxygen-sounds',)}
NETWORK_TIMER = Path('/etc/systemd/system/network-off-until-datetime.timer')
TIMER_FORMAT = '%d.%m.%Y %H:%M'
NETWORK_STATE = Path('/var/lib/dno-gia/network-before.json')
TIME_OFFLINE = 4
TIME_OFFLINE_MESSAGE = 'Интернет отключён. Синхронизация времени недоступна.'
RULE = Path('/etc/polkit-1/rules.d/restrict_network_change.rules')
WPA = 'wpa_supplicant.service'
MANAGER = 'NetworkManager.service'
EXAM_USER = 'Examen'
SHA512_CRYPT = re.compile(r'\$6\$[./0-9A-Za-z]{1,16}\$[./0-9A-Za-z]{86}')
LOCAL_PASSWD = Path('/etc/passwd')
LOGIN_DEFS = Path('/etc/login.defs')
LOGIN_NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}')
SDDM_CONFIG = Path('/etc/sddm.conf')
SYSTEM_MACHINE_ID = Path('/etc/machine-id')
DBUS_MACHINE_ID = Path('/var/lib/dbus/machine-id')
PLASMA_SESSIONS = tuple(Path(path) for path in ('/usr/share/xsessions/01plasma.desktop',
                                               '/usr/share/xsessions/plasma.desktop',
                                               '/usr/share/wayland-sessions/plasmawayland.desktop'))
UNIT_STATES = {'enabled', 'enabled-runtime', 'disabled', 'static', 'indirect', 'masked', 'masked-runtime'}
CHROME_PACKAGES = ('google-chrome-stable', 'google-chrome-beta', 'google-chrome-unstable')
KERNEL_BRANCH = re.compile(r'[0-9A-Za-z][0-9A-Za-z._+-]*')
KERNEL_NAME = re.compile(r'kernel-(' + KERNEL_BRANCH.pattern + r')-generic')
KERNEL_VERSION = re.compile(r'(?:[1-9][0-9]*:)?[0-9][0-9A-Za-z._+~^]*-[0-9A-Za-z._+~^]+')
REFIND_PATHS = tuple(Path(root) / directory / 'refind.conf' for root in ('/boot/efi', '/efi', '/boot')
                     for directory in ('EFI/Refind', 'EFI/refind', 'EFI/BOOT', 'refind'))


def refind_config():
    paths = {path.resolve() for path in REFIND_PATHS if path.is_file() and not path.is_symlink()}
    if len(paths) > 1:
        raise RuntimeError('Обнаружено несколько конфигураций rEFInd. Определите, какая из них используется при загрузке.')
    return next(iter(paths), None)


def timer_deadline():
    try:
        lines = NETWORK_TIMER.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        if line.strip().startswith('OnCalendar='):
            try:
                return datetime.strptime(line.split('=', 1)[1].strip(), '%Y-%m-%d %H:%M:%S').strftime(TIMER_FORMAT)
            except ValueError:
                break
    return 'неизвестно'


def reset_timer():
    if any(p != NETWORK_TIMER for p in NETWORK_TIMER.parent.glob('network-off-until-*.timer')):
        raise RuntimeError('Обнаружены другие сетевые таймеры. Проверьте setup-gia show-timers.')
    setup('reset-timers')
    if NETWORK_TIMER.exists() or service_state(MANAGER)['ActiveState'] != 'active':
        raise RuntimeError('Не удалось подтвердить отмену таймера и запуск NetworkManager.')


def timed_network(deadline, user):
    target = datetime.strptime(deadline, TIMER_FORMAT)
    with printers.locked():
        if target.timestamp() < time.time() + 60:
            raise ValueError('Укажите время минимум на одну минуту вперёд.')
        if NETWORK_STATE.exists() or any(NETWORK_TIMER.parent.glob('network-off-until-*.timer')):
            raise RuntimeError('Сначала восстановите сеть или отмените действующий таймер.')
        helper = ensure_setup()
        files = printers.checked('rpm', '-ql', helper.name).splitlines()
        for filename in ('turn_network_on.sh', 'turn_network_off.sh'):
            if not any(path.endswith('/' + filename) and os.access(path, os.X_OK) for path in files):
                raise RuntimeError(f'Отсутствует исполняемый файл {filename}. Проверьте пакет {helper.name}.')
        if not Path('/lib/systemd/system/network-off-until-datetime.service').is_file():
            raise RuntimeError('Не найдена служба автоматического включения сети.')
        before = network_state()
        try:
            setup('disable-network-for-while', target.strftime('%Y-%m-%d-%H-%M'), user=user)
            if (timer_deadline() != target.strftime(TIMER_FORMAT)
                    or printers.command('systemctl', 'is-active', '--quiet', NETWORK_TIMER.name).returncode
                    or service_state(MANAGER)['ActiveState'] != 'inactive'):
                raise RuntimeError('Не подтверждено отключение сети с действующим таймером.')
        except (OSError, RuntimeError, subprocess.SubprocessError):
            try:
                if NETWORK_TIMER.exists():
                    reset_timer()
                else:
                    setup('enable-network')
            finally:
                restore_network_state(before)
            raise
        print(f'Автоматическое включение сети: {deadline}', flush=True)


def host_state():
    result = {'network': NETWORK_STATE.exists(), 'refind': any(p.is_file() and not p.is_symlink() for p in REFIND_PATHS)}
    result['network_until'] = timer_deadline()
    if result['network_until']:
        result['network'] = True
    result['chrome'] = any(printers.command('rpm', '-q', package).returncode == 0 for package in CHROME_PACKAGES)
    return result


def write_file(path, contents, mode, owner=(0, 0)):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stage = Path(stream.name)
        try:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
            info = stage.stat()
            if stat.S_IMODE(info.st_mode) != mode:
                os.chmod(stage, mode)
            if (info.st_uid, info.st_gid) != tuple(owner):
                os.chown(stage, *owner)
            stage.replace(path)
        finally:
            stage.unlink(missing_ok=True)


def active_graphical_user():
    session = printers.checked('loginctl', 'show-seat', 'seat0', '-p', 'ActiveSession', '--value', timeout=5).strip()
    if not session:
        return None
    values = dict(line.split('=', 1) for line in printers.checked(
        'loginctl', 'show-session', session, '-p', 'Name', '-p', 'Type', '-p', 'Class', timeout=5).splitlines() if '=' in line)
    if values.get('Type') in {'x11', 'wayland'} and values.get('Class') == 'user':
        return values.get('Name')
    return None


def autologin_name(value):
    if not isinstance(value, str) or not LOGIN_NAME.fullmatch(value) or value == 'root':
        raise ValueError('Укажите имя обычного пользователя для автовхода.')
    return value


def autologin_users(create_examen=False):
    limits = dict(re.findall(r'^\s*(UID_MIN|UID_MAX)\s+(\d+)\b',
                             LOGIN_DEFS.read_text() if LOGIN_DEFS.is_file() else '', re.M))
    minimum, maximum = int(limits.get('UID_MIN', 1000)), int(limits.get('UID_MAX', 60000))
    records = [line.split(':') for line in LOCAL_PASSWD.read_text().splitlines()]
    users = {row[0] for row in records if len(row) == 7 and row[2].isdigit()
             and max(1, minimum) <= int(row[2]) <= maximum and row[0] != 'root'
             and LOGIN_NAME.fullmatch(row[0]) and Path(row[6]).name not in ('false', 'nologin')}
    if create_examen and not any(row[0] == EXAM_USER for row in records):
        users.add(EXAM_USER)
    return sorted(users, key=lambda name: (name != EXAM_USER, name.casefold()))


def validate_autologin_user(value, create_examen=False):
    name = autologin_name(value)
    if name not in autologin_users(create_examen=create_examen):
        raise ValueError(f'Учётная запись {name} недоступна для автовхода. Выберите локального пользователя.')
    return name


def sddm_autologin_config(contents, session, user=EXAM_USER):
    settings = f'User={autologin_name(user)}\nSession={session}\nRelogin=false\n'
    output = []
    in_autologin = False
    added = False
    for line in contents.splitlines(keepends=True):
        section = re.match(r'^\s*\[([^]]+)\]', line)
        if section:
            in_autologin = section[1] == 'Autologin'
            output.append(line if line.endswith('\n') else line + '\n')
            if in_autologin and not added:
                output.append(settings)
                added = True
        elif not in_autologin or not re.match(r'^\s*(User|Session|Relogin)\s*=', line):
            output.append(line)
    if not added:
        output.append(('\n\n' if contents.strip() else '') + '[Autologin]\n' + settings)
    return ''.join(output)


def valid_exam_password_hash(value):
    return isinstance(value, str) and SHA512_CRYPT.fullmatch(value) is not None


def exam_password_hash(password):
    data = password.encode('utf-8')
    if not data or len(data) > 256 or any(separator in data for separator in (b'\n', b'\r', b'\x00')):
        raise ValueError('Введите непустой пароль Examen длиной до 256 байт без переносов строк.')
    result = subprocess.run(['/usr/bin/openssl', 'passwd', '-6', '-stdin'],
                            input=data + b'\n', stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=True, timeout=10)
    encoded = result.stdout.decode('ascii').strip()
    if not valid_exam_password_hash(encoded):
        raise RuntimeError('Не удалось сформировать хеш пароля Examen.')
    return encoded


def exam_user_exists():
    try:
        pwd.getpwnam(EXAM_USER)
    except KeyError:
        return False
    return True


def reset_exam_home(account, home):
    if home != Path('/home') / EXAM_USER:
        raise RuntimeError('Пересоздание доступно для профиля с домашней папкой /home/Examen.')
    processes = printers.command('pgrep', '-u', str(account.pw_uid))
    if processes.returncode != 1:
        raise RuntimeError('Выйдите из всех сеансов Examen и повторите подготовку из другой учётной записи.')
    backup = Path(tempfile.mkdtemp(prefix='.dno-examen-backup-', dir=home.parent))
    staged = backup / 'new-home'
    saved = backup / EXAM_USER
    try:
        shutil.copytree('/etc/skel', staged, symlinks=True)
        printers.checked('chown', '-hR', '--', f'{account.pw_uid}:{account.pw_gid}', str(staged))
        staged.chmod(stat.S_IMODE(home.stat().st_mode))
        home.rename(saved)
        try:
            staged.rename(home)
        except OSError:
            saved.rename(home)
            raise
    finally:
        if staged.exists():
            shutil.rmtree(staged)
        if not saved.exists():
            backup.rmdir()
    print(f'Новый профиль Examen создан. Предыдущая домашняя папка сохранена в {saved}.', flush=True)


def prepare_exam_user(configured_hash=None, *, recreate=False):
    with printers.locked(timeout=5):
        try:
            account = pwd.getpwnam(EXAM_USER)
        except KeyError:
            account = None
        new_account = account is None
        if not new_account:
            local = any(line.split(':', 1)[0] == EXAM_USER for line in LOCAL_PASSWD.read_text().splitlines())
            if not local or account.pw_uid == 0:
                raise RuntimeError('Examen уже существует и не является обычной локальной учётной записью.')
        else:
            home = Path('/home') / EXAM_USER
            if home.exists() or home.is_symlink():
                raise RuntimeError(f'Домашний каталог {home} уже существует без локальной учётной записи Examen.')
            if configured_hash is not None and not valid_exam_password_hash(configured_hash):
                raise ValueError('Профиль содержит некорректный хеш пароля Examen.')
            password_hash = configured_hash or exam_password_hash(secrets.token_urlsafe(32))
            printers.checked('useradd', '--badnames', '--create-home', '--home-dir', str(home),
                             '--shell', '/bin/bash', '--groups', 'wheel', '--', EXAM_USER)
            account = pwd.getpwnam(EXAM_USER)
        home = Path(account.pw_dir)
        if not home.is_absolute() or home.is_symlink() or not home.is_dir() or home.stat().st_uid != account.pw_uid:
            raise RuntimeError('Домашний каталог Examen отсутствует или принадлежит другому пользователю.')

        printers.checked('usermod', '--append', '--groups', 'wheel', '--shell', '/bin/bash', '--', EXAM_USER)
        if recreate and not new_account:
            reset_exam_home(account, home)
        if new_account:
            subprocess.run(['/usr/sbin/chpasswd', '--encrypted'], input=f'{EXAM_USER}:{password_hash}\n',
                           encoding='ascii', check=True, timeout=10)
        print('Учётная запись Examen подготовлена и добавлена в группу wheel.', flush=True)


def configure_autologin(user):
    with printers.locked(timeout=5):
        user = validate_autologin_user(user)
        manager = printers.checked('systemctl', 'show', 'display-manager', '-p', 'Id', '--value').strip()
        session = next((path for path in PLASMA_SESSIONS if path.is_file()), None)
        if manager != 'sddm.service' or session is None:
            raise RuntimeError('Для автовхода нужны дисплейный менеджер SDDM и сеанс KDE Plasma.')
        config = SDDM_CONFIG.resolve()
        info = config.stat() if config.exists() else None
        contents = config.read_text(encoding='utf-8') if info else ''
        new_config = sddm_autologin_config(contents, session.name, user)
        if new_config != contents:
            write_file(config, new_config.encode('utf-8'), stat.S_IMODE(info.st_mode) if info else 0o644,
                       (info.st_uid, info.st_gid) if info else (0, 0))
        print(f'Автоматический вход в KDE Plasma настроен для {user}.', flush=True)


def time_synchronized(timeout=5):
    synced = printers.checked('timedatectl', 'show', '-p', 'NTPSynchronized', '--value', timeout=timeout).strip() == 'yes'
    return synced, 'Системные часы синхронизированы.' if synced else 'Синхронизация системных часов не подтверждена.'


def set_local_time(value):
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}', value):
        raise ValueError('Некорректный формат даты и времени.')
    datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
    with printers.locked(timeout=5):
        was_enabled = printers.checked('timedatectl', 'show', '-p', 'NTP', '--value', timeout=5).strip() == 'yes'
        if was_enabled:
            printers.checked('timedatectl', 'set-ntp', 'false', timeout=10)
        try:
            printers.checked('timedatectl', 'set-time', value, timeout=10)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            if was_enabled:
                printers.checked('timedatectl', 'set-ntp', 'true', timeout=10)
            raise
    print('Дата и время установлены вручную.', flush=True)
    return 0


def synchronize_time():
    with printers.locked(timeout=5):
        if NETWORK_STATE.exists() or not diagnostics.internet(tolerate_certificate_error=True)[0]:
            print(TIME_OFFLINE_MESSAGE, flush=True)
            return TIME_OFFLINE
        if not time_synchronized()[0]:
            printers.checked('timedatectl', 'set-ntp', 'true', timeout=10)
            deadline = time.monotonic() + 25
            remaining = deadline - time.monotonic()
            while remaining > 0:
                time.sleep(min(1, remaining))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    continue
                try:
                    synced, _ = time_synchronized(timeout=min(5, remaining))
                except subprocess.TimeoutExpired:
                    synced = False
                if synced:
                    break
                remaining = deadline - time.monotonic()
            else:
                print('Служба NTP запущена. За 25 секунд синхронизация часов не подтвердилась.', flush=True)
                return 2
        print('Системные часы синхронизированы.', flush=True)
        return 0


def kernel_versions():
    import rpm

    arch = os.uname().machine
    result = printers.checked('/usr/bin/dnf', '-q', '--refresh', 'repoquery', '--available',
                              f'--arch={arch},noarch', '--qf', '%{name} %{epoch} %{version} %{release}',
                              'task-kernel-*-generic', 'kernel-*-generic', timeout=90)
    rows = [line.split() for line in result.splitlines()]
    tasks = {row[0][5:] for row in rows if len(row) == 4 and row[0].startswith('task-')
             and KERNEL_NAME.fullmatch(row[0][5:])}
    if not tasks:
        raise RuntimeError('В подключённых репозиториях не найдены пакеты task-kernel-*-generic.')
    packages = {tuple(row) for row in rows if len(row) == 4 and row[0] in tasks}
    versions = []
    by_evr = cmp_to_key(rpm.labelCompare)
    for name, epoch, version, release in sorted(packages, key=lambda row: (by_evr(row[1:]), row[0]), reverse=True):
        version = f'{version}-{release}'
        if epoch != '0':
            version = f'{epoch}:{version}'
        if KERNEL_VERSION.fullmatch(version):
            versions.append(f'{KERNEL_NAME.fullmatch(name)[1]}/{version}')
    return versions


def install_kernel(selection):
    branch, separator, version = selection.partition('/')
    if not separator:
        version = selection
        branch = '.'.join(version.split(':')[-1].split('.')[:2])
    if not KERNEL_BRANCH.fullmatch(branch) or not KERNEL_VERSION.fullmatch(version):
        raise ValueError('Выберите доступную версию ядра из списка.')
    name = f'kernel-{branch}-generic'
    task = f'task-{name}'
    arch = os.uname().machine
    package = f'{name}-{version}.{arch}'
    with printers.locked():
        subprocess.run(['/usr/bin/dnf', '-y', '--setopt=installonly_limit=0', 'install', task, package],
                       check=True, stdin=subprocess.DEVNULL)
        printers.checked('rpm', '-q', task)
        installed = printers.checked('rpm', '-q', '--qf', '%{EPOCHNUM}:%{VERSION}-%{RELEASE}\n',
                                     f'{name}.{arch}').splitlines()
        if (version if ':' in version else f'0:{version}') not in installed:
            raise RuntimeError(f'RPM не подтвердил установку ядра {version}.')
    print(f'Ядро {version} установлено. Для загрузки с ним нужна перезагрузка.', flush=True)
    return 0


def ensure_setup(*, stdout=None):
    def installed():
        return next((p for p in SETUP_PATHS if p.is_file() and os.access(p, os.X_OK)), None)

    path = installed()
    if path:
        return path
    for package in SETUP_PATHS:
        subprocess.run(['dnf', '-y', 'install', package.name], stdin=subprocess.DEVNULL, stdout=stdout)
        path = installed()
        if path:
            return path
    raise RuntimeError('Не найден исполняемый файл setup-gia или setup-gia-9.')


def setup(*actions, user=None, stdout=None):
    args = [str(ensure_setup(stdout=stdout)), *actions, '-y']
    if user:
        args += ['--user', user]
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL, stdout=stdout)


def change_setting(action, user=None):
    if action not in SETTINGS:
        raise ValueError('Недопустимая команда setup-gia.')
    packages = SETTINGS[action]
    with printers.locked(timeout=5):
        if not any(printers.command('rpm', '-q', package).returncode == 0 for package in packages):
            print('Пакеты уже отсутствуют: ' + ', '.join(packages), flush=True)
            return
        ensure_setup()
        setup(action, user=user)
        remaining = [package for package in packages if printers.command('rpm', '-q', package).returncode == 0]
        if remaining:
            raise RuntimeError('Команда setup-gia не подтвердила удаление: ' + ', '.join(remaining))
        print('Проверено удаление пакетов: ' + ', '.join(packages), flush=True)


def radio(device='wifi'):
    value = printers.checked('nmcli', '-t', '-f', device.upper(), 'general', 'status').strip()
    if value not in {'enabled', 'disabled'}:
        raise RuntimeError('NetworkManager не вернул состояние Wi-Fi.')
    return value


def service_state(unit=WPA):
    result = printers.checked('systemctl', 'show', unit, '-p', 'LoadState', '-p', 'ActiveState', '-p', 'UnitFileState')
    return dict(line.split('=', 1) for line in result.splitlines() if '=' in line)


def manager_state():
    state = service_state(MANAGER)
    if state.get('LoadState') != 'loaded' or state.get('UnitFileState') not in UNIT_STATES or state.get('ActiveState') != 'active':
        raise RuntimeError('Состояние NetworkManager нельзя надёжно восстановить.')
    networking = printers.checked('nmcli', 'networking').strip()
    if networking not in {'enabled', 'disabled'}:
        raise RuntimeError('NetworkManager не вернул состояние сетевых соединений.')
    return {'manager': state, 'networking': networking, 'wwan': radio('wwan')}


def network_state():
    state = service_state()
    if state.get('LoadState') not in {'loaded', 'masked'} or state.get('UnitFileState') not in UNIT_STATES or state.get('ActiveState') not in {'active', 'inactive'}:
        raise RuntimeError('Состояние wpa_supplicant нельзя надёжно восстановить. Ограничения сети не применены.')
    saved = None
    if RULE.exists() or RULE.is_symlink():
        info = RULE.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError('Сетевое правило Polkit не является обычным файлом.')
        saved = {'content': base64.b64encode(RULE.read_bytes()).decode('ascii'), 'mode': stat.S_IMODE(info.st_mode),
                 'owner': [info.st_uid, info.st_gid]}
    return {'wifi': radio(), 'service': state, 'rule': saved, **manager_state()}


def restore_service(unit, previous):
    def set_startup(command, state):
        mode = ('--runtime',) if state.endswith('-runtime') else ()
        printers.checked('systemctl', *mode, command, unit)

    expected = previous['UnitFileState']
    current = service_state(unit)['UnitFileState']
    if current != expected and current.startswith('masked'):
        set_startup('unmask', current)
        current = service_state(unit)['UnitFileState']
    if current != expected:
        if current.startswith('enabled'):
            set_startup('disable', current)
        if expected.startswith('enabled'):
            set_startup('enable', expected)
        elif expected.startswith('masked'):
            set_startup('mask', expected)
    current = service_state(unit)
    if current['UnitFileState'] != expected:
        raise RuntimeError(f'{unit}. Ожидалось состояние запуска {expected}, получено {current["UnitFileState"]}.')
    if current['ActiveState'] != previous['ActiveState']:
        printers.checked('systemctl', 'start' if previous['ActiveState'] == 'active' else 'stop', unit)
    if service_state(unit)['ActiveState'] != previous['ActiveState']:
        raise RuntimeError(f'{unit}. Не удалось восстановить состояние службы.')


def restore_network_state(before):
    if 'manager' in before:
        restore_service(MANAGER, before['manager'])
    restore_service(WPA, before['service'])
    saved = before['rule']
    changed = False
    if saved is None:
        if RULE.exists() or RULE.is_symlink():
            RULE.unlink()
            changed = True
    else:
        wanted = base64.b64decode(saved['content'], validate=True)
        if RULE.is_symlink() or not RULE.is_file() or RULE.read_bytes() != wanted:
            write_file(RULE, wanted, saved['mode'], saved['owner'])
            changed = True
        elif stat.S_IMODE(RULE.stat().st_mode) != saved['mode'] or [RULE.stat().st_uid, RULE.stat().st_gid] != saved['owner']:
            write_file(RULE, wanted, saved['mode'], saved['owner'])
            changed = True
    if changed:
        printers.checked('systemctl', 'restart', 'polkit.service')

    for device in ('wifi', 'wwan'):
        if device in before:
            value = before[device]
            if radio(device) != value:
                printers.checked('nmcli', 'radio', device, 'on' if value == 'enabled' else 'off')
            if radio(device) != value:
                raise RuntimeError(f'NetworkManager не восстановил сохранённое состояние {device}.')
    if 'networking' in before:
        value = before['networking']
        if printers.checked('nmcli', 'networking').strip() != value:
            printers.checked('nmcli', 'networking', 'on' if value == 'enabled' else 'off')
        if printers.checked('nmcli', 'networking').strip() != value:
            raise RuntimeError('NetworkManager не восстановил сохранённое состояние сети.')


def restrict_network(user=None):
    with printers.locked():
        if NETWORK_TIMER.exists():
            raise RuntimeError('Перед постоянным отключением сети отмените таймер.')
        if NETWORK_STATE.exists():
            before = json.loads(NETWORK_STATE.read_text(encoding='utf-8'))
            current = service_state(MANAGER)
            if 'manager' in before and current['UnitFileState'].startswith('masked') and current['ActiveState'] == 'inactive':
                print('Сеть уже отключена. Сохранено предыдущее состояние.', flush=True)
                return
            if 'manager' not in before:
                before.update(manager_state())
        else:
            before = network_state()
        ensure_setup()
        NETWORK_STATE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_file(NETWORK_STATE, json.dumps(before).encode('utf-8'), 0o600)
        directory_fd = os.open(NETWORK_STATE.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        try:
            setup('restrict-network-change', 'disable-wifi', user=user)
            package_files = printers.checked('rpm', '-ql', ensure_setup().name).splitlines()
            expected = next((Path(name) for name in package_files if name.endswith('/restrict_network_change.rules')), None)
            current = service_state()
            if (expected is None or not RULE.is_file() or RULE.read_bytes() != expected.read_bytes()
                    or radio() != 'disabled' or not current['UnitFileState'].startswith('masked') or current['ActiveState'] == 'active'):
                raise RuntimeError('Не удалось подтвердить применение ограничения сети.')
            setup('disable-network', user=user)
            current = service_state(MANAGER)
            if not current['UnitFileState'].startswith('masked') or current['ActiveState'] != 'inactive':
                raise RuntimeError('setup-gia не остановил и не заблокировал NetworkManager.')
        except (OSError, RuntimeError, subprocess.SubprocessError):
            restore_network_state(before)
            NETWORK_STATE.unlink()
            raise
        print('NetworkManager остановлен и заблокирован. Предыдущее состояние сети сохранено.', flush=True)


def restore_network(*, quiet=False):
    with printers.locked():
        if NETWORK_TIMER.exists():
            reset_timer()
            if not NETWORK_STATE.is_file():
                return
        if not NETWORK_STATE.is_file():
            raise RuntimeError('Нет сохранённого состояния сети для восстановления.')
        before = json.loads(NETWORK_STATE.read_text(encoding='utf-8'))
        if 'manager' not in before and service_state(MANAGER)['ActiveState'] == 'active':
            before.update(manager_state())
        try:
            if quiet:
                ensure_setup(stdout=subprocess.DEVNULL)
                setup('enable-network', stdout=subprocess.DEVNULL)
            else:
                ensure_setup()
                setup('enable-network')
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            if not quiet:
                print(f'Команда enable-network завершилась с ошибкой. Восстанавливаем сохранённые настройки сети. {error}', flush=True)
        restore_network_state(before)
        NETWORK_STATE.unlink()
        if not quiet:
            print('Восстановлены сетевые соединения, сохранённые настройки Wi-Fi и правило Polkit.', flush=True)


def configure_refind():
    with printers.locked():
        path = refind_config()
        if path is None:
            raise RuntimeError('Файл refind.conf не найден.')
        original = path.read_bytes()
        current = original.decode('utf-8')
        entry = re.compile(r'^\s*menuentry\s+["\']?MOS OS\b', re.I | re.M)
        lines = [line for line in current.splitlines() if not re.match(r'^\s*default_selection\s+', line, re.I)]
        esp = next((parent.parent for parent in path.parents if parent.parent.name.casefold() == 'efi'), None)
        if esp is not None and not entry.search(current):
            volume = esp.parent
            for vendor in ('mos', 'MOS', 'mos12', 'MOS12'):
                grub = esp / vendor / 'grubx64.efi'
                if grub.is_file():
                    loader = esp / vendor / 'shimx64.efi'
                    if not loader.is_file():
                        loader = grub
                    lines.extend(('', 'menuentry "MOS OS" {', '    loader /' + loader.relative_to(volume).as_posix(), '}'))
                    break
        lines.append('default_selection "MOS OS"')
        newline = '\r\n' if '\r\n' in current else '\n'
        changed = (newline.join(lines) + newline).encode('utf-8')
        if changed == original:
            print(f'МОС12 уже выбран по умолчанию: {path}', flush=True)
            return
        info = path.stat()
        backup = path.with_name(path.name + f'.dno-gia-{datetime.now():%Y%m%d-%H%M%S-%f}.bak')
        write_file(backup, original, stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid))
        write_file(path, changed, stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid))
        print(f'В {path} выбрана запись «MOS OS». Резервная копия: {backup}', flush=True)


def machine_id_paths():
    paths = (SYSTEM_MACHINE_ID,)
    if DBUS_MACHINE_ID.parent.is_dir() and DBUS_MACHINE_ID.resolve() != SYSTEM_MACHINE_ID:
        paths += (DBUS_MACHINE_ID,)
    if any(path.is_symlink() or (path.exists() and not path.is_file()) for path in paths):
        raise RuntimeError('Поддерживаются обычные файлы machine-id и стандартная ссылка D-Bus на /etc/machine-id.')
    return paths


def reset_machine_identity():
    paths = machine_id_paths()
    originals = {}
    for path in paths:
        mounted = printers.command('findmnt', '--mountpoint', str(path), '--noheadings', timeout=5)
        if mounted.returncode != 1:
            raise RuntimeError(f'Не удалось подтвердить, что {path} доступен для атомарной замены.')
        if path.exists():
            info = path.stat()
            originals[path] = (path.read_bytes(), stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid))
    new_id = (uuid4().hex + '\n').encode('ascii')
    while any(new_id.strip() == previous[0].strip() for previous in originals.values()):
        new_id = (uuid4().hex + '\n').encode('ascii')
    hostname = f'mos-{secrets.token_hex(3)}'
    changed = []
    restorecon = shutil.which('restorecon')
    try:
        for path in paths:
            write_file(path, new_id, 0o444)
            changed.append(path)
        checks = (*paths, DBUS_MACHINE_ID) if DBUS_MACHINE_ID.is_symlink() else paths
        if any(path.read_bytes() != new_id for path in checks):
            raise RuntimeError('Проверка записанного machine-id не прошла.')
        if restorecon:
            printers.checked(restorecon, *map(str, paths))
        printers.checked('hostnamectl', 'set-hostname', hostname)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        failures = []
        for path in reversed(changed):
            try:
                if path in originals:
                    write_file(path, *originals[path])
                    if restorecon:
                        printers.checked(restorecon, str(path))
                else:
                    path.unlink()
            except (OSError, RuntimeError, subprocess.SubprocessError) as rollback_error:
                failures.append(f'{path} — {rollback_error}')
        if failures:
            raise RuntimeError(f'Ошибка смены machine-id. Не удалось полностью вернуть исходные файлы. {". ".join(failures)}') from error
        raise
    print(f'Имя ПК изменено на {hostname}. Новый machine-id записан и проверен. Перезагрузите компьютер.', flush=True)


def reset_kde_desktops():
    if os.geteuid() == 0:
        raise RuntimeError('Настройки KDE нужно применять от имени пользователя рабочего стола.')
    socket = Path('/run/user') / str(os.getuid()) / 'bus'
    address = os.environ.get('DBUS_SESSION_BUS_ADDRESS') or (f'unix:path={socket}' if socket.is_socket() else '')
    service = 'org.kde.KWin'
    if address:
        bus = ('busctl', f'--address={address}', '--timeout=5s')
        owner = printers.checked(*bus, 'call', 'org.freedesktop.DBus', '/org/freedesktop/DBus',
                                 'org.freedesktop.DBus', 'NameHasOwner', 's', service).strip()
        if owner == 'b true':
            target = (service, '/VirtualDesktopManager', 'org.kde.KWin.VirtualDesktopManager')

            def desktops():
                data = printers.checked(*bus, '--json=short', 'get-property', *target, 'desktops')
                return [item[1] for item in sorted(json.loads(data)['data'])]

            current = desktops()
            if not current:
                raise RuntimeError('KWin не вернул список рабочих столов.')
            main, *extra = current
            if extra:
                printers.checked(*bus, 'set-property', *target, 'current', 's', main)
                for desktop in reversed(extra):
                    printers.checked(*bus, 'call', *target, 'removeDesktop', 's', desktop)
                printers.checked(*bus, 'set-property', *target, 'rows', 'u', '1')
            if desktops() != [main]:
                raise RuntimeError('KWin не подтвердил, что остался один рабочий стол.')
            print('В KDE оставлен только первый рабочий стол.', flush=True)
            return
        if owner != 'b false':
            raise RuntimeError('Не удалось определить состояние сеанса KWin.')

    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'kwinrc'
    writer = shutil.which('kwriteconfig5') or shutil.which('kwriteconfig6')
    if not writer:
        raise RuntimeError('Не найдена утилита записи настроек KDE.')
    config.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.dno-kwin-', dir=config.parent) as temp:
        staged = Path(temp) / 'kwinrc'
        desktop_keys = []
        if config.is_file():
            shutil.copy2(config, staged)
            group = re.search(r'^\[Desktops\][^\S\n]*\n(.*?)(?=^\[|\Z)', staged.read_text(encoding='utf-8'), re.M | re.S)
            if group:
                desktop_keys = re.findall(r'^((?:Name|Id)_(?:[2-9]|[1-9][0-9]+))=', group[1], re.M)
        for key in desktop_keys:
            printers.checked(writer, '--file', str(staged), '--group', 'Desktops', '--key', key, '--delete')
        for key in ('Number', 'Rows'):
            printers.checked(writer, '--file', str(staged), '--group', 'Desktops', '--key', key, '1')
        reader = str(Path(writer).with_name('kreadconfig' + writer[-1]))
        if printers.checked(reader, '--file', str(staged), '--group', 'Desktops', '--key', 'Number').strip() != '1':
            raise RuntimeError('Не удалось сохранить число рабочих столов KDE.')
        staged.replace(config)
    print('Настройки сохранены. При следующем входе в KDE будет один рабочий стол.', flush=True)


if __name__ == '__main__':
    actions = {'machine-id': reset_machine_identity, 'kde-desktops': reset_kde_desktops}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        sys.exit('Неизвестное действие настройки системы.')
    try:
        actions[sys.argv[1]]()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
