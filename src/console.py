"""Command-line preparation, diagnostics and programming environment checks."""

from datetime import datetime
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

import cryptopro_license
import exam_software
import install_bundle
import ide_checks
import preparation_profile
import printers
import recovery
import scanner
import setup_actions
import startup_diagnostics as diagnostics
import station_versions


def configure_printer():
    devices, _ = printers.discover(privileged=True)
    if any(device.queue for device in devices) or diagnostics.configured_printer()[0]:
        print('Постоянная очередь печати уже настроена.', flush=True)
        return 0
    available = [device for device in devices if device.uri]
    if len(available) != 1:
        print('Для автоматической настройки требуется один обнаруженный принтер с адресом CUPS.', flush=True)
        return 2
    try:
        printers.install(available[0], make_default=True)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'Принтер: {error}', flush=True)
        return 2
    return 0


def environment_versions(satisfied, installed):
    versions = {name: tuple(sorted(package.spec() for key in names for package in installed.get(key, [])))
                for name, names in diagnostics.TEST_PACKAGES.items() if all(key in satisfied for key in names)}
    if 'Eclipse' in versions:
        archive = exam_software.eclipse_directory()
        if archive is not None:
            versions['Eclipse'] += (archive.name,)
    return versions


def history_path(user=None):
    if user:
        try:
            base = Path(pwd.getpwnam(user).pw_dir) / '.local/state'
        except KeyError:
            raise ValueError('Указанная учётная запись не найдена.') from None
    else:
        base = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    return base / 'dno-gia' / 'ide-checks.json'


def check_environments():
    if os.geteuid() == 0:
        raise RuntimeError('Запустите проверку сред от пользователя рабочего сеанса без sudo.')
    installed, satisfied = diagnostics.inventory()
    versions = environment_versions(satisfied, installed)
    if not versions:
        print('Среды программирования для проверки не установлены.')
        return 2
    results = {}

    def report(name, state, detail):
        label = 'Проверено' if state is True else 'Ошибка' if state is False else 'Требуется первый запуск или проверка'
        print(f'{name}: {label}. {detail}', flush=True)
        if state is not None:
            results[name] = ide_checks.EnvironmentResult(versions[name], datetime.now().astimezone(), state, detail)

    try:
        ide_checks.run_checks(list(versions), report)
    finally:
        if results:
            ide_checks.save_history(history_path(), results)
    return 1 if any(record.state is False for record in results.values()) else (
        0 if sum(record.state is True for record in results.values()) == len(versions) else 2)


def show_readiness(user=None, *, system=False, exams=None):
    online = diagnostics.attempt(diagnostics.internet)
    if system:
        os_name = next((line.split('=', 1)[1].strip('"') for line in
                        Path('/etc/os-release').read_text(encoding='utf-8').splitlines()
                        if line.startswith('PRETTY_NAME=')), 'Linux')
        host = os.uname()
        print(f'Имя ПК: {host.nodename}\nОС: {os_name}\nПользователь: {user or pwd.getpwuid(os.getuid()).pw_name}')
        print(f'Ядро: {host.release}\nСвободно на /: {shutil.disk_usage("/").free / 2**30:.1f} ГиБ')
        print(f'Местное время: {datetime.now().astimezone():%d.%m.%Y %H:%M:%S %Z}')
        print(f'Интернет: {online[1]}', flush=True)
        for title, operation in (('Репозитории МОС', diagnostics.repositories),
                                 ('Синхронизация времени', setup_actions.time_synchronized)):
            print(f'{title}: {diagnostics.attempt(operation)[1]}', flush=True)
    try:
        installed, satisfied = diagnostics.inventory()
    except (OSError, RuntimeError, ImportError, subprocess.SubprocessError) as error:
        print(f'Пакеты: {error}', flush=True)
        versions, satisfied = {}, None
    else:
        versions = environment_versions(satisfied, installed)
    try:
        history = ide_checks.read_history(history_path(user))
    except (OSError, ValueError):
        history = {}
    tests = {name: (record.state, record.detail) for name, record in history.items()
             if versions.get(name) == record.versions}
    license_active = bool(cryptopro_license.query())
    license_note = 'активирован' if license_active else (
        'не активирован' if cryptopro_license.installed() else 'не установлен')
    packages, total_crypto = len(cryptopro_license.installed_packages()), len(cryptopro_license.RPM_PACKAGES)
    crypto_ready = license_active and packages == total_crypto
    print(f'\nКриптоПро CSP: {packages}/{total_crypto} пакетов · {license_note}', flush=True)
    printer = diagnostics.attempt(diagnostics.configured_printer)
    power = diagnostics.attempt(diagnostics.power_saving)
    try:
        station_checks = station_versions.readiness(station_versions.audit(online[0] is True))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f'Сверка версий станций: {error}', flush=True)
        station_checks = {}
    results = diagnostics.exam_results(satisfied, printer, power, tests, station_checks)
    if exams:
        results = {name: checks for name, checks in results.items() if name in exams}
    print('Готовность к экзаменам', flush=True)
    for exam, checks in results.items():
        ready = all(state is True for state, _ in checks.checks)
        print(f'\n{exam} — {"готово" if ready else "не готово"}')
        for state, detail in checks.checks:
            marker = '✓' if state is True else '✗' if state is False else '—'
            print(f'  {marker} {detail}')
    return 0 if system or (crypto_ready and all(state is True for checks in results.values() for state, _ in checks.checks)) else 1


def install_crypto_with_retry(report, path, url):
    while True:
        try:
            return cryptopro_license.install_bundle(report, path=path, url=url)
        except cryptopro_license.ArchiveSourceError as error:
            print(f'Архив КриптоПро недоступен. {error}', flush=True)
        while True:
            try:
                location = input('Укажите другую HTTPS-ссылку или путь к архиву. Enter — пропустить: ').strip()
            except EOFError:
                location = ''
            if not location:
                print('Установка КриптоПро пропущена.', flush=True)
                return 2
            try:
                source = cryptopro_license.installer_source(location)
            except ValueError as error:
                print(error, flush=True)
            else:
                path, url = source.get('cryptopro_installer_path'), source.get('cryptopro_installer_url')
                break


def prepare(args, run_preparation, action_names, conditional, choose_user, *, scope=None, scope_actions=None):
    if os.geteuid() != 0:
        raise RuntimeError('Запустите консольную подготовку через sudo.')
    full = args.full is not None
    source = args.full if full else args.manual
    profile = preparation_profile.read(source) if source else preparation_profile.Profile()
    if full and scope is None and profile.exam_scope and scope_actions:
        scope = profile.exam_scope, scope_actions(*profile.exam_scope.split('-', 1))
    unknown = set(profile.actions) - set(action_names)
    if unknown:
        raise ValueError('Профиль содержит неизвестные действия подготовки.')
    answers = profile.answers
    if not answers.get('confirm', True):
        print('Подготовка отменена ответом из профиля.')
        return 0
    if scope:
        scope_id, actions = scope
        selected = list(actions)
    elif full:
        host = setup_actions.host_state()
        selected = [name for name in action_names if name not in conditional or host.get(conditional[name])]
    else:
        selected = list(profile.actions)
    for answer, step in (('rename', 'machine-id'), ('exam_user', 'exam-user'), ('network', 'network-disable'),
                         ('autologin', 'autologin')):
        if step in selected and not answers.get(answer, True):
            selected.remove(step)
    autologin_user = None
    if 'autologin' in selected:
        create_examen = 'exam-user' in selected
        autologin_user = profile.autologin_user
        if not autologin_user and (full or answers.get('autologin') is True):
            if answers.get('autologin') is True or setup_actions.EXAM_USER in setup_actions.autologin_users(create_examen):
                autologin_user = setup_actions.EXAM_USER
        elif not autologin_user:
            if not sys.stdin.isatty():
                raise ValueError('Для автовхода укажите autologin_user в JSON-профиле.')
            users = setup_actions.autologin_users(create_examen)
            print('Пользователи для автовхода: ' + (', '.join(users) or 'нет доступных учётных записей'))
            try:
                autologin_user = input('Имя пользователя для автовхода (Enter — пропустить): ').strip()
            except EOFError:
                autologin_user = None
        if autologin_user:
            setup_actions.validate_autologin_user(autologin_user, create_examen)
        else:
            selected.remove('autologin')
            if not selected:
                print('Настройка автовхода пропущена.')
                return 0
    if not selected:
        raise ValueError('В профиле нет действий для ручной подготовки.')
    uses_packages = bool(set(selected) & (set(install_bundle.STATIONS) | {'software-gia9', 'software-gia11', 'cryptopro'}))
    explicit_bundle = getattr(args, 'offline_bundle', None)
    if explicit_bundle and not uses_packages:
        raise ValueError('Для комплекта выберите установку станций, КриптоПро или экзаменационного ПО.')
    bundle = (Path(explicit_bundle).resolve() if explicit_bundle else install_bundle.discover(source, profile.packages)) if uses_packages else None
    if profile.packages.get('archive') and uses_packages and bundle is None:
        print('Комплект из профиля не найден. Используется обычная установка из репозиториев.', flush=True)
    user = setup_actions.EXAM_USER if 'exam-user' in selected else choose_user(args.user)
    if 'exam-user' not in selected and not user:
        try:
            user = setup_actions.active_graphical_user()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            user = None
    if user and 'exam-user' not in selected:
        history_path(user)
    defer_network = 'network-disable' in selected
    request = {'steps': selected, 'user': user, 'defer_network': defer_network, 'console': True,
               'full_preparation': full}
    embedded_crypto = False
    if bundle is not None:
        embedded_crypto = bool(install_bundle.inspect(bundle).get('cryptopro_sha256'))
        request.update(offline_bundle=str(bundle), offline_policy=profile.packages.get('offline_policy', 'use_verified'))
    if 'software-gia11' in selected:
        replace_yandex = answers.get('replace_yandex', full)
        if not full and 'replace_yandex' not in answers and sys.stdin.isatty():
            try:
                if exam_software.yandex_installer_present():
                    reply = input(exam_software.YANDEX_REPLACEMENT_QUESTION + '? [д/Н]: ').strip().lower()
                    replace_yandex = reply in {'д', 'да', 'y', 'yes'}
            except EOFError:
                pass
            except (OSError, subprocess.SubprocessError) as error:
                print(f'Не удалось проверить наличие пакета get-yandex-browser: {error}', flush=True)
        request['replace_yandex'] = replace_yandex
    if 'exam-user' in selected and setup_actions.exam_user_exists() and sys.stdin.isatty():
        try:
            answer = input('Examen уже существует. Введите 1, чтобы настроить поверх, '
                           '2, чтобы пересоздать профиль с сохранением старой папки, '
                           'или Enter для отмены: ').strip()
        except EOFError:
            answer = ''
        if answer not in ('1', '2'):
            print('Подготовка отменена.')
            return 0
        request['recreate_examen'] = answer == '2'
    request['system_backup'] = answers.get('system_backup', True)
    if answers.get('keep_one_backup') is True:
        request['keep_one_backup'] = True
    if autologin_user:
        request['autologin_user'] = autologin_user
    if scope:
        request['exam_scope'] = scope_id
    if profile.password_hash and 'exam-user' in selected:
        request['examen_password_hash'] = profile.password_hash
    if embedded_crypto and 'cryptopro' in selected:
        print('Установщик КриптоПро найден в комплекте.', flush=True)
    if profile.crypto_installer_url and 'cryptopro' in selected:
        request['cryptopro_installer_url'] = profile.crypto_installer_url
    elif 'cryptopro' in selected and not embedded_crypto:
        needs_installer = True
        if full:
            installed = cryptopro_license.bundle_health()
            needs_installer = len(installed['packages']) != len(cryptopro_license.RPM_PACKAGES) or bool(installed['damaged'])
        if needs_installer:
            if not sys.stdin.isatty():
                raise ValueError('Для установки КриптоПро укажите cryptopro_installer_url в JSON-профиле.')
            try:
                location = input('Установщик КриптоПро. Введите HTTPS-ссылку или путь к архиву: ')
            except EOFError:
                location = ''
            if not location.strip():
                print('Полная подготовка отменена.' if full else 'Ручная настройка отменена.')
                return 0
            request.update(cryptopro_license.installer_source(location))
    code = run_preparation(request)
    if code not in (0, 2):
        return code

    default_hardware = full and not (scope and scope_id.startswith('computer-'))
    if answers.get('printer', default_hardware):
        code = max(code, recovery.perform('printer-install', configure_printer, user=user))
    if answers.get('scanner', default_hardware):
        configured, detail = scanner.status()
        print(f'Сканер: {detail}', flush=True)
        if configured is not True:
            print('Для настройки сканера откройте графическую утилиту mos-scanner-prepare.', flush=True)
            code = max(code, 2)
    if full or defer_network:
        exams = None
        if scope:
            kind, level = scope_id.split('-', 1)
            names = diagnostics.EXAMS[:2] if kind == 'written' else diagnostics.EXAMS[2:]
            exams = names if level == 'both' else (names[0 if level == '9' else 1],)
        show_readiness(user, exams=exams)
    if defer_network:
        print('Заключительный шаг — отключение сети.', flush=True)
        recovery.perform('network-disable', lambda: setup_actions.restrict_network(user=user), user=user)
        print('Подготовка завершена (100 %).', flush=True)
    if answers.get('reboot', full):
        print('Запрошена перезагрузка.', flush=True)
        recovery.perform('reboot', lambda: printers.checked('systemctl', 'reboot'))
    return code
