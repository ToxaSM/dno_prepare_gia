"""Compare installed RPM versions with the maintained station reference."""

from dataclasses import dataclass
from functools import cmp_to_key
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import URLError

import printers
import release_updates


URL = 'https://raw.githubusercontent.com/ToxaSM/dno_prepare_gia/main/data/station-versions.json'
ROOT = Path(__file__).resolve().parent
LIMIT = 32_768
PACKAGE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]*')
VERSION = re.compile(r'[0-9]+(?:\.[0-9]+)+')
INSTALLED_QUERY = '%{NAME}\t%{VERSION}\n'
STATION_PACKAGES = ('GIA09_PPE_MSK', 'GIA11_PPE', 'koge', 'EGKR_MSK')


@dataclass(frozen=True)
class Difference:
    package: str
    name: str
    expected: str
    installed: tuple
    advice: str
    can_install: bool

    @property
    def message(self):
        versions = ', '.join(self.installed) if self.installed else 'станция не установлена'
        return f'Версия станции {self.name} должна быть {self.expected}. Ваша версия: {versions}.'


def parse_reference(raw):
    if len(raw) > LIMIT:
        raise ValueError('Справочник версий станций слишком большой.')
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get('schema') != 2:
        raise ValueError('Неизвестный формат справочника версий станций.')
    stations = data['stations']
    names = set()
    if not isinstance(stations, list) or not stations:
        raise ValueError('Справочник версий станций пуст.')
    for row in stations:
        package, name, version = row['package'], row['name'], row['version']
        optional = row.get('optional', False)
        if (not PACKAGE.fullmatch(package) or not name.strip() or not VERSION.fullmatch(version)
                or package in names or type(optional) is not bool):
            raise ValueError('Некорректная запись в справочнике версий станций.')
        names.add(package)
    return stations


def reference(online):
    path = ROOT / 'station-versions.json'
    if not path.is_file():
        path = ROOT.parent / 'data' / path.name
    if online:
        try:
            with release_updates.open_url(URL, 'application/json') as response:
                return parse_reference(response.read(LIMIT + 1))
        except (OSError, URLError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
            pass
    return parse_reference(path.read_bytes())


def installed_versions():
    installed = {}
    output = printers.checked('rpm', '-qa', '--qf', INSTALLED_QUERY, timeout=15)
    for line in output.splitlines():
        package, version = line.split('\t', 1)
        installed.setdefault(package, set()).add(version)
    return installed


def compare_versions(left, right):
    import rpm

    return rpm.labelCompare(('0', left, '0'), ('0', right, '0'))


def repository_versions(packages):
    import rpm

    compare_evr = cmp_to_key(rpm.labelCompare)
    arch = os.uname().machine
    result = printers.checked('/usr/bin/dnf', '-q', '--refresh', 'repoquery', '--available',
                              f'--arch={arch},noarch', '--qf', '%{name} %{epoch} %{version} %{release} %{arch}',
                              *packages, timeout=50)
    available = {}
    for line in result.splitlines():
        fields = line.split()
        if len(fields) != 5 or fields[0] not in packages:
            continue
        name, epoch, version, release, package_arch = fields
        if not (epoch.isdecimal() and PACKAGE.fullmatch(version) and PACKAGE.fullmatch(release)
                and package_arch in (arch, 'noarch')):
            continue
        available.setdefault(name, []).append((epoch, version, release, package_arch))
    by_version = cmp_to_key(compare_versions)
    return {name: max(versions, key=lambda item: (by_version(item[1]), compare_evr(item[:3]), item[3] == arch))
            for name, versions in available.items()}


def deviations(online):
    installed = installed_versions()
    pending = []
    for row in reference(online):
        actual = installed.get(row['package'], set())
        if actual != {row['version']} and (actual or not row.get('optional', False)):
            pending.append((row, tuple(sorted(actual))))
    if not pending:
        return []

    packages = [row['package'] for row, _ in pending if row['package'] in STATION_PACKAGES]
    available, failure = {}, ''
    if not online:
        failure = 'Для проверки версии в репозитории нужен интернет.'
    elif packages:
        try:
            available = repository_versions(packages)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            failure = 'Не удалось проверить репозиторий МОС. Проверьте его доступность.'

    differences = []
    for row, actual in pending:
        package, name, expected = row['package'], row['name'], row['version']
        candidate = available.get(package)
        can_install = False
        if failure:
            advice = failure
        elif not candidate:
            advice = 'Пакет не найден в подключённых репозиториях МОС.'
        else:
            current = candidate[1]
            relation = compare_versions(current, expected)
            if relation > 0:
                advice = (f'В репозитории МОС доступна более новая версия {current}. '
                          'Проверьте работоспособность репозитория или уточните в РИС ГИА, есть ли новая версия станции.')
            elif current != expected:
                advice = f'Версия в репозитории МОС: {current}. Требуемая версия недоступна.'
            elif any(compare_versions(version, expected) > 0 for version in actual):
                advice = f'Репозиторий МОС предлагает {current}. На ПК уже установлена более новая версия.'
            else:
                advice = f'Версия {current} доступна в репозитории МОС.'
                can_install = True
        differences.append(Difference(package, name, expected, actual, advice, can_install))
    return differences


def install_station(package, expected):
    if package not in STATION_PACKAGES or not VERSION.fullmatch(expected):
        raise ValueError('Недопустимый пакет станции или версия.')
    with printers.locked():
        candidate = repository_versions([package]).get(package)
        if not candidate or candidate[1] != expected:
            raise RuntimeError('Версия в репозитории изменилась. Запустите проверку заново.')
        actual = installed_versions().get(package, set())
        if any(compare_versions(version, expected) > 0 for version in actual):
            raise RuntimeError('На ПК уже установлена более новая версия станции.')
        if actual != {expected}:
            epoch, version, release, arch = candidate
            target = f'{package}-{epoch}:{version}-{release}.{arch}'
            subprocess.run(['/usr/bin/dnf', '-y', 'install', target], check=True, stdin=subprocess.DEVNULL)
            if installed_versions().get(package) != {expected}:
                raise RuntimeError(f'RPM не подтвердил установку {package} версии {expected}.')
    print(f'{package} {expected} установлен.', flush=True)
    return 0
