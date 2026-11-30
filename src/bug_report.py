"""Compose public GitHub issues from a redacted application log."""

import os
import re
import shutil
import subprocess

import release_updates


MAX_LOG = 16_000
SECRET = re.compile(
    r'(?im)\b(?:gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+)\b'
    r'|\$6\$[./0-9A-Za-z]{1,16}\$[./0-9A-Za-z]{86}'
    r'|(?-i:\b[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}\b|\b(?=[A-Z0-9]{25}\b)(?=[A-Z0-9]*[0-9])[A-Z0-9]{25}\b)'
    r'|(?<=://)[^/\s@]+@|(?<=\?)[^\s<>"\']+'
    r'|\b(?:token|password|пароль|authorization)\s*[:=]\s*[^\s,;]+'
    r'|/home/[^/\s]+'
    r'|\b(?:\d{1,3}\.){3}\d{1,3}\b'
    r'|\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b')


def redact(log):
    text = SECRET.sub('[скрыто]', log)
    hostname = os.uname().nodename
    for name in set((hostname, hostname.partition('.')[0])):
        if name:
            text = re.sub(r'(?<![\w.-])' + re.escape(name) + r'(?![\w.-])', '[имя ПК скрыто]', text)
    if len(text) > MAX_LOG:
        text = '… предыдущие записи сокращены …\n' + text[-MAX_LOG:]
    return text.strip()


def body(version, description, log):
    fence = '`' * max(3, 1 + max((len(match[0]) for match in re.finditer(r'`+', log)), default=0))
    return f'Версия приложения: {version}\n\n{description.strip()}\n\n### Журнал\n\n{fence}\n{log}\n{fence}\n'


def submit(title, content):
    executable = shutil.which('gh')
    if not executable or subprocess.run([executable, 'auth', 'status', '--hostname', 'github.com'],
                                         stdin=subprocess.DEVNULL, capture_output=True, timeout=10).returncode:
        return None
    process = subprocess.run([executable, 'issue', 'create', '--repo', release_updates.REPOSITORY,
                              '--title', title, '--body-file', '-'], input=content, text=True,
                             encoding='utf-8', capture_output=True, timeout=35)
    if process.returncode:
        raise RuntimeError('GitHub не подтвердил создание отчёта. Проверьте раздел Issues перед повторной отправкой.')
    url = process.stdout.strip().splitlines()[-1:]
    if not url or not re.fullmatch(re.escape(release_updates.REPOSITORY_URL) + r'/issues/[0-9]+', url[0]):
        raise RuntimeError('GitHub не вернул ссылку на отчёт. Проверьте раздел Issues.')
    return url[0]
