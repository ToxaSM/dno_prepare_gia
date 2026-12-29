"""Local handling of CryptoPro CSP serial numbers."""

import gzip
import hashlib
from http.client import HTTPException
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
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


TOOL = Path('/opt/cprocsp/sbin/amd64/cpconfig')
CSPTEST = Path('/opt/cprocsp/bin/amd64/csptest')
PENDING = Path('/var/lib/dno-gia/cryptopro-license')
SERIAL = re.compile(r'(?<![A-Za-z0-9])(?:[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}|[A-Z0-9]{25})(?![A-Za-z0-9])')
LIMIT = 64 * 1024
ARCHIVE_LIMIT = 32 * 1024 * 1024
ARCHIVE_MARKER = re.compile(rb'^end_of_script\r?\n', re.M)

RPM_PACKAGES = (
    ('cprocsp-cptools-gtk-64', '5.0.13003-7.x86_64', '9cd91e465dd050221468fd9127cc2ed42c5687e9b9c5728ac98a793b47648408'),
    ('cprocsp-curl-64', '5.0.13003-7.x86_64', '21aa2bc9c1b060d52f16ac7f4ea758624f8c723cab70610c736e1195e5750d7c'),
    ('cprocsp-rdr-cryptoki-64', '5.0.13003-7.x86_64', '07c865c2d46a6cc43e5804b4d8da12f5ebdde61340576ebea78d5da954e42ab6'),
    ('cprocsp-rdr-gui-gtk-64', '5.0.13003-7.x86_64', '8883c03c70a739e3328a579eaf4ca385a439bff3a49a0f8f3783b533c80ff97f'),
    ('cprocsp-rdr-jacarta-64', '5.0.13003-7.x86_64', '092d075ef04ef8fa6ba065e6dfe6190308c0f8cb2c19b33553e818dba262a8bc'),
    ('cprocsp-rdr-pcsc-64', '5.0.13003-7.x86_64', 'edaa42e1085e7bfcad1650cb278e99842d8c86db357e30263474abdba3f4fb1c'),
    ('cprocsp-rdr-rutoken-64', '5.0.13003-7.x86_64', '9828961717403b2b7ecf8ce8bbac2927be086d216c6d3073a11e4231c12715c7'),
    ('librtpkcs11ecp', '2.18.1.0-1.x86_64', '1eb81021ba45f981dcbf4b1918e61c59dc0269ccc4b77ce1dc9d0faa798fc526'),
    ('lsb-cprocsp-base', '5.0.13003-7.noarch', 'b54212230aa8419a16c6209628a509b813166a2145bc19e5e9ce2583d9d5c8d1'),
    ('lsb-cprocsp-ca-certs', '5.0.13003-7.noarch', '2e1ae21bc3b96b12fd4bf1d90aefe131dad1e0e90ca94e73280a9724cbca5d4c'),
    ('lsb-cprocsp-capilite-64', '5.0.13003-7.x86_64', '4665e8021abee4b8d36f3977df060cd36f66f9b78152cfc3d5b2aea5691ac868'),
    ('lsb-cprocsp-kc1-64', '5.0.13003-7.x86_64', 'd12700028d71505ae17bea67648fce531b8bf9520f39c6d0c6a7f774bdd995b4'),
    ('lsb-cprocsp-pkcs11-64', '5.0.13003-7.x86_64', '77db62761193baf52e3c596878903f335bcb7c383aa5b4133e4b9f1aac93440e'),
    ('lsb-cprocsp-rdr-64', '5.0.13003-7.x86_64', 'b45bbca728d7ef3269f2cd18ad8af1e85ed55f2b2ca8a6ebc7d3eb1b797e8339'),
    ('lsb-cprocsp-rdr-accord-64', '5.0.13003-7.x86_64', '0ba77dc702183f94c89742134eadd03788a7b91ec3f31ea2afcdfa0fda29a1f6'),
    ('lsb-cprocsp-rdr-accord-ccid-64', '5.0.13003-7.x86_64', '1a404b614f817df9a61701ff1f22fd085f8cb1fee07b03d0bc4eb12ab80a5ea5'),
    ('lsb-cprocsp-rdr-ancud-64', '5.0.13003-7.x86_64', '49d0bbfb15acead5c9b3614772ed7bceee1a1c5ecf6ae6fc4130b3f47c9acd72'),
    ('lsb-cprocsp-rdr-crypton-64', '5.0.13003-7.x86_64', '3106bcbbc9e31437393b328453c74eb680daa7809909af99108b3bcda00d4ce0'),
    ('lsb-cprocsp-rdr-maxim-64', '5.0.13003-7.x86_64', '4a530e3b29bb6e45b03121c87353f1b6258f0d2e9b7f3976d07ae201b7632937'),
    ('lsb-cprocsp-rdr-sobol-64', '5.0.13003-7.x86_64', 'c69013f9fdae72eea296f81b2a401339fb6ebce76d044c5312bd1ef947987581'),
    ('lsb-cprocsp-rdr-vityaz-64', '5.0.13003-7.x86_64', 'f8a9656524d7d5c2efc2cf8d31ff6f35e311d7ed1f186dd96ff1f49b9de17353'),
)

KEY_ASSIGNMENT = re.compile(rb'^[ \t]*KPLIC[ \t]*=[ \t]*([^\r\n]*)', re.M)


def canonical(serial):
    return serial.replace('-', '')


def parse_serial(text):
    match = SERIAL.fullmatch(text.strip())
    if not match or not re.search(r'[0-9]', match[0]) or not re.search(r'[A-Z]', match[0]):
        raise ValueError('Укажите серийный номер КриптоПро CSP из 25 букв и цифр.')
    return match[0]


def unpack_tar(source):
    with gzip.GzipFile(fileobj=source) as zipped:
        data = zipped.read(ARCHIVE_LIMIT + 1)
    if len(data) > ARCHIVE_LIMIT:
        raise ValueError('Содержимое архива установки превышает 32 МиБ.')
    return tarfile.open(fileobj=io.BytesIO(data), mode='r:')


def from_install_archive(source, destination=None, *, verify_packages=False):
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
            if destination is not None or verify_packages:
                extract_packages(inner, destination)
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


def extract_packages(inner, destination):
    members = {}
    for member in inner.getmembers():
        if not member.name.endswith('.rpm'):
            continue
        name = member.name[2:] if member.name.startswith('./') else member.name
        if name in members or not member.isfile():
            raise ValueError('В архиве найден повторяющийся или недопустимый RPM.')
        members[name] = member
    names = {f'rpm/{name}-{version}.rpm': digest for name, version, digest in RPM_PACKAGES}
    if members.keys() != names.keys():
        raise ValueError('Архив не содержит утверждённый комплект RPM КриптоПро для экзаменов.')
    for path, digest in names.items():
        with inner.extractfile(members[path]) as package:
            data = package.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'Контрольная сумма RPM {Path(path).name} не совпадает.')
        if destination is not None:
            (destination / Path(path).name).write_bytes(data)


def validate_local_archive(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > ARCHIVE_LIMIT:
            raise ValueError('Выберите обычный архив КриптоПро размером до 32 МиБ.')
        from_install_archive(source, verify_packages=True)


def installer_url(value):
    try:
        url = urlsplit(value)
        if (not isinstance(value, str) or not value or len(value) > 4096 or url.scheme != 'https'
                or not url.hostname or url.username is not None or url.password is not None or url.fragment
                or any(char.isspace() or ord(char) < 32 for char in value)):
            raise ValueError
        _ = url.port
    except (AttributeError, TypeError, ValueError):
        raise ValueError('Укажите HTTPS-ссылку на архив КриптоПро без учётных данных.') from None
    return value


class InstallerRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return super().redirect_request(request, fp, code, message, headers, installer_url(newurl))


class ArchiveSourceError(RuntimeError):
    """The selected source did not provide a usable installer archive."""


def download_installer(url):
    url = installer_url(url)
    try:
        request = Request(url, headers={'User-Agent': 'DNO-GIA-MOS12'})
        with build_opener(InstallerRedirect()).open(request, timeout=20) as response:
            data = response.read(ARCHIVE_LIMIT + 1)
    except HTTPError as error:
        raise ArchiveSourceError(f'Сервер не предоставил архив КриптоПро. HTTP {error.code}.') from None
    except (URLError, OSError, ValueError, HTTPException):
        raise ArchiveSourceError('Не удалось скачать архив КриптоПро по HTTPS.') from None
    if len(data) > ARCHIVE_LIMIT:
        raise ArchiveSourceError('Архив установки должен быть размером до 32 МиБ.')
    if not data.startswith(b'\x1f\x8b'):
        raise ArchiveSourceError('По ссылке получен файл другого формата. Нужна прямая ссылка на архив TAR.GZ.')
    return io.BytesIO(data)


def installed_packages():
    import printers

    output = printers.checked('/usr/bin/rpm', '-qa', '--qf', '%{NAME}\t%{VERSION}-%{RELEASE}.%{ARCH}\n')
    system = {tuple(line.split('\t', 1)) for line in output.splitlines()}
    return [name for name, version, _ in RPM_PACKAGES if (name, version) in system]


def missing_package_files(packages):
    import printers

    if not packages:
        return []
    specs = [f'{name}-{version}' for name, version, _ in RPM_PACKAGES if name in packages]
    query = '[%{=NAME}\t%{FILENAMES}\t%{FILEFLAGS:fflags}\t%{FILESTATES}\n]'
    rows = printers.checked('/usr/bin/rpm', '-q', '--qf', query, *specs).splitlines()
    executables = {str(TOOL), str(CSPTEST)}
    damaged = set()
    for row in rows:
        name, path, flags, state = row.split('\t', 3)
        if state == '0' and 'g' not in flags and 'm' not in flags and (
                not os.path.lexists(path) or (path in executables and not os.access(path, os.X_OK))):
            damaged.add(name)
    return sorted(damaged)


def bundle_health():
    packages = installed_packages()
    return {'packages': packages, 'damaged': missing_package_files(packages)}


def installer_source(value):
    value = value.strip()
    if '://' in value:
        return {'cryptopro_installer_url': installer_url(value)}
    if value:
        try:
            path = Path(value).expanduser().resolve()
            if path.is_file():
                return {'cryptopro_installer_path': str(path)}
        except (OSError, RuntimeError, ValueError):
            pass
    raise ValueError('Укажите путь к архиву установки или HTTPS-ссылку.')


def install_bundle(report, *, path=None, url=None):
    import printers

    if (path is None) == (url is None):
        raise ValueError('Укажите один источник архива КриптоПро.')
    report(0, 'Загрузка архива КриптоПро' if url else 'Чтение архива КриптоПро')
    try:
        source = download_installer(url) if url else os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb')
    except OSError:
        raise ArchiveSourceError('Не удалось открыть архив КриптоПро.') from None
    with source, tempfile.TemporaryDirectory(prefix='dno-cryptopro-') as folder:
        if path is not None:
            metadata = os.fstat(source.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > ARCHIVE_LIMIT:
                raise ArchiveSourceError('Выберите обычный архив КриптоПро размером до 32 МиБ.')
        report(1, 'Проверка комплекта RPM КриптоПро')
        destination = Path(folder)
        try:
            key = from_install_archive(source, destination)
        except ValueError as error:
            raise ArchiveSourceError(str(error)) from None
        packages = {name: str(destination / f'{name}-{version}.rpm') for name, version, _ in RPM_PACKAGES}
        with printers.locked():
            report(2, 'Установка пакетов КриптоПро')
            installed = installed_packages()
            if len(installed) != len(packages):
                subprocess.run(['/usr/bin/dnf', '-y', 'install', *packages.values()], check=True, stdin=subprocess.DEVNULL)
                installed = installed_packages()
                if len(installed) != len(packages):
                    raise RuntimeError('После установки найдены не все требуемые версии пакетов КриптоПро.')
            damaged = missing_package_files(installed)
            if damaged:
                report(2, 'Восстановление файлов КриптоПро')
                subprocess.run(['/usr/bin/rpm', '-U', '--replacepkgs', *(packages[name] for name in damaged)],
                               check=True, stdin=subprocess.DEVNULL)
                if missing_package_files(installed):
                    raise RuntimeError('После восстановления по-прежнему отсутствуют файлы КриптоПро.')
            report(3, 'Активация и проверка лицензии КриптоПро')
            if canonical(key) not in query():
                activate(key)
        report(4, '')
    print('Комплект КриптоПро установлен, лицензия подтверждена.', flush=True)
    return 0


def install_preferred(report, path, url, install_remote):
    try:
        status = install_bundle(report, path=path)
        if status == 0:
            return status
        detail = f'код {status}'
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        detail = str(error)
    print(f'Установка КриптоПро из комплекта не завершена. {detail} Используется ссылка из профиля.', flush=True)
    return install_remote(report, path=None, url=url)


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
