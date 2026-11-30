"""Compare installed RPM versions with the maintained station reference."""

from datetime import date
import json
from pathlib import Path
import re
from urllib.error import URLError

import printers
import release_updates


URL = 'https://raw.githubusercontent.com/ToxaSM/dno_prepare_gia/main/data/station-versions.json'
ROOT = Path(__file__).resolve().parent
LIMIT = 32_768
PACKAGE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]*')
EVR = re.compile(r'(?:[1-9][0-9]*:)?[0-9A-Za-z][0-9A-Za-z._+~^]*-[0-9A-Za-z][0-9A-Za-z._+~^]*')
INSTALLED_QUERY = '%{NAME}\t%{EPOCH}\t%{VERSION}-%{RELEASE}\n'


def parse_reference(raw):
    if len(raw) > LIMIT:
        raise ValueError('Справочник версий станций слишком большой.')
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get('schema') != 1:
        raise ValueError('Неизвестный формат справочника версий станций.')
    day = date.fromisoformat(data['as_of'])
    stations = data['stations']
    names = set()
    if not isinstance(stations, list) or not stations:
        raise ValueError('Справочник версий станций пуст.')
    for row in stations:
        package, name, version = row['package'], row['name'], row['version']
        optional = row.get('optional', False)
        if (not PACKAGE.fullmatch(package) or not name.strip() or not EVR.fullmatch(version)
                or package in names or type(optional) is not bool):
            raise ValueError('Некорректная запись в справочнике версий станций.')
        names.add(package)
    return day, stations


def reference(online):
    path = ROOT / 'station-versions.json'
    if not path.is_file():
        path = ROOT.parent / 'data' / path.name
    local = parse_reference(path.read_bytes())
    if online:
        try:
            with release_updates.open_url(URL, 'application/json') as response:
                remote = parse_reference(response.read(LIMIT + 1))
        except (OSError, URLError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
            pass
        else:
            if remote[0] >= local[0]:
                return remote, 'GitHub'
    return local, 'справочник в установленной программе'


def deviations(online):
    (day, stations), source = reference(online)
    installed = {}
    output = printers.checked('rpm', '-qa', '--qf', INSTALLED_QUERY, timeout=15)
    for line in output.splitlines():
        package, epoch, version = line.split('\t', 2)
        if epoch not in ('0', '(none)'):
            version = f'{epoch}:{version}'
        installed.setdefault(package, set()).add(version)
    differences = []
    for row in stations:
        actual = installed.get(row['package'], set())
        if actual == {row['version']} or (not actual and row.get('optional', False)):
            continue
        versions = ', '.join(sorted(actual)) if actual else 'станция не установлена'
        differences.append(f'Версия станции {row["name"]} должна быть {row["version"]}. Ваша версия: {versions}.')
    return f'Данные актуальны на {day:%d.%m.%Y} ({source}).', differences
