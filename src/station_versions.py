"""Compare installed RPM versions with the maintained station reference."""

from dataclasses import dataclass
from functools import cmp_to_key
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Optional
from urllib.error import URLError

import printers
import release_updates


URL = 'https://raw.githubusercontent.com/ToxaSM/dno_prepare_gia/main/data/station-versions.json'
ROOT = Path(__file__).resolve().parent
LIMIT = 32_768
PACKAGE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]*')
VERSION = re.compile(r'[0-9]+(?:\.[0-9]+)+')
INSTALLED_QUERY = '%{NAME}\t%{VERSION}\n'
STATION_PACKAGES = ('GIA09_PPE_MSK', 'GIA11_PPE', 'koge')


@dataclass(frozen=True)
class Difference:
    package: str
    name: str
    expected: str
    installed: tuple
    advice: str
    target_version: Optional[str]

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


def audit(online):
    installed = installed_versions()
    return [(row, tuple(sorted(installed.get(row['package'], ())))) for row in reference(online)]


def readiness(snapshot):
    results = {}
    for row, actual in snapshot:
        expected = row['version']
        version = ', '.join(actual) or 'станция не установлена'
        name = row['name']
        match = actual == (expected,)
        detail = (f'{name}: версия {expected} соответствует справочнику.' if match
                  else f'{name}: требуется версия {expected}, на ПК — {version}.')
        results[row['package']] = match, detail
    return results


def deviations(online, snapshot=None):
    if snapshot is None:
        snapshot = audit(online)
    stations = [(row, actual) for row, actual in snapshot
                if row['package'] in STATION_PACKAGES and (actual or not row.get('optional', False))]
    if not stations:
        return []

    packages = [row['package'] for row, _ in stations if row['package'] in STATION_PACKAGES]
    available, failure = {}, ''
    if not online:
        failure = 'Для проверки версии в репозитории нужен интернет.'
    elif packages:
        try:
            available = repository_versions(packages)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            failure = 'Не удалось проверить репозиторий МОС. Проверьте его доступность.'

    differences = []
    for row, actual in stations:
        package, name, expected = row['package'], row['name'], row['version']
        candidate = available.get(package)
        current = candidate[1] if candidate else None
        if actual == (expected,) and (current is None or current == expected):
            continue
        target_version = None
        if failure:
            advice = failure
        elif not candidate:
            advice = 'Пакет не найден в подключённых репозиториях МОС.'
        elif compare_versions(current, expected) < 0:
            advice = (f'Версия {current} в репозитории старее версии из справочника. '
                      'Проверьте подключённые репозитории МОС.')
        elif any(compare_versions(version, current) > 0 for version in actual):
            advice = f'Репозиторий МОС предлагает {current}. На ПК уже установлена более новая версия.'
        elif current in actual:
            advice = f'На ПК уже установлена версия {current} из репозитория МОС.'
        else:
            advice = f'Версия {current} доступна в репозитории МОС.'
            target_version = current
        differences.append(Difference(package, name, expected, actual, advice, target_version))
    return differences


def install_station(package, expected):
    if package not in STATION_PACKAGES or not PACKAGE.fullmatch(expected):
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
