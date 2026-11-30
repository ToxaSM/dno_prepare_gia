"""Local handling of CryptoPro CSP serial numbers."""

import gzip
import io
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zlib


TOOL = Path('/opt/cprocsp/sbin/amd64/cpconfig')
PENDING = Path('/var/lib/dno-gia/cryptopro-license')
SERIAL = re.compile(r'(?<![A-Za-z0-9])(?:[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}|[A-Z0-9]{25})(?![A-Za-z0-9])')
LIMIT = 64 * 1024
ARCHIVE_LIMIT = 32 * 1024 * 1024
ARCHIVE_MARKER = re.compile(rb'^end_of_script\r?\n', re.M)
KEY_ASSIGNMENT = re.compile(rb'^[ \t]*KPLIC[ \t]*=[ \t]*([^\r\n]*)', re.M)


def canonical(serial):
    return serial.replace('-', '')


def parse_serial(text):
    match = SERIAL.fullmatch(text.strip())
    if not match or not re.search(r'[0-9]', match[0]) or not re.search(r'[A-Z]', match[0]):
        raise ValueError('Укажите серийный номер КриптоПро CSP из 25 букв и цифр.')
    return match[0]


def from_file(path):
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags), 'rb') as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError('Выберите обычный файл с ключом или архив установки.')
        archive = source.read(2) == b'\x1f\x8b' or str(path).lower().endswith(('.tar.gz', '.tgz'))
        source.seek(0)
        if archive:
            if metadata.st_size > ARCHIVE_LIMIT:
                raise ValueError('Архив установки должен быть размером до 32 МиБ.')
            return from_install_archive(source)
        content = source.read(LIMIT + 1)
    if len(content) > LIMIT:
        raise ValueError('Файл с ключом должен быть размером до 64 КиБ.')
    for encoding in ('utf-8-sig', 'cp1251'):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError('Не удалось прочитать текстовый файл с ключом.')
    if '\0' in text:
        raise ValueError('Выберите текстовый файл с серийным номером КриптоПро.')
    serials = {canonical(match[0]): match[0] for match in SERIAL.finditer(text)
               if re.search('[0-9]', match[0]) and re.search('[A-Z]', match[0])}
    if len(serials) != 1:
        raise ValueError('В файле должен быть ровно один серийный номер КриптоПро CSP.')
    return next(iter(serials.values()))


def unpack_tar(source):
    with gzip.GzipFile(fileobj=source) as zipped:
        data = zipped.read(ARCHIVE_LIMIT + 1)
    if len(data) > ARCHIVE_LIMIT:
        raise ValueError('Содержимое архива установки превышает 32 МиБ.')
    return tarfile.open(fileobj=io.BytesIO(data), mode='r:')


def from_install_archive(source):
    try:
        with unpack_tar(source) as outer:
            wrappers = [member for member in outer if member.isfile()
                        and member.name.endswith('.sh') and member.size <= ARCHIVE_LIMIT]
            if len(wrappers) != 1:
                raise ValueError('Архив должен содержать один установщик КриптоПро.')
            with outer.extractfile(wrappers[0]) as script:
                content = script.read()
        marker = ARCHIVE_MARKER.search(content, 0, LIMIT)
        if marker is None:
            raise ValueError('В установщике не найден встроенный архив КриптоПро.')
        with unpack_tar(io.BytesIO(content[marker.end():])) as inner:
            entries = [member for member in inner
                       if member.name in ('rpm/i.sh', './rpm/i.sh')]
            if len(entries) != 1 or not entries[0].isfile() or entries[0].size > LIMIT:
                raise ValueError('Во встроенном архиве не найден файл rpm/i.sh с ключом.')
            with inner.extractfile(entries[0]) as script:
                assignments = KEY_ASSIGNMENT.findall(script.read())
    except (OSError, EOFError, tarfile.TarError, zlib.error):
        raise ValueError('Не удалось прочитать архив установки КриптоПро.') from None
    if len(assignments) == 1:
        value = assignments[0].strip()
        if value[:1] in (b"'", b'"') and value[:1] == value[-1:]:
            value = value[1:-1]
        try:
            return parse_serial(value.decode('ascii'))
        except (UnicodeDecodeError, ValueError):
            pass
    raise ValueError('В установщике должна быть одна строка KPLIC с серийным номером КриптоПро CSP.')


def installed():
    return TOOL.is_file() and os.access(TOOL, os.X_OK)


def query():
    if not installed():
        return set()
    try:
        result = subprocess.run([str(TOOL), '-license', '-view'], capture_output=True,
                                text=True, errors='replace', timeout=12, check=False)
    except (OSError, subprocess.SubprocessError):
        return set()
    output = result.stdout + result.stderr
    if result.returncode or re.search(r'expired|trial|evaluation|ист[её]к|пробн|демонстрац', output, re.I):
        return set()
    return {canonical(match[0]) for match in SERIAL.finditer(output)}


def status(*, include_serial=False):
    serials = query()
    state = {'installed': installed(), 'active': bool(serials), 'pending': PENDING.is_file()}
    if include_serial:
        serial = next(iter(serials)) if len(serials) == 1 else None
        if not serials and state['pending']:
            try:
                with PENDING.open(encoding='ascii') as stream:
                    serial = parse_serial(stream.read(128))
            except (OSError, UnicodeError, ValueError):
                pass
        state['serial'] = serial
    return state


def save(serial):
    serial = parse_serial(serial)
    PENDING.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = PENDING.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        raise RuntimeError('Каталог лицензии должен принадлежать root и быть закрыт для записи другими пользователями.')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', dir=PENDING.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(serial + '\n')
        os.replace(temporary, PENDING)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def activate(serial):
    serial = parse_serial(serial)
    if not installed():
        raise RuntimeError('Сначала установите КриптоПро CSP.')
    try:
        result = subprocess.run([str(TOOL), '-license', '-set', serial], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('Не удалось запустить проверку лицензии КриптоПро CSP.') from None
    if result.returncode or canonical(serial) not in query():
        raise RuntimeError('КриптоПро CSP не подтвердил лицензию. Проверьте серийный номер и версию продукта.')
    PENDING.unlink(missing_ok=True)


def apply_pending():
    if not PENDING.is_file():
        return 'Действующая лицензия КриптоПро уже установлена.' if query() else 'Лицензионный ключ КриптоПро не указан.'
    activate(PENDING.read_text(encoding='ascii').strip())
    return 'Лицензия КриптоПро CSP проверена и активирована.'


if __name__ == '__main__':
    if os.geteuid() != 0 or sys.argv[1:] != ['--apply-pending']:
        sys.exit(64)
    try:
        print(apply_pending(), flush=True)
    except (OSError, ValueError, RuntimeError) as error:
        print(f'Лицензия КриптоПро: {error}', file=sys.stderr, flush=True)
        sys.exit(2)
