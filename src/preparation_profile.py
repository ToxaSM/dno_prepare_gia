"""Read and write local and portable preparation profiles."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import stat
import tempfile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import cryptopro_license
import install_bundle
import setup_actions


LIMIT = 64 * 1024
QUESTIONS = {
    'rename': 'Переименовать ПК и сменить machine-id',
    'exam_user': 'Создать или настроить Examen',
    'autologin': 'Настроить автоматический вход',
    'system_backup': 'Создать системную резервную копию',
    'keep_one_backup': 'Хранить только последний архив ext4',
    'replace_yandex': 'Заменить get-yandex-browser на Яндекс Браузер',
    'confirm': 'Начать подготовку после выбора параметров',
    'printer': 'Настроить обнаруженный принтер',
    'scanner': 'Настроить обнаруженный сканер',
    'network': 'Отключить сеть в конце подготовки',
    'reboot': 'Перезагрузить ПК по завершении',
}


@dataclass
class Profile:
    actions: tuple = ()
    answers: dict = field(default_factory=dict)
    password_hash: str = field(default=None, repr=False)
    mode: str = None
    crypto_installer_url: str = field(default=None, repr=False)
    autologin_user: str = None
    exam_scope: str = None
    manual_system_backup: bool = None
    manual_answers: dict = field(default_factory=dict)
    manual_autologin_user: str = None
    packages: dict = field(default_factory=dict)


class HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != 'https':
            raise ValueError('Перенаправление профиля должно использовать HTTPS.')
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def read(source):
    location = str(source)
    if '://' in location:
        url = urlsplit(location)
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise ValueError('Для сетевого профиля укажите ссылку HTTPS без имени пользователя и пароля.')
        try:
            request = Request(location, headers={'Accept': 'application/json', 'User-Agent': 'DNO-GIA-MOS12'})
            with build_opener(HTTPSRedirect()).open(request, timeout=15) as response:
                data = response.read(LIMIT + 1)
        except (URLError, TimeoutError, OSError):
            raise RuntimeError('Не удалось загрузить профиль по HTTPS.') from None
    else:
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('Выберите обычный файл JSON.')
            data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError('Профиль должен быть размером до 64 КиБ.')
    try:
        value = json.loads(data)
    except (UnicodeError, ValueError):
        raise ValueError('Не удалось прочитать JSON профиля.') from None
    if not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1:
        raise ValueError('Профиль должен иметь версию 1.')
    actions = value.get('actions', [])
    if not isinstance(actions, list) or any(not isinstance(item, str) for item in actions):
        raise ValueError('Список действий профиля должен быть массивом строк.')
    answers = value.get('answers', {})
    manual_answers = value.get('manual_answers', {})
    for fields in (answers, manual_answers):
        if not isinstance(fields, dict) or any(key not in QUESTIONS or type(answer) is not bool
                                               for key, answer in fields.items()):
            raise ValueError('Ответы профиля должны содержать известные параметры со значениями true или false.')
    password = value.get('examen_password_hash')
    if password is not None and not setup_actions.valid_exam_password_hash(password):
        raise ValueError('Профиль содержит некорректный хеш пароля Examen.')
    mode = value.get('mode')
    if mode not in (None, 'full', 'manual'):
        raise ValueError('Неизвестный режим профиля подготовки.')
    installer = value.get('cryptopro_installer_url')
    if installer is not None:
        installer = cryptopro_license.installer_url(installer)
    autologin = value.get('autologin_user')
    if autologin is not None:
        autologin = setup_actions.autologin_name(autologin)
    manual_autologin = value.get('manual_autologin_user')
    if manual_autologin is not None:
        manual_autologin = setup_actions.autologin_name(manual_autologin)
    scope = value.get('exam_scope')
    if scope is not None and (mode == 'manual' or scope not in (
            'written-9', 'written-11', 'written-both', 'computer-9', 'computer-11', 'computer-both')):
        raise ValueError('Неизвестный вид экзамена в профиле полной подготовки.')
    manual_system_backup = value.get('manual_system_backup')
    if manual_system_backup is not None and type(manual_system_backup) is not bool:
        raise ValueError('Параметр системной копии ручной настройки должен иметь значение true или false.')
    return Profile(tuple(dict.fromkeys(actions)), answers, password, mode=mode,
                   crypto_installer_url=installer, autologin_user=autologin, exam_scope=scope,
                   manual_system_backup=manual_system_backup, manual_answers=manual_answers,
                   manual_autologin_user=manual_autologin, packages=install_bundle.profile_options(value.get("packages", {})))


def write(path, profile):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {'version': 1, 'actions': list(profile.actions)}
    if profile.packages:
        data['packages'] = install_bundle.profile_options(profile.packages)
    if profile.mode:
        data['mode'] = profile.mode
    if profile.exam_scope:
        data['exam_scope'] = profile.exam_scope
    if profile.answers:
        data['answers'] = profile.answers
    if profile.manual_system_backup is not None:
        data['manual_system_backup'] = profile.manual_system_backup
    if profile.manual_answers:
        data['manual_answers'] = profile.manual_answers
    if profile.manual_autologin_user is not None:
        data['manual_autologin_user'] = setup_actions.autologin_name(profile.manual_autologin_user)
    if profile.password_hash:
        data['examen_password_hash'] = profile.password_hash
    if profile.crypto_installer_url:
        data['cryptopro_installer_url'] = cryptopro_license.installer_url(profile.crypto_installer_url)
    if profile.autologin_user is not None:
        data['autologin_user'] = setup_actions.autologin_name(profile.autologin_user)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.gia-profile-', delete=False,
                                         mode='w', encoding='utf-8') as output:
            temporary = Path(output.name)
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write('\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
