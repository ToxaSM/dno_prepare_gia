"""Install the MOS12 workstation applications listed by Moscow RCOI for 2027."""

from configparser import ConfigParser, Error as ConfigError
from dataclasses import dataclass
from functools import cmp_to_key
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

import printers
import install_bundle


RCOI = 'https://rcoi.mcko.ru/resources/upload/RichFilemanager/documents/2026-2027/org_metod/'
SOURCES = {'kege': RCOI + '11/Перечень_ПО_ЕГЭ_ИНФ-2027_г.pdf',
           'koge': RCOI + '9/Перечень_ПО_ОГЭ_ИНФ-2027.pdf'}
PROFILES = {'kege': 'КЕГЭ', 'koge': 'КОГЭ', 'all': 'КЕГЭ и КОГЭ'}
ECLIPSE_RELEASE = '2026-06'
ECLIPSE_FILENAME = f'eclipse-java-{ECLIPSE_RELEASE}-R-linux-gtk-x86_64.tar.gz'
ECLIPSE_DESKTOP_FILENAME = f'Eclipse_IDE_{ECLIPSE_RELEASE}.desktop'
ECLIPSE_DNO_MIRROR = 'https://dno-it.ru/tmp/'
ECLIPSE_URLS = (('Облако МОС', 'https://cloud-edu.mos.ru/s/wD7JrAxTMBEqWTG/download/' + ECLIPSE_FILENAME),
                ('DNO IT', ECLIPSE_DNO_MIRROR + ECLIPSE_FILENAME),
                ('Eclipse Foundation', 'https://download.eclipse.org/technology/epp/downloads/release/'
                 f'{ECLIPSE_RELEASE}/R/{ECLIPSE_FILENAME}'))
ECLIPSE_DESKTOP_URLS = (
    ('Облако МОС', 'https://cloud-edu.mos.ru/s/WXqzYc5j5jo6NG8/download/' + ECLIPSE_DESKTOP_FILENAME),
    ('DNO IT', ECLIPSE_DNO_MIRROR + ECLIPSE_DESKTOP_FILENAME),
)
ECLIPSE_SHA512 = ('7e30aeaf1227068d00deabe45f397a9cb82a251f77c4df760e471f0811b9de4d5b5fc'
                  'dfbe2ab750f0c9db68d3de763e32ae739ef4dc03617f7892f2accd3f344')
RPM_ECLIPSE = Path('/opt/eclipse-ide')
ECLIPSE_APP = Path(f'/opt/eclipse-java-{ECLIPSE_RELEASE}')
LEGACY_ECLIPSE_APP = Path('/opt/eclipse-java-2020-09')
LEGACY_ECLIPSE_SHA512 = ('38b063a4df5a0ae6d22f82fb1c64281e462ef8b4de6e4cc970d47e89575c447376550e'
                         'bc8063b8bcf2c6532ac7a276fe9d4c79f140846357c4218899f9d93bf3')
ECLIPSE_DESKTOP = Path('/usr/local/share/applications/dno-exam-eclipse.desktop')
MC_ARCHIVE_RPM = 'https://mirror.rosa.ru/repo-archive/rosa2021.1/x86_64/main/mc-4.8.30-2-rosa2021.1.x86_64.rpm'
MC_ARCHIVE_SHA256 = '95ad7615efad8e1c353bf7d66af8bd629d24891fcb7c8f2482338ea2c2579ec6'
MC_ARCHIVE_CACHE = Path('/var/cache/dno-gia')
RPM_FORMAT = 'DNO|%{name}|%{epoch}|%{version}|%{release}|%{arch}'
EXTENSIONS = ('ms-dotnettools.csharp', 'ms-vscode.cpptools')
YANDEX_BROWSER = 'yandex-browser'
YANDEX_INSTALLER = 'get-yandex-browser'
YANDEX_REPLACEMENT_QUESTION = 'Заменить пакет get-yandex-browser на Яндекс Браузер из репозитория'
YANDEX_EXTRA_REMOVALS = 'Замена потребует удаления дополнительных пакетов:'
SOFTWARE_PENDING = 'Требуют внимания: '


@dataclass(frozen=True)
class Requirement:
    name: str
    version: str = ''
    title: str = ''
    exact: bool = False

    def title_with_version(self):
        constraint = (' = ' if self.exact else ' ≥ ') + self.version if self.version else ''
        return (self.title or self.name) + constraint


COMMON = (
    Requirement('libreoffice-writer', '24.8', 'LibreOffice Writer'),
    Requirement('libreoffice-impress', '24.8', 'LibreOffice Impress'),
    Requirement('libreoffice-calc', '24.8', 'LibreOffice Calc'),
    Requirement('kumir-all', '2.1.0', 'КуМир', exact=True),
    Requirement('codeblocks', '20.03', 'Code::Blocks'),
    Requirement('gcc', '10.3.1', 'GNU C'),
    Requirement('gcc-c++', '10.3.1', 'GNU C++'),
    Requirement('pascalabcnet', '3.10.3', 'PascalABC.NET'),
    Requirement('python3.11', '3.11', 'Python'),
    Requirement('python3.11-idle', '3.11', 'Python IDLE'),
    Requirement('wing-101', '10.0.10', 'Wing IDE 101'),
    Requirement('pycharm-community', '2020.2.3', 'PyCharm Community'),
    Requirement('mc', '4.8.30', 'Midnight Commander'),
)
KEGE = (
    Requirement('myoffice-education', '3.1', 'МойОфис'),
    Requirement('r7-office', '7.3', 'Р7-Офис'),
    Requirement('firefox', title='Mozilla Firefox'),
    Requirement('chromium-browser-stable', title='Chromium'),
    Requirement(YANDEX_BROWSER, title='Яндекс Браузер'),
    Requirement('plasma5-ark', title='Архиватор Ark'),
    Requirement('vscode', '1.148.0-3', 'Visual Studio Code'),
    Requirement('vscode-exam-extensions', '1.0.0-14'),
    Requirement('dotnet-sdk-10.0', title='.NET SDK 10'),
    Requirement('java-11-openjdk-devel', '11.0.8', 'Java JDK 11'),
    Requirement('eclipse-ide', '2026.06', 'Eclipse IDE for Java Developers'),
)
KOGE = (Requirement('basic256', '2.0.0.11', 'BASIC-256', exact=True),)


@dataclass(frozen=True)
class Package:
    name: str
    epoch: str
    version: str
    release: str
    arch: str

    def label(self):
        return self.epoch if self.epoch.isdigit() else '0', self.version, self.release

    def spec(self):
        epoch = '' if self.label()[0] == '0' else self.epoch + ':'
        return f'{self.name}-{epoch}{self.version}-{self.release}.{self.arch}'


def requirements(profile):
    if profile not in PROFILES:
        raise ValueError('Выберите КЕГЭ, КОГЭ или оба профиля.')
    return COMMON + (KEGE if profile != 'koge' else ()) + (KOGE if profile != 'kege' else ())


def package_rows(output, arch):
    rows = {}
    for line in output.splitlines():
        fields = line.split('|')
        if len(fields) == 6 and fields[0] == 'DNO' and fields[-1] in {arch, 'noarch'}:
            package = Package(*fields[1:])
            rows.setdefault(package.name, []).append(package)
    return rows


def compatible(package, requirement, compare):
    if not requirement.version:
        return True
    version, _, release = requirement.version.partition('-')
    comparison = compare(('0', package.version, package.release if release else ''), ('0', version, release))
    return comparison == 0 if requirement.exact else comparison >= 0


def system_packages(needs, arch):
    installed = printers.checked('rpm', '-qa', '--qf', RPM_FORMAT + '\n', timeout=45)
    rows = package_rows(installed, arch)
    return {req.name: rows[req.name] for req in needs if req.name in rows}


def eclipse_bundled_java(directory):
    return next((path for path in directory.glob('plugins/org.eclipse.justj.*/jre/bin/java') if path.is_file()), None)


def eclipse_directory():
    if (os.access('/usr/bin/eclipse-ide', os.X_OK) and os.access(RPM_ECLIPSE / 'eclipse', os.X_OK) and eclipse_bundled_java(RPM_ECLIPSE)
            and next((RPM_ECLIPSE / 'plugins').glob('org.eclipse.jdt.core.compiler.batch_*.jar'), None)):
        return RPM_ECLIPSE
    return eclipse_archive_directory()


def eclipse_archive_directory():
    for directory, digest in ((ECLIPSE_APP, ECLIPSE_SHA512), (LEGACY_ECLIPSE_APP, LEGACY_ECLIPSE_SHA512)):
        marker = directory / '.verified-sha512'
        if ((directory / 'eclipse').is_file() and marker.is_file() and marker.read_text(encoding='ascii').strip() == digest
                and (directory != ECLIPSE_APP or eclipse_bundled_java(directory))):
            return directory
    return None


def eclipse_archive_installed():
    return eclipse_archive_directory() is not None


def install_mc_archive():
    MC_ARCHIVE_CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    source = MC_ARCHIVE_CACHE / MC_ARCHIVE_RPM.rsplit('/', 1)[-1]
    if (not source.is_symlink() and source.is_file()
            and hashlib.sha256(source.read_bytes()).hexdigest() == MC_ARCHIVE_SHA256):
        print('Midnight Commander: используется архивный RPM из кеша.', flush=True)
    else:
        print('Midnight Commander: скачивание архивного RPM ROSA.', flush=True)
        with tempfile.TemporaryDirectory(prefix='.mc-', dir=MC_ARCHIVE_CACHE) as directory:
            staged = Path(directory) / source.name
            subprocess.run(['/usr/bin/curl', '--fail', '--location', '--silent', '--show-error',
                            '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '15',
                            '--max-time', '90', '--output', str(staged), MC_ARCHIVE_RPM],
                           check=True, stdin=subprocess.DEVNULL)
            if hashlib.sha256(staged.read_bytes()).hexdigest() != MC_ARCHIVE_SHA256:
                raise RuntimeError('Контрольная сумма архивного пакета Midnight Commander не совпала.')
            staged.replace(source)
    printers.checked('rpm', '-K', str(source))
    subprocess.run(['/usr/bin/dnf', '-y', 'install', str(source)], check=True, stdin=subprocess.DEVNULL)


def install_eclipse_archive():
    # Stage on the same filesystem as the final directory. Check the publisher's
    # pinned digest before handing the archive to tar.
    with tempfile.TemporaryDirectory(prefix='.dno-eclipse-', dir=ECLIPSE_APP.parent) as temp:
        work = Path(temp)
        archive = work / 'eclipse.tar.gz'
        for label, url in ECLIPSE_URLS:
            print(f'Загрузка Eclipse IDE {ECLIPSE_RELEASE} R · {label}…', flush=True)
            try:
                subprocess.run(['/usr/bin/curl', '--fail', '--location', '--silent', '--show-error', '--proto', '=https',
                                '--proto-redir', '=https', '--connect-timeout', '15', '--max-time', '900',
                                '--speed-limit', '10240', '--speed-time', '45', '--output', str(archive), url],
                               check=True, stdin=subprocess.DEVNULL)
            except subprocess.CalledProcessError:
                print(f'Не удалось скачать архив с источника «{label}».', flush=True)
                continue
            digest = hashlib.sha512()
            with archive.open('rb') as file:
                for block in iter(lambda: file.read(1024 * 1024), b''):
                    digest.update(block)
            if digest.hexdigest() == ECLIPSE_SHA512:
                break
            print(f'Архив с источника «{label}» не прошёл проверку SHA-512.', flush=True)
        else:
            raise RuntimeError('Не удалось получить архив Eclipse с контрольной суммой Eclipse Foundation.')
        subprocess.run(['/bin/tar', '-xzf', str(archive), '-C', str(work), '--no-same-owner', '--no-same-permissions'],
                       check=True, stdin=subprocess.DEVNULL)
        eclipse = work / 'eclipse'
        if not (eclipse / 'eclipse').is_file() or not (eclipse / 'eclipse.ini').is_file() or not eclipse_bundled_java(eclipse):
            raise RuntimeError('В проверенном архиве Eclipse отсутствуют файлы запуска или встроенная Java.')
        (eclipse / '.verified-sha512').write_text(ECLIPSE_SHA512 + '\n', encoding='ascii')
        eclipse.rename(ECLIPSE_APP)
    print(f'Eclipse IDE установлен в {ECLIPSE_APP}.', flush=True)


def eclipse_desktop_name():
    # Take only the display name. Launch options come from the verified local installation.
    for label, url in ECLIPSE_DESKTOP_URLS:
        try:
            result = subprocess.run(['/usr/bin/curl', '--fail', '--location', '--silent', '--show-error',
                                     '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '5',
                                     '--max-time', '10', '--max-filesize', '16384', url],
                                    capture_output=True, check=True, stdin=subprocess.DEVNULL)
            template = ConfigParser(interpolation=None)
            template.read_string(result.stdout.decode('utf-8-sig'))
            entry = template['Desktop Entry']
            name = entry.get('Name', '').strip()
            if entry.get('Type') == 'Application' and name.isprintable() and len(name) <= 120:
                print(f'Шаблон ярлыка Eclipse получен из источника «{label}».', flush=True)
                return name
        except (OSError, UnicodeError, KeyError, ConfigError, subprocess.SubprocessError):
            pass
        print(f'Не удалось получить шаблон ярлыка Eclipse из источника «{label}».', flush=True)
    return f'Eclipse IDE for Java Developers ({ECLIPSE_RELEASE} R)'


def write_eclipse_menu():
    directory = eclipse_archive_directory()
    if directory is None:
        raise RuntimeError('Не найдена проверенная установка Eclipse.')
    java_option = ''
    if directory == LEGACY_ECLIPSE_APP:
        files = printers.checked('rpm', '-ql', 'java-11-openjdk-headless').splitlines()
        java = next((file for file in files if file.startswith('/usr/lib/jvm/') and file.endswith('/bin/java') and Path(file).is_file()), None)
        if not java:
            raise RuntimeError('Не найден исполняемый файл OpenJDK 11 для запуска Eclipse 2020-09.')
        java_option = f' -vm {java}'
    command = f'{directory}/eclipse{java_option}'
    icon = f'{directory}/icon.xpm'
    name = None
    if not ECLIPSE_DESKTOP.is_symlink() and ECLIPSE_DESKTOP.is_file():
        previous = ECLIPSE_DESKTOP.read_text(encoding='utf-8', errors='replace').splitlines()
        if f'Exec={command}' in previous:
            name = next((line[5:] for line in previous if line.startswith('Name=')), None)
    if not name:
        name = eclipse_desktop_name() if directory == ECLIPSE_APP else 'Eclipse IDE for Java Developers (2020-09 R)'
    ECLIPSE_DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=ECLIPSE_DESKTOP.parent, delete=False) as output:
        temp = Path(output.name)
        output.write(f'''[Desktop Entry]
Type=Application
Name={name}
Exec={command}
Icon={icon}
Terminal=false
Categories=Development;IDE;
''')
    try:
        temp.chmod(0o644)
        temp.replace(ECLIPSE_DESKTOP)
    finally:
        if temp.exists():
            temp.unlink()


def yandex_installer_present():
    return printers.command('rpm', '-q', '--quiet', YANDEX_INSTALLER, timeout=5).returncode == 0


def replace_yandex_installer(package):
    import dnf
    import dnf.exceptions

    try:
        with dnf.Base() as base:
            base.conf.read()
            base.conf.clean_requirements_on_remove = False
            base.read_all_repos()
            base.fill_sack()
            if base.sack.query().installed().filter(name=YANDEX_INSTALLER):
                base.remove(YANDEX_INSTALLER)
            base.install(package.spec())
            if not base.resolve(allow_erasing=True):
                return
            installs = base.transaction.install_set
            replaced = {(item.name, item.arch) for item in installs}
            extra_removals = sorted({str(item) for item in base.transaction.remove_set
                                     if item.name != YANDEX_INSTALLER and (item.name, item.arch) not in replaced})
            if extra_removals:
                raise RuntimeError(f'{YANDEX_EXTRA_REMOVALS} {", ".join(extra_removals)}. Замена пропущена.')
            if not any(item.name == YANDEX_BROWSER for item in installs):
                raise RuntimeError('DNF не включил Яндекс Браузер в транзакцию. Замена пропущена.')
            print(f'Яндекс Браузер: выполняется проверенная замена пакета {YANDEX_INSTALLER}.', flush=True)
            base.download_packages(installs)
            for item in installs:
                result, message = base.package_signature_check(item)
                if result:
                    raise RuntimeError(message)
            base.do_transaction()
    except dnf.exceptions.Error as error:
        raise RuntimeError(f'Транзакция DNF для Яндекс Браузера: {error}') from None


DNF = ('/usr/bin/dnf',)
REPO_ERROR = 'Ошибка загрузки из репозитория: '


def dnf_install(packages, *, refresh=False):
    """Keep the live log and identify only checksum errors from this transaction."""
    args = [*DNF, '-y', *(['--refresh'] if refresh else []), 'install', *(p.spec() for p in packages)]
    damaged = set()
    mismatch = False
    with subprocess.Popen(args, env=dict(os.environ, LC_ALL='C'), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding='utf-8', errors='replace') as process:
        for line in process.stdout:
            print(line, end='', flush=True)
            lower = line.lower()
            if "checksum doesn't match" in lower or 'checksum mismatch' in lower:
                mismatch = True
                for package in packages:
                    if f'{package.name}-{package.version}-{package.release}' in line:
                        damaged.add(package.name)
    if not process.returncode:
        return None  # Another mirror may have succeeded.
    if not mismatch:
        raise subprocess.CalledProcessError(process.returncode, args)
    return damaged


def install_packages(packages, failures=None):
    """Retry once, then isolate bad downloads without bypassing DNF validation."""
    if failures is None:
        failures = set()
    pending = [p for p in packages if p.name not in failures]
    if pending and dnf_install(pending) is not None:
        print('Не совпала контрольная сумма RPM. Очищаем кеш DNF и повторяем загрузку один раз.', flush=True)
        for kind in ('packages', 'metadata'):
            result = subprocess.run([*DNF, 'clean', kind], stdin=subprocess.DEVNULL)
            if result.returncode:
                print(f'⚠ Не удалось очистить кеш DNF ({kind}).', flush=True)
        groups = [pending]
        refresh = True
        while groups:
            group = groups.pop()
            damaged = dnf_install(group, refresh=refresh)
            refresh = False
            if damaged is None:
                continue
            if not damaged and len(group) > 1:
                # The broken RPM may be a dependency, absent from the requested list.
                middle = len(group) // 2
                groups.extend((group[:middle], group[middle:]))
                continue
            blocked = damaged or {group[0].name}
            failures.update(blocked)
            print(REPO_ERROR + 'не совпала контрольная сумма пакета или зависимости для '
                  + ', '.join(sorted(blocked)) + '. Продолжаем без него.', flush=True)
            rest = [p for p in group if p.name not in blocked]
            if rest:
                groups.append(rest)
    skipped = [p.name for p in packages if p.name in failures]
    if skipped:
        raise RuntimeError('Пропущены из-за ошибки контрольной суммы: ' + ', '.join(skipped))


def install_local_packages(bundle, packages, hashes):
    try:
        # Probe the entire group before committing. A single missing
        # dependency must not block unrelated applications.
        bundle.install(packages, hashes)
    except subprocess.CalledProcessError:
        if len(packages) == 1:
            print(f'⚠ Не удалось установить из комплекта: {packages[0].spec()}.', flush=True)
            return
        middle = len(packages) // 2
        install_local_packages(bundle, packages[:middle], hashes)
        install_local_packages(bundle, packages[middle:], hashes)


def run(profile, apply=False, *, replace_yandex=False, failures=None, bundle=None, offline_policy="use_verified", needs=None):
    import rpm

    needs = requirements(profile) if needs is None else needs
    with printers.locked():
        return _run(needs, profile, apply, rpm.labelCompare, replace_yandex=replace_yandex, failures=failures,
                    bundle=bundle, offline_policy=offline_policy)


def _run(needs, profile, apply, compare, *, replace_yandex=False, failures=None, bundle=None,
         offline_policy="use_verified"):
    if failures is None:
        failures = set()
    arch = printers.checked('rpm', '--eval', '%{_arch}').strip()
    installed = system_packages(needs, arch)
    print(f'ПО для {PROFILES[profile]} · перечень РЦОИ 2027 года', flush=True)
    unresolved = [req for req in needs if not any(compatible(pkg, req, compare) for pkg in installed.get(req.name, []))]
    available = {}
    local_hashes = None
    local_packages = []
    if unresolved:
        names = {req.name for req in unresolved}
        if bundle:
            names.update(p.name for p in bundle.index)
        options = ('--setopt=timeout=8', '--setopt=retries=1', '--setopt=skip_if_unavailable=False') if bundle else ()
        try:
            query = printers.command('dnf', '-q', '--refresh' if apply else '--cacheonly', *options, 'repoquery',
                                     f'--archlist={arch},noarch', '--qf', RPM_FORMAT, *sorted(names), timeout=180)
        except subprocess.TimeoutExpired:
            if not bundle:
                raise
            query = None
        if (query is None or query.returncode) and not bundle:
            print(REPO_ERROR + 'не удалось прочитать метаданные DNF.', flush=True)
            print(SOFTWARE_PENDING + PROFILES[profile] + ' — ' + ', '.join(r.title_with_version() for r in unresolved), flush=True)
            raise RuntimeError(query.stderr.strip() or 'Не удалось прочитать репозитории МОС12.')
        if query is not None and not query.returncode:
            available = package_rows(query.stdout, arch)
            if bundle:
                try:
                    local_hashes = install_bundle.remote_hashes({p.name for p in bundle.index})
                except Exception as error:  # Unlike ordinary installation DNF may lack its Python bindings.
                    print(f'Не удалось сверить SHA-256 с метаданными: {error}', flush=True)
                    local_hashes = {}
                for name, entries in available.items():
                    for entry in entries:
                        local_hashes.setdefault((name, *entry.label(), entry.arch), set())
        elif bundle:
            print('Автономная установка. Сверка с репозиториями недоступна.', flush=True)
    to_install = []
    browser = None
    missing = []
    use_eclipse_archive = False
    eclipse_package = None
    archive_mc = None
    for req in needs:
        current = installed.get(req.name, [])
        selected = next((pkg for pkg in current if compatible(pkg, req, compare)), None)
        if selected and req.name == 'eclipse-ide' and eclipse_directory() != RPM_ECLIPSE:
            selected = None
        if selected:
            print(f'✓ {req.title or req.name}: {selected.version}-{selected.release} уже установлен.', flush=True)
            continue
        options = [pkg for pkg in available.get(req.name, []) if compatible(pkg, req, compare)]
        newer_installed = req.exact and any(compare(('0', pkg.version, ''), ('0', req.version, '')) > 0 for pkg in current)
        options.sort(key=cmp_to_key(lambda left, right: compare(left.label(), right.label())))
        local = None
        if bundle and not newer_installed and req.name not in failures:
            if options and local_hashes and bundle.matching(options[-1], local_hashes):
                local = options[-1]
            elif req.name not in available:
                choices = [p for p in bundle.index if p.name == req.name and compatible(p, req, compare)]
                if choices and bundle.allow_fallback(offline_policy):
                    local = max(choices, key=cmp_to_key(lambda a, b: compare(a.label(), b.label())))
        if local is not None:
            if req.name == YANDEX_BROWSER and apply and yandex_installer_present():
                if not options:
                    missing.append(req.title_with_version())
                    print('⚠ Для замены get-yandex-browser требуется доступ к репозиторию.', flush=True)
                    continue
            else:
                local_packages.append((req, local))
                print(f'+ {req.title or req.name}: {local.version}-{local.release} из комплекта.', flush=True)
                continue
        if options and not newer_installed:
            if req.name == 'eclipse-ide':
                eclipse_package = options[-1]
            elif req.name == YANDEX_BROWSER:
                browser = req, options[-1]
            else:
                to_install.append((req, options[-1]))
            print(f'+ {req.title or req.name}: {options[-1].version}-{options[-1].release} из репозитория.', flush=True)
        elif not bundle and req.name == 'mc' and req.version == '4.8.30' and arch == 'x86_64':
            archive_mc = req
            observed = ', '.join(sorted({pkg.version for pkg in current})) or 'пакет отсутствует'
            print(f'+ Midnight Commander 4.8.30 из архива ROSA. Сейчас: {observed}.', flush=True)
        elif not bundle and req.name == 'eclipse-ide' and arch == 'x86_64':
            use_eclipse_archive = True
            directory = eclipse_archive_directory()
            status = f'уже установлен в {directory}' if directory else f'{ECLIPSE_RELEASE} R из архива (SHA-512)'
            print(f'• Eclipse IDE: {status}.', flush=True)
        else:
            observed = ', '.join(sorted({f'{pkg.version}-{pkg.release}' for pkg in current + available.get(req.name, [])})) or 'нет'
            missing.append(req.title_with_version())
            print(f'⚠ {missing[-1]}: подходящий пакет не выбран. Найденные версии: {observed}.', flush=True)
    if apply:
        # A browser conflict or archive failure must not stop the rest of the profile.
        if to_install:
            try:
                install_packages([package for _, package in to_install], failures)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f'⚠ Не удалось установить пакеты экзаменационного ПО: {error}', flush=True)
            checked_installed = system_packages([req for req, _ in to_install], arch)
            for req, _ in to_install:
                if not any(compatible(pkg, req, compare) for pkg in checked_installed.get(req.name, [])):
                    missing.append(req.title_with_version())
        if local_packages:
            try:
                install_local_packages(bundle, [package for _, package in local_packages], local_hashes)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f'⚠ Установка из комплекта: {error}', flush=True)
            checked = system_packages([req for req, _ in local_packages], arch)
            for req, _ in local_packages:
                if not any(compatible(pkg, req, compare) for pkg in checked.get(req.name, [])):
                    missing.append(req.title_with_version())
                elif req.name == 'eclipse-ide' and eclipse_directory() != RPM_ECLIPSE:
                    missing.append(req.title_with_version())
        if browser:
            req, package = browser
            try:
                if yandex_installer_present():
                    if not replace_yandex:
                        raise RuntimeError(f'Пакет {YANDEX_INSTALLER} требует подтверждения замены. Установка браузера пропущена.')
                    replace_yandex_installer(package)
                else:
                    install_packages([package], failures)
                if not system_packages([req], arch).get(req.name):
                    raise RuntimeError('RPM не подтвердил установку браузера.')
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                missing.append(req.title_with_version())
                print(f'⚠ Яндекс Браузер: {error}', flush=True)
        if archive_mc:
            try:
                checked_installed = system_packages([archive_mc], arch)
                if not any(compatible(pkg, archive_mc, compare) for pkg in checked_installed.get('mc', [])):
                    install_mc_archive()
                    checked_installed = system_packages([archive_mc], arch)
                    if not any(compatible(pkg, archive_mc, compare) for pkg in checked_installed.get('mc', [])):
                        raise RuntimeError('RPM не подтвердил установку версии 4.8.30 или новее.')
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                missing.append(archive_mc.title_with_version())
                print(f'⚠ Midnight Commander: {error}', flush=True)
        if eclipse_package:
            try:
                install_packages([eclipse_package], failures)
                if eclipse_directory() != RPM_ECLIPSE:
                    raise RuntimeError('Не найдены Eclipse, встроенная Java или компилятор JDT.')
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f'⚠ Eclipse из репозитория: {error}. Проверяем архив.', flush=True)
                if bundle:
                    missing.append('Eclipse IDE')
                else:
                    use_eclipse_archive = True
        if use_eclipse_archive:
            try:
                if not eclipse_archive_installed():
                    install_eclipse_archive()
                write_eclipse_menu()
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                missing.append('Eclipse IDE')
                print(f'⚠ Eclipse IDE: {error}', flush=True)
        if any(req.name == 'vscode-exam-extensions' for req in needs):
            listing = printers.command('rpm', '-ql', 'vscode-exam-extensions').stdout.splitlines()
            for extension in EXTENSIONS:
                if not any('/' + extension + '-' in path and path.endswith('/package.json') and Path(path).is_file() for path in listing):
                    missing.append(extension + ' из vscode-exam-extensions')
    if missing:
        print(SOFTWARE_PENDING + PROFILES[profile] + ' — ' + ', '.join(dict.fromkeys(missing)), flush=True)
        return 2
    print('Проверка комплекта завершена.' if apply else 'План установки сформирован.', flush=True)
    return 0
