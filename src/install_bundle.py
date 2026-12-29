"""Portable RPM packages for MOS Desktop 12 preparation."""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import io
from functools import cmp_to_key
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

import printers
import cryptopro_license

FILENAME = 'dno-gia-offline.tar.gz'
MANIFEST = 'dno-gia-offline.json'
CRYPTO_FILE = 'cryptopro-installer.tar.gz'
POLICIES = ('use_verified', 'require_repo', 'ask')
STATIONS = {'station-gia9': ('GIA09_PPE_MSK', 'koge'), 'station-gia11': ('GIA11_PPE',),
            'station-written-gia9': ('GIA09_PPE_MSK',), 'station-koge': ('koge',)}
FORMAT = 'DNO|%{name}|%{epoch}|%{version}|%{release}|%{arch}'
RPM_NAME = re.compile(r'[A-Za-z0-9._+~^-]+\.rpm')
LIMIT = 16 * 1024**3


def system():
    wanted = {'ID', 'VERSION', 'VERSION_ID'}
    fields = {}
    for line in Path('/etc/os-release').read_text(encoding='utf-8').splitlines():
        key, _, value = line.partition('=')
        if key in wanted:
            fields[key] = value.strip('"\'')
    fields['arch'] = platform.machine()
    if fields.get('ID') != 'mos' or fields.get('VERSION', '').split('.')[0] != '12':
        raise ValueError('Комплект предназначен для МОС Desktop 12.')
    return fields


def profile_options(value):
    if not isinstance(value, dict) or set(value) - {'archive', 'offline_policy'}:
        raise ValueError('Некорректные параметры packages в JSON.')
    policy = value.get('offline_policy', 'use_verified')
    if policy not in POLICIES:
        raise ValueError('Неизвестная политика локальных пакетов.')
    archive = value.get('archive')
    if archive is not None:
        if not isinstance(archive, str) or not archive.strip() or '\0' in archive:
            raise ValueError('Укажите относительный путь к комплекту.')
        path = PurePosixPath(archive)
        if path.is_absolute() or '..' in path.parts or '\\' in archive or ':' in archive:
            raise ValueError('Путь packages.archive должен быть относительным и оставаться в папке профиля.')
    return value


def discover(source, options):
    if not source or '://' in str(source):
        return None
    home = Path(source).absolute().parent.resolve()
    relative = options.get('archive')
    anchor = home
    paths = [home / relative] if relative else [home / FILENAME, home / 'DNO-GIA' / FILENAME]
    if relative is None:
        for directory in (home, *home.parents):
            if directory == Path(directory.anchor):
                break
            if directory.is_mount():
                anchor = directory
                paths.extend((directory / FILENAME, directory / 'DNO-GIA' / FILENAME))
                break
    for path in paths:
        resolved = path.resolve()
        if anchor not in resolved.parents:
            raise ValueError('Путь к комплекту выходит за пределы папки профиля.')
        if resolved.is_file():
            return resolved
    return None


def digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(chunk)
    return checksum.hexdigest()


def archive_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    stream = os.fdopen(fd, 'rb')
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError('Выберите обычный файл архива RPM.')
    return stream


def members(archive):
    seen = set()
    total = 0
    for member in archive:
        name = member.name
        if member.isdir() and name == 'rpm':
            continue
        if (not member.isfile() or name in seen or
                (name not in (MANIFEST, CRYPTO_FILE) and not (name.startswith('rpm/') and RPM_NAME.fullmatch(name[4:])))):
            raise ValueError('Комплект содержит неподдерживаемый путь или тип файла.')
        seen.add(name)
        total += member.size
        if len(seen) > 4000 or total > LIMIT or (name == MANIFEST and member.size > 2 * 1024**2):
            raise ValueError('Комплект превышает допустимый размер.')
        if name == CRYPTO_FILE and member.size > cryptopro_license.ARCHIVE_LIMIT:
            raise ValueError('Архив КриптоПро превышает допустимый размер.')
        yield member


def read_manifest(raw):
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get('version') != 1
            or not isinstance(data.get('packages'), dict) or not data['packages']):
        raise ValueError('В архиве отсутствует корректный список пакетов.')
    for name, checksum in data['packages'].items():
        if not RPM_NAME.fullmatch(name) or not isinstance(checksum, str) or not re.fullmatch('[a-f0-9]{64}', checksum):
            raise ValueError('Некорректный список контрольных сумм пакетов.')
    crypto = data.get('cryptopro_sha256')
    if crypto is not None and (not isinstance(crypto, str) or not re.fullmatch('[a-f0-9]{64}', crypto)):
        raise ValueError('Некорректная контрольная сумма архива КриптоПро.')
    if data.get('system') != system():
        raise ValueError('Версия МОС или архитектура комплекта не совпадает с текущей системой.')
    return data


def inspect(path):
    try:
        with archive_file(path) as stream, tarfile.open(fileobj=stream, mode='r|gz') as archive:
            for member in members(archive):
                if member.name == MANIFEST:
                    return read_manifest(archive.extractfile(member).read())
    except tarfile.TarError as error:
        raise ValueError(f'Не удалось открыть комплект RPM: {error}') from error
    raise ValueError('В архиве отсутствует список пакетов.')


def add_cryptopro(bundle_path, installer_path):
    target = Path(bundle_path)
    if target.resolve() == Path(installer_path).resolve():
        raise ValueError('Выберите отдельный экзаменационный архив КриптоПро.')
    with archive_file(installer_path) as source:
        payload = source.read(cryptopro_license.ARCHIVE_LIMIT + 1)
    if len(payload) > cryptopro_license.ARCHIVE_LIMIT:
        raise ValueError('Архив КриптоПро превышает допустимый размер.')
    cryptopro_license.from_install_archive(io.BytesIO(payload), verify_packages=True)
    metadata = inspect(target)
    metadata['cryptopro_sha256'] = hashlib.sha256(payload).hexdigest()
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.dno-crypto-', delete=False) as output:
        temporary = Path(output.name)
    try:
        try:
            with archive_file(target) as source, tarfile.open(fileobj=source, mode='r|gz') as old, \
                    tarfile.open(temporary, 'w:gz', compresslevel=1) as new:
                for name, content in ((MANIFEST, json.dumps(metadata, ensure_ascii=False).encode()), (CRYPTO_FILE, payload)):
                    entry = tarfile.TarInfo(name)
                    entry.mode = 0o600
                    entry.size = len(content)
                    new.addfile(entry, io.BytesIO(content))
                files = set()
                for member in members(old):
                    if member.name in (MANIFEST, CRYPTO_FILE):
                        continue
                    files.add(member.name[4:])
                    new.addfile(member, old.extractfile(member))
                if files != metadata['packages'].keys():
                    raise ValueError('Комплект повреждён. Список RPM не совпадает с манифестом.')
        except tarfile.TarError as error:
            raise ValueError('Не удалось прочитать комплект RPM.') from error
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def require_tool(name):
    command = shutil.which(name, path=printers.PATH)
    if not command:
        raise RuntimeError(f'На этом ПК требуется пакет с командой {name}.')
    return command


def create(path, profile, stations=False):
    from exam_software import PROFILES, requirements, package_rows, compatible
    import rpm

    host = system()
    if profile not in PROFILES:
        raise ValueError('Выберите КОГЭ, КЕГЭ или оба комплекта.')
    needs = requirements(profile)
    arch = host['arch']
    with tempfile.TemporaryDirectory(prefix='dno-build-', dir='/var/tmp') as temp:
        stage = Path(temp)
        print('Сверка доступных версий RPM…', flush=True)
        listing = printers.checked('dnf', '-q', '--refresh', 'repoquery', f'--archlist={arch},noarch',
                                   '--qf', FORMAT, *(r.name for r in needs), timeout=180)
        rows = package_rows(listing, arch)
        requested = []
        for req in needs:
            options = [p for p in rows.get(req.name, []) if compatible(p, req, rpm.labelCompare)]
            if not options:
                raise RuntimeError(f'В репозитории нет {req.title_with_version()}. Комплект не создан.')
            requested.append(max(options, key=cmp_to_key(lambda a, b: rpm.labelCompare(a.label(), b.label()))).spec())
        if stations:
            from station_versions import reference
            versions = {row['package']: row['version'] for row in reference(True)}
            names = {'koge': ['GIA09_PPE_MSK', 'koge'], 'kege': ['GIA11_PPE'],
                              'all': ['GIA09_PPE_MSK', 'koge', 'GIA11_PPE']}[profile]
            requested.extend(f'{name}-{versions[name]}' for name in names)
        print('Запрошенные пакеты: ' + ', '.join(requested), flush=True)
        print('Загрузка пакетов и зависимостей…', flush=True)
        subprocess.run(['/usr/bin/dnf', 'download', '--resolve', '--alldeps', '--arch', arch + ',noarch',
                        '--downloaddir', str(stage), *requested], check=True, stdin=subprocess.DEVNULL)
        files = sorted(stage.glob('*.rpm'))
        if not files:
            raise RuntimeError('DNF не скачал ни одного RPM.')
        print('Проверка подписей и контрольных сумм…', flush=True)
        for file in files:
            verify_signature(file)
        data = {'version': 1, 'system': host, 'profile': profile, 'stations': stations,
                'created': datetime.now().astimezone().isoformat(),
                'packages': {p.name: digest(p) for p in files}}
        manifest = stage / MANIFEST
        manifest.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        output = Path(path)
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as file:
            temporary = Path(file.name)
        try:
            with tarfile.open(temporary, 'w:gz', compresslevel=1) as archive:
                archive.add(manifest, MANIFEST)
                for file in files:
                    archive.add(file, 'rpm/' + file.name)
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
        print(f'Сохранено RPM: {len(files)}. {output}', flush=True)
        return len(files)


def verify_signature(path):
    result = printers.command('rpm', '-Kv', str(path), timeout=120)
    if result.returncode or not re.search(r'Signature.*:\s+OK\b', result.stdout, re.I):
        raise ValueError(f'Не подтверждена подпись RPM {path.name}.')


@contextmanager
def stage_bundle(path, *, crypto_fallback=False):
    from exam_software import package_rows
    createrepo = require_tool('createrepo_c')
    with tempfile.TemporaryDirectory(prefix='dno-bundle-', dir='/var/tmp') as temp:
        root = Path(temp)
        data = None
        files = {}
        crypto_path = None
        crypto_seen = False
        try:
            with archive_file(path) as stream, tarfile.open(fileobj=stream, mode='r|gz') as archive:
                for member in members(archive):
                    source = archive.extractfile(member)
                    if member.name == MANIFEST:
                        data = read_manifest(source.read())
                        continue
                    if member.name == CRYPTO_FILE:
                        if data is None or not data.get('cryptopro_sha256'):
                            raise ValueError('Архив КриптоПро отсутствует в манифесте.')
                        crypto_seen = True
                        candidate = root / CRYPTO_FILE
                        payload = source.read()
                        try:
                            if hashlib.sha256(payload).hexdigest() != data['cryptopro_sha256']:
                                raise ValueError('Не совпала контрольная сумма архива КриптоПро.')
                            with candidate.open('xb') as output:
                                output.write(payload)
                            candidate.chmod(0o600)
                            cryptopro_license.validate_local_archive(candidate)
                        except (OSError, ValueError) as error:
                            candidate.unlink(missing_ok=True)
                            if not crypto_fallback:
                                raise
                            print(f'КриптоПро из комплекта недоступен. {error} Используется ссылка из профиля.', flush=True)
                        else:
                            crypto_path = candidate
                        continue
                    if data is None or member.name[4:] not in data['packages']:
                        raise ValueError('Манифест должен предшествовать перечисленным в нём RPM.')
                    target = root / member.name[4:]
                    if member.size > shutil.disk_usage(root).free:
                        raise ValueError('Недостаточно места для распаковки комплекта.')
                    with target.open('xb') as output:
                        shutil.copyfileobj(source, output, 1024 * 1024)
                    files[target.name] = target
        except tarfile.TarError as error:
            raise ValueError(f'Архив RPM повреждён: {error}') from error
        if data is None or files.keys() != data['packages'].keys():
            raise ValueError('Список RPM в архиве не совпадает с манифестом.')
        if data.get('cryptopro_sha256') and not crypto_seen:
            if not crypto_fallback:
                raise ValueError('Комплект не содержит заявленный архив КриптоПро.')
            print('Архив КриптоПро отсутствует в комплекте. Используется ссылка из профиля.', flush=True)
        index = {}
        for name, file in files.items():
            checksum = data['packages'][name]
            if digest(file) != checksum:
                raise ValueError(f'Не совпала контрольная сумма {name}.')
            verify_signature(file)
            row = printers.checked('rpm', '-qp', '--qf', FORMAT + '\n', str(file))
            packages = package_rows(row, data['system']['arch'])
            if len(packages) != 1:
                raise ValueError(f'Не удалось прочитать пакет или архитектуру {name}.')
            package = next(iter(packages.values()))[0]
            if package in index:
                raise ValueError(f'В комплекте повторяется пакет {package.spec()}.')
            index[package] = (file, checksum)
        print(f'Проверен локальный комплект {Path(path).name}. RPM: {len(index)}.', flush=True)
        yield Bundle(root, index, createrepo, crypto_path)


class Bundle:
    def __init__(self, path, index, createrepo, crypto_path=None):
        self.path = path
        self.index = index
        self.createrepo = createrepo
        self.crypto_path = crypto_path
        self.offline = {}

    @staticmethod
    def identity(package):
        return package.name, *package.label(), package.arch

    def matching(self, package, hashes):
        key = self.identity(package)
        return any(self.identity(p) == key and hashes.get(key) == {checksum}
                   for p, (_, checksum) in self.index.items())

    def allow_fallback(self, policy):
        if policy not in self.offline:
            self.offline[policy] = permit_offline(policy)
        return self.offline[policy]

    def install(self, packages, hashes=None):
        with tempfile.TemporaryDirectory(dir=self.path) as temp:
            repo = Path(temp)
            remote_names = {key[0] for key in hashes} if hashes is not None else set()
            for package, (source, _) in self.index.items():
                if package.name not in remote_names or self.matching(package, hashes):
                    os.link(source, repo / source.name)
            subprocess.run([self.createrepo, '--checksum', 'sha256', str(repo)], check=True)
            args = ['/usr/bin/dnf', '--noplugins', f'--repofrompath=dno-local,{repo.as_uri()}',
                    '--setopt=dno-local.gpgcheck=1', '--setopt=localpkg_gpgcheck=1', '--setopt=obsoletes=0']
            if hashes is None:
                args.extend(['--disablerepo=*', '--enablerepo=dno-local'])
            paths_by_id = {self.identity(p): repo / file.name for p, (file, _) in self.index.items()}
            paths = [str(paths_by_id[self.identity(p)]) for p in packages]
            subprocess.run([*args, '--setopt=tsflags=test', '-y', 'install', *paths], check=True,
                           stdin=subprocess.DEVNULL)
            subprocess.run([*args, '-y', 'install', *paths], check=True, stdin=subprocess.DEVNULL)


def permit_offline(policy):
    if policy == 'use_verified':
        return True
    if policy == 'ask' and sys.stdin.isatty():
        try:
            return input('Сверка недоступна для части пакетов. Использовать проверенные RPM из комплекта? [д/Н]: ').lower().strip() in ('д', 'да', 'y', 'yes')
        except EOFError:
            pass
    return False


def remote_hashes(names):
    """Use cached metadata from the successful DNF query."""
    import dnf
    result = {}
    with dnf.Base() as base:
        base.conf.read()
        base.conf.cacheonly = True
        base.read_all_repos()
        base.fill_sack(load_system_repo=False)
        for package in base.sack.query().available().filter(name=list(names)):
            checksum = package.chksum
            if checksum and len(checksum[1]) == 32:
                identity = (package.name, str(package.epoch or 0), package.version, package.release, package.arch)
                result.setdefault(identity, set()).add(checksum[1].hex())
    return result
