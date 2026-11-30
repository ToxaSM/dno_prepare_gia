"""Check official GitHub releases and verify their installation archives."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPOSITORY = 'ToxaSM/dno_prepare_gia'
REPOSITORY_URL = f'https://github.com/{REPOSITORY}'
MAX_PACKAGE = 32 * 1024 * 1024
RELEASES_API = f'https://api.github.com/repos/{REPOSITORY}/releases'
RELEASE_API = f'{RELEASES_API}/latest'
RELEASE_HOSTS = {'api.github.com', 'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}


@dataclass(frozen=True)
class Release:
    version: str
    archive_url: str
    digest: str
    size: int
    filename: str


def version_key(value):
    if not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6}){2}', value):
        raise ValueError('Некорректный номер версии.')
    return tuple(map(int, value.split('.')))


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != 'https' or target.netloc not in RELEASE_HOSTS:
            raise RuntimeError('GitHub перенаправил загрузку на неподдерживаемый адрес.')
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def open_url(url, accept):
    request = Request(url, headers={'User-Agent': 'DNO-GIA-MOS12', 'Accept': accept})
    return build_opener(ReleaseRedirect()).open(request, timeout=8)


def installed_version(gui):
    match = re.search(r"(?m)^APP_VERSION = '([0-9]+\.[0-9]+\.[0-9]+)'$", gui.read_text(encoding='utf-8'))
    if match is None:
        raise RuntimeError('Не удалось прочитать установленную версию программы.')
    return match[1]


def read_release(url):
    try:
        with open_url(url, 'application/vnd.github+json') as response:
            release = json.loads(response.read(1024 * 1024))
    except HTTPError as error:
        if error.code == 404:
            raise RuntimeError('Публичный релиз GitHub пока недоступен.') from error
        raise RuntimeError(f'GitHub вернул HTTP {error.code}.') from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError('Нет доступа к GitHub. Проверьте интернет-соединение.') from error
    tag = release.get('tag_name', '')
    if release.get('draft') or release.get('prerelease') or not tag.startswith('v'):
        raise RuntimeError('GitHub не вернул номер стабильного релиза.')
    version = tag[1:]
    version_key(version)
    return version, release


def release_asset(version, release):
    filename = f'dno-gia-{version}-1.x86_64.rpm'
    url = f'{REPOSITORY_URL}/releases/download/v{version}/{filename}'
    for asset in release.get('assets', []):
        digest = asset.get('digest') or ''
        size = asset.get('size')
        if (asset.get('name') == filename and asset.get('state') == 'uploaded'
                and asset.get('browser_download_url') == url and re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
                and type(size) is int and 0 < size <= MAX_PACKAGE):
            return Release(version, url, digest[7:], size, filename)
    raise RuntimeError('У новой версии отсутствует RPM с контрольной суммой GitHub.')


def latest(current):
    version, release = read_release(RELEASE_API)
    return release_asset(version, release) if version_key(version) > version_key(current) else None


def download(release, destination):
    digest = hashlib.sha256()
    size = 0
    deadline = time.monotonic() + 60
    with open_url(release.archive_url, 'application/octet-stream') as response, destination.open('xb') as archive:
        while chunk := response.read(65536):
            size += len(chunk)
            if size > release.size or time.monotonic() > deadline:
                raise RuntimeError('Превышен допустимый размер или срок загрузки обновления.')
            digest.update(chunk)
            archive.write(chunk)
    if size != release.size or digest.hexdigest() != release.digest:
        raise RuntimeError('Размер или контрольная сумма загруженного обновления не совпали.')


def install(current, expected):
    if version_key(current) >= version_key(expected):
        print(f'Версия {current} уже установлена. Откройте программу заново.', flush=True)
        return 0
    version, metadata = read_release(f'{RELEASES_API}/tags/v{expected}')
    if version != expected:
        raise RuntimeError('GitHub вернул другой релиз. Повторите проверку обновлений.')
    release = release_asset(version, metadata)
    with tempfile.TemporaryDirectory(prefix='dno-gia-update-', dir='/var/tmp') as directory:
        package_path = Path(directory) / release.filename
        print(f'Загрузка версии {release.version}…', flush=True)
        try:
            download(release, package_path)
        except (URLError, TimeoutError) as error:
            raise RuntimeError('Не удалось скачать обновление.') from error
        package = subprocess.check_output(
            ['/usr/bin/rpm', '-qp', '--qf', '%{NAME} %{VERSION} %{ARCH}', str(package_path)], text=True).strip()
        if package != f'dno-gia {release.version} x86_64':
            raise RuntimeError('Имя, архитектура или версия RPM не совпадают с релизом.')
        print('RPM проверен. Установка программы…', flush=True)
        return subprocess.run(['/usr/bin/dnf', '-y', 'install', str(package_path)], cwd='/', check=False).returncode
