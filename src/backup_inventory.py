"""Measure listed backups and limit bulk deletion to the list the user confirmed."""

import json
import os
from pathlib import Path
import subprocess


def sizes(paths, *, apparent=False):
    paths = list(dict.fromkeys(paths))
    if not paths:
        return {}
    args = ['/usr/bin/du', '--summarize', '--one-file-system', '--block-size=1', '--null']
    if apparent:
        args.append('--apparent-size')
    try:
        read = subprocess.run([*args, '--', *paths], capture_output=True, check=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return {}
    values = {}
    for row in read.stdout.split(b'\0'):
        count, _, path = row.partition(b'\t')
        if count.isdigit():
            values[os.fsdecode(path)] = int(count)
    return {path: values[str(path)] for path in paths if str(path) in values}


def total(values):
    values = tuple(values)
    return None if None in values else sum(values)


def format_size(value):
    if value is None:
        return 'Не определён'
    units = ('Б', 'КиБ', 'МиБ', 'ГиБ', 'ТиБ')
    index = min((max(1, value).bit_length() - 1) // 10, len(units) - 1)
    return f'{value / (1024 ** index):.1f} {units[index]}' if index else f'{value} Б'


def delete_confirmed(copies, expected, remove):
    if (not isinstance(expected, list) or not expected or any(not isinstance(key, str) for key in expected)
            or len(expected) != len(copies) or set(expected) != copies.keys()):
        raise ValueError('Список копий изменился. Обновите его и подтвердите удаление снова.')
    for deleted, copy in enumerate(copies.values()):
        try:
            remove(copy)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            raise RuntimeError(f'Удалено копий: {deleted} из {len(copies)}. {error}') from error
    return len(copies)


def reject_mounts(paths, message):
    roots = set(path.resolve() for path in paths)
    raw = subprocess.check_output(['findmnt', '--json', '--list', '--output', 'TARGET'], timeout=15)
    for row in json.loads(raw)['filesystems']:
        target = Path(row['target'])
        if target in roots or any(parent in roots for parent in target.parents):
            raise RuntimeError(message)
