"""Read-only startup and exam readiness checks on MOS12."""

from concurrent.futures import ThreadPoolExecutor
import re
import shutil
import time
from typing import NamedTuple
from urllib.parse import urlsplit

import exam_software
import ide_checks
import printers


EXAMS = ('Письменный ГИА-9', 'Письменный ГИА-11', 'КОГЭ', 'КЕГЭ')
STATIONS = ('GIA09_PPE_MSK', 'GIA11_PPE', 'koge')
REPOSITORY_HOST = 'repo.os.mos.ru'
REPOSITORY_MARKER = f'http://{REPOSITORY_HOST}/mos13/.sync-marker'
REPOSITORY_MAX_AGE_DAYS = 5
HIBERNATION_MODES = ('AllowHibernation', 'AllowHybridSleep', 'AllowSuspendThenHibernate')
TEST_PACKAGES = {'GNU C/C++': ('gcc', 'gcc-c++'), 'Python 3.11': ('python3.11', 'python3.11-idle'),
                 'Компилятор КуМир': ('kumir-all',), 'Компилятор PascalABC.NET': ('pascalabcnet',),
                 'КуМир': ('kumir-all',), 'PascalABC.NET': ('pascalabcnet',), 'Code::Blocks': ('codeblocks',),
                 'Python IDLE': ('python3.11-idle',), 'PyCharm': ('pycharm-community',), 'Wing IDE': ('wing-101',),
                 'BASIC-256': ('basic256',), 'Java 11': ('java-11-openjdk-devel',), '.NET 10': ('dotnet-sdk-10.0',),
                 'VS Code': ('vscode',), 'Расширения VS Code': ('vscode-exam-extensions',), 'Eclipse': ('eclipse-ide',)}


class ExamReadiness(NamedTuple):
    station: tuple
    equipment: tuple
    additional: tuple = ()

    @property
    def checks(self):
        return (*self.station, self.equipment, *self.additional)


def attempt(operation):
    try:
        return operation()
    except Exception as error:
        return None, str(error)


def head(url, https_only=False, tolerate_certificate_error=False):
    schemes = '=https' if https_only else '=http,https'
    result = printers.command('curl', '--silent', '--show-error', '--fail', '--location', '--head',
                              '--proto', schemes, '--proto-redir', schemes, '--connect-timeout', '2',
                              '--max-time', '5', url, timeout=7)
    if result.returncode:
        if tolerate_certificate_error and result.returncode == 60:
            # A clock that still needs NTP may put a valid certificate outside its validity period.
            return {}
        return None
    # Redirects and proxy CONNECT can introduce earlier header blocks.
    blocks = re.split(r'(?im)^HTTP/\S+\s+\d+[^\n]*\n', result.stdout)
    headers = {key.lower(): value.strip() for key, value in re.findall(r'^([\w-]+):\s*([^\n]+)', blocks[-1], re.M)}
    return headers


def internet(tolerate_certificate_error=False):
    urls = ('https://os.mos.ru/', 'https://it-help-school.ru/', 'https://www.iana.org/')
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        reachable = list(pool.map(lambda url: head(url, https_only=True,
                                                   tolerate_certificate_error=tolerate_certificate_error) is not None, urls))
    hosts = [urlsplit(url).hostname for url, accessible in zip(urls, reachable) if accessible]
    return (True, 'Доступ по HTTPS: ' + ', '.join(hosts)) if hosts else (False, 'Доступ к проверочным HTTPS-сайтам не подтверждён.')


def repositories():
    response = printers.command('curl', '-I', '-s', '-L', '--fail', '--max-time', '30',
                                REPOSITORY_MARKER, timeout=35)
    modified = ''
    error = ''
    if response.returncode or not response.stdout:
        error = f'Недоступен адрес {REPOSITORY_MARKER} (curl: код {response.returncode}).'
    else:
        values = re.findall(r'^Last-Modified:[^\S\n]*(.*)$', response.stdout, re.I | re.M)
        modified = values[-1].strip() if values else ''
        if not modified:
            error = 'Сервер не сообщил дату файла (нет Last-Modified).'
        else:
            timestamp = printers.command('date', '-d', modified, '+%s')
            if timestamp.returncode or not re.fullmatch(r'-?[0-9]+', timestamp.stdout.strip()):
                error = 'Сервер сообщил некорректную дату Last-Modified.'
            elif int(time.time()) - int(timestamp.stdout) > REPOSITORY_MAX_AGE_DAYS * 24 * 3600:
                error = (f'Зеркало не синхронизировалось больше {REPOSITORY_MAX_AGE_DAYS} дней '
                         f'(последняя синхронизация: {modified}).')

    hosts = printers.command('getent', 'hosts', REPOSITORY_HOST)
    addresses = hosts.stdout.split(maxsplit=1)
    address = addresses[0] if addresses else 'не определён'
    if not addresses and not error:
        error = 'Не удаётся получить IP-адрес зеркала.'
    if error:
        return False, (f'Обнаружены проблемы с сервером репозитория (IP: {address}).\n'
                       'Обратитесь в техподдержку, чтобы проверили сервер обновлений.\n'
                       f'Причина: {error}')
    return True, f'Сервер репозитория в порядке (IP: {address}, последняя синхронизация: {modified}).'


def configured_printer():
    queues, _ = printers.queue_rows()
    if not queues:
        return False, 'В CUPS нет настроенной постоянной очереди печати.'
    accepting = set(re.findall(r'^(\S+) accepting requests\b', printers.checked('lpstat', '-a'), re.M))
    available = [name for name, uri in queues.items() if name in accepting and printers.scheme(uri) in printers.BACKENDS]
    if not available:
        return False, 'Нет постоянной очереди принтера, принимающей задания.'
    listing = printers.checked('lpstat', '-p', ','.join(available))
    enabled = set(re.findall(r'^printer (\S+) [^\n]*\benabled since\b', listing, re.M))
    ready = [name for name in available if name in enabled]
    return bool(ready), ('Доступна очередь CUPS: ' + ', '.join(ready)) if ready else 'Все подходящие очереди CUPS остановлены.'


def power_saving():
    config = printers.checked('systemd-analyze', 'cat-config', 'systemd/sleep.conf')
    options = {}
    parts = re.split(r'^\s*\[([^\]]+)\]', config, flags=re.M)
    for section, body in zip(parts[1::2], parts[2::2]):
        if section == 'Sleep':
            options.update(re.findall(r'^\s*(Allow\w+)\s*=\s*(\w+)\s*$', body, re.M))
    if options.get('AllowSuspend', '').lower() in {'no', 'false', '0', 'off'}:
        return False, 'В systemd отключён сон от батареи.'
    if any(options.get(mode, '').lower() not in {'no', 'false', '0', 'off'} for mode in HIBERNATION_MODES):
        return False, 'В systemd не подтверждено отключение гибернации и смешанных режимов.'
    reader = shutil.which('kreadconfig5', path=printers.PATH) or shutil.which('kreadconfig6', path=printers.PATH)
    if not reader:
        return None, 'Проверка профилей KDE недоступна.'

    def profile_value(profile, group, key, default=''):
        return printers.checked(reader, '--file', 'powermanagementprofilesrc', '--group', profile, '--group', group,
                                 '--key', key, '--default', default).strip()

    for group, key, expected in (('DPMSControl', 'idleTime', {'-1', '0', ''}), ('DimDisplay', 'idleTime', {''}),
                                 ('SuspendSession', 'idleTime', {'0', ''}), ('HandleButtonEvents', 'lidAction', {'0'})):
        if profile_value('AC', group, key) not in expected:
            return False, f'В профиле KDE питания от сети не подтверждено отключение {group}.'
    for profile, label in (('Battery', 'от батареи'), ('LowBattery', 'при низком заряде')):
        idle_time = profile_value(profile, 'SuspendSession', 'idleTime')
        if (not re.fullmatch(r'[1-9][0-9]*', idle_time)
                or profile_value(profile, 'SuspendSession', 'suspendType') != '1'
                or profile_value(profile, 'HandleButtonEvents', 'lidAction') != '1'):
            return False, f'В KDE не настроен сон {label}.'
    return True, 'От сети сон и таймеры экрана отключены. От батареи включён сон по таймеру и при закрытии крышки.'


def inventory():
    import rpm

    needs = (*exam_software.requirements('all'), *(exam_software.Requirement(name) for name in (*STATIONS, 'mos-repos')))
    arch = printers.checked('rpm', '--eval', '%{_arch}').strip()
    installed = exam_software.system_packages(needs, arch)
    satisfied = {need.name for need in needs if any(exam_software.compatible(package, need, rpm.labelCompare)
                                                   for package in installed.get(need.name, []))}
    eclipse = exam_software.eclipse_directory()
    if eclipse is None:
        satisfied.discard('eclipse-ide')
    elif eclipse != exam_software.RPM_ECLIPSE:
        satisfied.add('eclipse-ide')
    return installed, satisfied


def installed_software(profile, satisfied):
    if satisfied is None:
        return None, 'Проверка пакетов не завершена.'
    missing = [need.title_with_version() for need in exam_software.requirements(profile) if need.name not in satisfied]
    return (False, 'Отсутствуют нужные версии: ' + ', '.join(missing)) if missing else (True, 'Комплект ПО установлен.')


def exam_results(satisfied, printer, power, tests, station_checks=None):
    def station(name):
        if station_checks is not None:
            return station_checks.get(name, (None, f'{name}: соответствие версии справочнику не подтверждено.'))
        state = None if satisfied is None else name in satisfied
        return (state, f'{name}: ' + ('установлен' if state else 'не установлен' if state is False else 'проверяется'))

    def programming(profile):
        if satisfied is not None:
            missing = [name for name in ide_checks.PROFILES[profile]
                       if not all(package in satisfied for package in TEST_PACKAGES[name])]
            if missing:
                return False, 'Не установлены нужные версии сред и инструментов: ' + ', '.join(missing)
        results = [(name, tests.get(name, (None, 'Проверка не завершена.'))) for name in ide_checks.PROFILES[profile]]
        incomplete = [name for name, (state, _) in results if state is not True]
        if incomplete:
            return (False if any(state is False for _, (state, _) in results) else None,
                    'Среды требуют проверки: ' + ', '.join(incomplete))
        return True, 'Выполнение тестового кода и запуск графических сред подтверждены.'

    return dict(zip(EXAMS, (
        ExamReadiness((station('GIA09_PPE_MSK'),), printer),
        ExamReadiness((station('GIA11_PPE'),), printer),
        ExamReadiness((station('koge'),), programming('koge'), (installed_software('koge', satisfied), power)),
        ExamReadiness((station('GIA11_PPE'),), programming('kege'), (installed_software('kege', satisfied), power)),
    )))
