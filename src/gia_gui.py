#!/usr/bin/env python3
"""Local graphical launcher for GIA preparation on MOS Desktop."""

from configparser import Error as ConfigError, RawConfigParser
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from getpass import getuser
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import argparse
import json
import os
import pwd
import queue
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

import backup_inventory
import btrfs_backups
import bug_report
import console
import cryptopro_license
import ext4_backups
import printers
import scanner
import exam_software
import install_bundle
import startup_diagnostics as diagnostics
import station_versions
import ide_checks
import preparation_profile
import participants
import recovery
import release_updates
import setup_actions
from user_backups import UserBackups


HERE = Path(__file__).resolve().parent
ASSETS = HERE if (HERE / 'dno-gia.png').is_file() else HERE.parent / 'assets'
CORE = HERE / 'DNO_Prepare_GIA_2026_9.sh'
SYSTEM_INSTALL = Path('/opt/dno-gia')
APP_NAME = 'Подготовка ПК к ГИА 2027'
APP_VERSION = '1.5.0'
APP_AUTHOR = 'DNO IT'
LIGHT_COLORS = {
    'bg': '#f2f5f9', 'nav': '#e9eff6', 'panel': '#ffffff', 'field': '#f6f8fb', 'border': '#d8e2ed',
    'text': '#17263a', 'muted': '#53667d', 'disabled': '#627184', 'accent': '#245da0',
    'selected': '#dfedfc', 'accent_text': '#174981', 'hover': '#eaf2fa', 'green': '#08734d',
    'green_hover': '#075d40', 'green_divider': '#349575', 'good': '#13633f', 'good_fill': '#e0f3e9', 'good_selected': '#bce3d2',
    'bad': '#9b3041', 'bad_fill': '#fbe6eb', 'bad_selected': '#f7cbd4',
    'red': '#ad2f42', 'red_hover': '#8e2233',
    'disk_warning': '#b27718',
    'warning': '#774d12', 'warning_fill': '#faefd8', 'warning_selected': '#f4dda9',
}
DARK_COLORS = {
    'bg': '#111923', 'nav': '#16212d', 'panel': '#1b2735', 'field': '#15202c', 'border': '#314255',
    'text': '#eef5fc', 'muted': '#afbed0', 'disabled': '#93a3b7', 'accent': '#80bbf5',
    'selected': '#263f59', 'accent_text': '#b9dbff', 'hover': '#223347', 'green': '#206f53',
    'green_hover': '#2a7f61', 'green_divider': '#47977a', 'good': '#a8e7c5', 'good_fill': '#203e35', 'good_selected': '#305b49',
    'bad': '#ffc0cc', 'bad_fill': '#492c3a', 'bad_selected': '#653747',
    'red': '#a83145', 'red_hover': '#bb3a4f',
    'disk_warning': '#d49b38',
    'warning': '#f8d694', 'warning_fill': '#483b29', 'warning_selected': '#634d30',
}
PREPARATION_GROUPS = (
    ('Основные', (
        ('machine-id', 'Переименовать ПК и сменить machine-id'),
        ('exam-user', 'Создать и настроить учётную запись Examen'),
        ('autologin', 'Настроить автоматический вход'),
        ('system-update', 'Обновить систему'),
        ('sync-time', 'Синхронизировать время'),
        ('power-saving', 'Настроить сон от батареи и энергосбережение от сети'),
        ('automount', 'Включить автомонтирование флешек'),
        ('kde-desktops', 'Оставить один виртуальный рабочий стол KDE'),
        ('desktop-backup', 'Очистить рабочий стол с резервной копией'),
        ('gia-configs', 'Очистить старые конфигурации ГИА с резервной копией'),
        ('disable-updates', 'Отключить апплет обновлений'),
        ('disable-mos-identify', 'Отключить апплет идентификации'),
        ('disable-mos-appstore', 'Отключить магазин приложений МОС'),
        ('disable-sounds', 'Отключить системные звуки'),
        ('network-disable', 'Отключить сеть и запретить изменение настроек'),
    )),
    ('Подготовка к ГИА', (
        ('station-gia9', 'Установить станции ГИА-9'),
        ('station-gia11', 'Установить станции ГИА-11'),
        ('software-gia9', 'Установить ПО для КОГЭ'),
        ('software-gia11', 'Установить ПО для КЕГЭ'),
        ('cryptopro', 'Установить КриптоПРО'),
        ('shortcuts-stations', 'Создать ярлыки станций ГИА'),
        ('shortcuts-ides', 'Создать ярлыки для компьютерного экзамена'),
    )),
    ('Прочее', (
        ('usb-repair', 'Установить программу для восстановления флешек (mos-usb-repair)'),
        ('webcam-recorder', 'Установить программу для записи с веб-камеры (Kamoso)'),
        ('shortcuts-extra', 'Создать ярлыки дополнительного ПО'),
        ('refind', 'Выбрать МОС12 в rEFInd для запуска по умолчанию'),
        ('google-key', 'Обновить ключи Google Chrome'),
    )),
)
CONDITIONAL_ACTIONS = {'refind': 'refind', 'google-key': 'chrome'}
REBOOT_REQUIRED = {'machine-id': 'Перезагрузите компьютер, чтобы система и службы использовали новый machine-id.',
                   'refind': 'Новый выбор по умолчанию в rEFInd применяется при следующей загрузке компьютера.'}
PREPARATION_ACTIONS = dict(action for _, actions in PREPARATION_GROUPS for action in actions)
ACTION_HELP = {
    'machine-id': 'Меняет имя компьютера и обновляет /etc/machine-id. Для применения нового идентификатора перезагрузите ПК.',
    'kde-desktops': 'Сохраняет первый виртуальный рабочий стол KDE и удаляет остальные для выбранной учётной записи. '
                    'В активном сеансе изменение применяется сразу, в остальных — при следующем входе.',
    'exam-user': 'Создаёт локальную запись Examen с домашним каталогом /home/Examen и оболочкой Bash. '
                 'Добавляет запись в wheel. При создании использует пароль из профиля или запрашивает его. '
                 'Ярлыки и настройки KDE применяет к Examen.',
    'autologin': 'В /etc/sddm.conf задаёт пользователя, сеанс KDE Plasma и Relogin=false. '
                 'Выбор применяется при следующем запуске дисплейного менеджера.',
    'system-update': 'Обновляет установленные RPM и их зависимости через DNF из подключённых репозиториев. '
                     'Набор обновлений зависит от текущих версий на компьютере.',
    'sync-time': 'Получает текущее время через NTP, сверяет системные часы и сообщает результат в журнале.',
    'power-saving': 'При питании от сети отключает в KDE автоматический сон, затемнение, отключение экрана и сон '
                    'при закрытии крышки. От батареи включает сон при закрытии крышки или после 60 минут простоя '
                    '(5 минут при низком заряде). В systemd разрешает обычный сон и отключает гибернацию.',
    'automount': 'В KDE включает автомонтирование известных устройств при входе и подключении. '
                 'Сбрасывает настройки автомонтирования для внутренних разделов Windows. '
                 'Запоминает UUID съёмного накопителя после ручного монтирования в текущей учётной записи.',
    'desktop-backup': 'Перемещает текущий рабочий стол в скрытый каталог .desktop_backup_… в домашней папке '
                      'выбранного пользователя, затем создаёт пустой рабочий стол.',
    'gia-configs': 'Переносит найденные настройки EGKR_MSK, GIA09_PPE_MSK, GIA11_PPE и koge в '
                   'DNO_GIA_BACKUP внутри каталога конфигурации пользователя. Для отдельного экзамена берёт '
                   'соответствующие конфигурации.',
    'disable-updates': 'Запускает setup-gia disable-updates и проверяет удаление пакетов '
                       + ', '.join(setup_actions.SETTINGS['disable-updates']) + '.',
    'disable-mos-identify': 'Запускает setup-gia disable-mos-identify и проверяет удаление пакета '
                            + ', '.join(setup_actions.SETTINGS['disable-mos-identify']) + '.',
    'disable-mos-appstore': 'Запускает setup-gia disable-mos-appstore и проверяет удаление пакетов '
                            + ', '.join(setup_actions.SETTINGS['disable-mos-appstore']) + '.',
    'disable-sounds': 'Запускает setup-gia disable-sounds и проверяет удаление пакета '
                      + ', '.join(setup_actions.SETTINGS['disable-sounds']) + '.',
    'network-disable': 'Сохраняет состояние сети. Применяет правила Polkit против изменения настроек, '
                       'отключает Wi-Fi, останавливает и блокирует NetworkManager. '
                       'При полной подготовке применяется после проверки готовности.',
    'station-gia9': 'Устанавливает RPM GIA09_PPE_MSK (письменный ГИА-9) и koge (КОГЭ) через DNF.',
    'station-gia11': 'Устанавливает RPM GIA11_PPE для письменного ГИА-11 и КЕГЭ через DNF.',
    'software-gia9': 'Сверяет установленные версии и ставит недостающие RPM для КОГЭ.',
    'software-gia11': 'Сверяет установленные версии и ставит недостающие RPM для КЕГЭ. '
                      f'Если установить eclipse-ide из репозитория не удалось, используется архив Eclipse {exam_software.ECLIPSE_RELEASE} R.',
    'cryptopro': 'Сверяет SHA-256 пакетов из архива, устанавливает или восстанавливает RPM и активирует CSP '
                 'ключом из архива.',
    'shortcuts-stations': 'Добавляет на рабочий стол выбранного пользователя ярлыки установленных станций '
                          'GIA09_PPE_MSK, GIA11_PPE и koge.',
    'shortcuts-ides': 'Добавляет ярлыки доступных Code::Blocks, PascalABC.NET, IDLE, Wing, PyCharm, VS Code, '
                      'Eclipse, КуМир Стандарт и BASIC-256. Для Java JDK создаёт ярлык JShell с открытием терминала. '
                      'Также добавляет LibreOffice, МойОфис, редакторы Р7-Офис, Firefox, Chromium, Яндекс Браузер, '
                      'архиватор Ark и Midnight Commander. Существующие ярлыки пропускает.',
    'usb-repair': 'Устанавливает через DNF пакет mos-usb-repair для восстановления флешек.',
    'webcam-recorder': 'Устанавливает через DNF пакет kamoso для записи с веб-камеры.',
    'shortcuts-extra': 'Добавляет ярлыки установленных приложений: восстановление флешек (mos-usb-repair), '
                       'запись с веб-камеры (Kamoso) и «Подготовка ПК к ГИА 2027». Существующие ярлыки пропускает.',
    'system-backup': 'Перед настройкой создаёт системную копию. На Btrfs сохраняет снимки подтомов / и /home. '
                     'На ext4 создаёт файловый архив и показывает оценку объёма, свободного места и времени.\n\n'
                     'Если снять галочку, ручной запуск пропустит копию. При выгрузке JSON программа спросит, '
                     'нужна ли копия при запуске с этим профилем. Готовые копии видны в разделе «Резервные копии».',
    'refind': 'Сохраняет копию конфигурации rEFInd и выбирает запись MOS OS для запуска по умолчанию.',
    'google-key': 'Если установлен Google Chrome, загружает ключ подписи Google из официального источника '
                  'и импортирует его в RPM.',
}
for action, profile in (('software-gia9', 'koge'), ('software-gia11', 'kege')):
    ACTION_HELP[action] += '\n\nПакеты RPM\n' + ', '.join(
        requirement.name + ((' = ' if requirement.exact else ' ≥ ') + requirement.version if requirement.version else '')
        for requirement in exam_software.requirements(profile))
ACTION_HELP['cryptopro'] += '\n\nПакеты RPM\n' + ', '.join(name for name, _, _ in cryptopro_license.RPM_PACKAGES)
PREPARATION_STEP_LABELS = {**PREPARATION_ACTIONS,
                           'station-written-gia9': 'Установить станцию письменного ГИА-9',
                           'station-koge': 'Установить станцию КОГЭ'}
EXAM_MODES = {'written': 'письменным экзаменам', 'computer': 'компьютерным экзаменам'}
EXAM_CHOICES = {'9': 'ГИА-9', '11': 'ГИА-11', 'both': 'Оба экзамена'}
SOFTWARE_ACTIONS = {'software-gia9': 'koge', 'software-gia11': 'kege'}
RECOVERY_ADMIN_ACTIONS = {
    'install': ('printer-install', 'Настроить принтер'),
    'auto-printer': ('printer-install', 'Автоматически настроить принтер'),
    'test-print': ('test-print', 'Отправить пробную страницу на принтер'),
    'network-restore': ('network-restore', 'Восстановить сеть'),
    'network-final': ('network-disable', PREPARATION_ACTIONS['network-disable']),
    'sync-clock': ('sync-time', PREPARATION_ACTIONS['sync-time']),
    'set-clock': ('set-clock', 'Установить дату и время'),
    'kernel-install': ('kernel-install', 'Установить ядро Linux'),
    'station-install': ('station-install', 'Обновить станцию ГИА'),
    'cryptopro-install': ('cryptopro', PREPARATION_ACTIONS['cryptopro']),
    'app-update': ('app-update', 'Обновить программу подготовки к ГИА'),
    'reboot': ('reboot', 'Запросить перезагрузку'),
}
RECOVERY_BACKUP_ACTIONS = {'create': 'Создать системную копию', 'restore': 'Восстановить системную копию',
                           'delete': 'Удалить системную копию', 'delete-all': 'Удалить все системные копии'}
RECOVERY_LABELS = {**PREPARATION_STEP_LABELS, **dict(RECOVERY_ADMIN_ACTIONS.values()),
                   **{f'backup-{key}': label for key, label in RECOVERY_BACKUP_ACTIONS.items()},
                   'restore-desktop': 'Восстановить рабочий стол', 'restore-configs': 'Восстановить конфигурацию ГИА',
                   'delete-desktop-backups': 'Удалить все копии рабочего стола',
                   'delete-configs-backups': 'Удалить все копии конфигураций ГИА',
                   'participant-template': 'Сохранить эталон Examen', 'participant-prepare': 'Подготовить ПК к участнику',
                   'participant-restore': 'Восстановить профиль участника', 'participant-export': 'Выгрузить копию участника',
                   'participant-delete-all': 'Удалить все копии участников',
                   'scanner-settings': 'Открыть настройку сканера', 'printer-settings': 'Открыть настройки принтера'}
PREPARATION_CHOICES = {None: 'Спросить', True: 'Да', False: 'Нет'}
SOFTWARE_REPORT = 'DNO_GIA_SOFTWARE '
PREPARATION_PROGRESS = 'DNO_GIA_PROGRESS '
CRYPTO_ARCHIVE_RETRY = 5
CRYPTO_ARCHIVE_ERROR = 'Ошибка получения архива КриптоПро:'
STREAM_ADMIN_ACTIONS = {'prepare', 'network-final', 'network-restore', 'sync-clock', 'kernel-install', 'install', 'reboot',
                        'app-update', 'auto-printer', 'test-print', 'set-clock', 'station-install', 'cryptopro-install'}


def targeted_preparation_actions(mode, level):
    if mode not in EXAM_MODES or level not in EXAM_CHOICES:
        raise ValueError('Неизвестный вариант подготовки к экзамену.')
    selected = [name for name, _ in PREPARATION_GROUPS[0][1]]
    if level != '11':
        selected.append('station-written-gia9' if mode == 'written' else 'station-koge')
    if level != '9':
        selected.append('station-gia11')
    if mode == 'computer':
        selected.extend(name for grade, name in (('9', 'software-gia9'), ('11', 'software-gia11'))
                        if level in (grade, 'both'))
    selected += ['cryptopro', 'shortcuts-stations']
    if mode == 'computer':
        selected.extend(('shortcuts-ides', 'shortcuts-extra'))
    return selected


def read_manual_profile(path, *, with_password=False):
    profile = preparation_profile.read(path)
    return (set(profile.actions), profile.password_hash) if with_password else set(profile.actions)


def write_manual_profile(path, actions, password_hash=None):
    preparation_profile.write(path, preparation_profile.Profile(tuple(actions), password_hash=password_hash))


def preparation_user(target):
    if target is not None and not isinstance(target, str):
        raise ValueError('Имя пользователя должно быть строкой.')
    target = target or os.environ.get('SUDO_USER')
    if not target and os.environ.get('PKEXEC_UID', '').isdigit():
        target = pwd.getpwuid(int(os.environ['PKEXEC_UID'])).pw_name
    return None if target == 'root' else target


def run_preparation(request):
    source = request.get('offline_bundle')
    if source is None:
        return prepare_steps(request)
    policy = request.get('offline_policy', 'use_verified')
    if (not isinstance(source, str) or not Path(source).is_absolute() or policy not in install_bundle.POLICIES):
        raise ValueError('Укажите путь и допустимую политику комплекта.')
    url = request.get('cryptopro_installer_url')
    if url is not None:
        cryptopro_license.installer_url(url)
    with install_bundle.stage_bundle(source, crypto_fallback=bool(url and 'cryptopro' in request.get('steps', ()))) as bundle:
        return prepare_steps(request, bundle=bundle, offline_policy=policy)


def prepare_steps(request, bundle=None, offline_policy='use_verified'):
    selected = request.get('steps')
    if not isinstance(selected, list) or not selected or any(not isinstance(step, str) or step not in PREPARATION_STEP_LABELS
                                                            for step in selected):
        raise ValueError('Выберите действия подготовки к ГИА.')
    exam_scope = request.get('exam_scope')
    ordered = PREPARATION_ACTIONS
    if exam_scope is not None:
        if not isinstance(exam_scope, str) or '-' not in exam_scope:
            raise ValueError('Неизвестная область подготовки к экзамену.')
        ordered = targeted_preparation_actions(*exam_scope.split('-', 1))
    if not set(selected).issubset(ordered):
        raise ValueError('Список действий не соответствует выбранному режиму подготовки.')
    replace_yandex = request.get('replace_yandex', False)
    if type(replace_yandex) is not bool:
        raise ValueError('Укажите, разрешена ли замена пакета Яндекс Браузера.')
    autologin = None
    if 'autologin' in selected:
        autologin = setup_actions.validate_autologin_user(request.get('autologin_user'),
                                                        create_examen='exam-user' in selected)
    target = preparation_user(request.get('user'))
    recreate_examen = request.get('recreate_examen', False)
    if type(recreate_examen) is not bool or (recreate_examen and 'exam-user' not in selected):
        raise ValueError('Некорректный выбор действия для Examen.')
    exam_password = request.get('examen_password_hash')
    if exam_password is not None and not setup_actions.valid_exam_password_hash(exam_password):
        raise ValueError('Профиль содержит некорректный хеш пароля Examen.')
    crypto_installer = request.get('cryptopro_installer_url')
    crypto_archive = request.get('cryptopro_installer_path')
    embedded_crypto = str(bundle.crypto_path) if bundle and bundle.crypto_path and not crypto_archive else None
    if crypto_installer is not None:
        crypto_installer = cryptopro_license.installer_url(crypto_installer)
    if crypto_archive is not None and (crypto_installer or not isinstance(crypto_archive, str)
                                       or not Path(crypto_archive).is_absolute() or '\0' in crypto_archive):
        raise ValueError('Укажите один источник архива КриптоПро.')
    plan = [(step, PREPARATION_STEP_LABELS[step]) for step in ordered if step in selected]
    first = 'sync-time' if request.get('full_preparation') is True else 'exam-user'
    plan.sort(key=lambda item: (item[0] == 'network-disable', item[0] != first, item[0] != 'exam-user'))
    with_backup = request.get('system_backup', True)
    if type(with_backup) is not bool:
        raise ValueError('Укажите, нужно ли создавать системную копию.')
    total = len(plan) + 1
    defer_network = request.get('defer_network') is True and plan[-1][0] == 'network-disable'
    if defer_network:
        plan.pop()
    stop_input = sys.stdin.fileno() if request.get('allow_stop') is True else None
    console_mode = request.get('console') is True
    copy_id = None

    def report(completed, task, scale=1):
        if console_mode:
            print(f'[{completed * 100 // (total * scale):3d}%] {task}'.rstrip(), flush=True)
        else:
            print(PREPARATION_PROGRESS + json.dumps([completed, total * scale, task], ensure_ascii=False), flush=True)

    if with_backup:
        report(0, 'Создание системной резервной копии')
        try:
            with recovery.track('backup-create', target) as entry:
                if btrfs_backups.mount_row('/')['fstype'] == 'ext4':
                    with printers.locked():
                        estimate = ext4_backups.estimate()
                        print(ext4_backups.estimate_message(estimate), flush=True)
                        if estimate['large']:
                            print('Для такого объёма рекомендуется хранить одну копию.', flush=True)
                        report(0, 'Создание и проверка файлового архива ext4')
                        copy_id = ext4_backups.create(request.get('keep_one_backup') is True)
                else:
                    report(0, 'Создание снимков Btrfs для / и /home')
                    copy_id = btrfs_backups.create_before_preparation()
                entry['snapshot'] = copy_id
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            print(f'Подготовка остановлена до первого действия. Не удалось создать резервную копию: {error}', flush=True)
            return 1
        print(f'Создана резервная копия {copy_id}.', flush=True)
    else:
        print('Системная резервная копия пропущена по выбранным настройкам.', flush=True)
    errors = []
    warnings = []
    crypto_archive_failed = False
    failed_downloads = set()
    software_status = {}
    other_status = 0
    step_count = total - 1
    for index, (step, title) in enumerate(plan, start=1):
        if stop_input is not None and select.select([stop_input], [], [], 0)[0]:
            command = os.read(stop_input, 1024)
            if command == b'STOP\n':
                report(index, '')
                print('Подготовка остановлена по запросу пользователя. Оставшиеся действия пропущены.', flush=True)
                return 130
            if not command:
                stop_input = None
        report(index, title)
        if not console_mode:
            print(f'[{index}/{step_count}] {title}', flush=True)
        with recovery.track(step, target, copy_id) as entry:
            try:
                if step == 'exam-user':
                    setup_actions.prepare_exam_user(exam_password, recreate=recreate_examen)
                    target = setup_actions.EXAM_USER
                    status = 0
                elif step == 'autologin':
                    setup_actions.configure_autologin(autologin)
                    status = 0
                elif step in SOFTWARE_ACTIONS:
                    status = exam_software.run(SOFTWARE_ACTIONS[step], apply=True, replace_yandex=replace_yandex,
                                               failures=failed_downloads, bundle=bundle, offline_policy=offline_policy)
                elif bundle and step in install_bundle.STATIONS:
                    versions = {row['package']: row['version'] for row in station_versions.reference(False)}
                    needs = [exam_software.Requirement(name, versions[name], exact=True) for name in install_bundle.STATIONS[step]]
                    status = exam_software.run('all', apply=True, failures=failed_downloads, bundle=bundle,
                                               offline_policy=offline_policy, needs=needs)
                elif bundle and step == 'system-update' and diagnostics.attempt(diagnostics.internet)[0] is not True:
                    print('Обновление системы пропущено в автономном режиме.', flush=True)
                    status = 2
                elif step in setup_actions.SETTINGS:
                    setup_actions.change_setting(step, user=target)
                    status = 0
                elif step == 'network-disable':
                    setup_actions.restrict_network(user=target)
                    status = 0
                elif step == 'sync-time':
                    status = setup_actions.synchronize_time()
                elif step == 'refind':
                    setup_actions.configure_refind()
                    status = 0
                elif step == 'cryptopro' and (crypto_installer or crypto_archive or embedded_crypto):
                    def crypto_progress(stage, task):
                        report(index * 4 + stage, task, 4)

                    install = console.install_crypto_with_retry if console_mode and sys.stdin.isatty() else cryptopro_license.install_bundle
                    if embedded_crypto and crypto_installer:
                        status = cryptopro_license.install_preferred(crypto_progress, embedded_crypto, crypto_installer, install)
                    else:
                        status = install(crypto_progress, path=crypto_archive or embedded_crypto, url=crypto_installer)
                else:
                    user_args = ['--user', target] if target else []
                    scope_args = ['--exam-scope', exam_scope] if exam_scope and step in (
                        'shortcuts-stations', 'shortcuts-ides', 'gia-configs') else []
                    status = subprocess.run(['/bin/bash', str(CORE), '--step', step, *user_args, *scope_args],
                                            stdin=subprocess.DEVNULL).returncode
                    if step == 'cryptopro' and not status:
                        health = cryptopro_license.bundle_health()
                        count = len(health['packages'])
                        total_crypto = len(cryptopro_license.RPM_PACKAGES)
                        if count != total_crypto or health['damaged'] or not cryptopro_license.query():
                            print(f'КриптоПро: {count}/{total_crypto} пакетов в нужных версиях, '
                                  'комплект или активация не подтверждены. Загрузите экзаменационный архив.', flush=True)
                            status = 2
            except cryptopro_license.ArchiveSourceError as error:
                entry['status'] = 'warning'
                print(f'{CRYPTO_ARCHIVE_ERROR} {error}', flush=True)
                if console_mode:
                    status = 2
                else:
                    crypto_archive_failed = True
                    status = 0
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                prefix = 'Ошибка КриптоПро' if step == 'cryptopro' else 'Ошибка'
                print(f'{prefix}: {error}', flush=True)
                status = 1
            if status and entry['status'] == 'started':
                entry['status'] = 'warning' if status == 2 or (step == 'sync-time' and status == setup_actions.TIME_OFFLINE) else 'error'
        if step == 'exam-user' and status:
            print('Подготовка остановлена. Настройки для другого пользователя не применялись.', flush=True)
            return 3
        if status == 2 or (step == 'sync-time' and status == setup_actions.TIME_OFFLINE):
            warnings.append(title)
            if step not in SOFTWARE_ACTIONS and not other_status:
                other_status = 2
        elif status:
            errors.append(title)
            if step not in SOFTWARE_ACTIONS:
                other_status = 1
        if step in SOFTWARE_ACTIONS:
            software_status[step] = status
    if software_status and not console_mode:
        print(SOFTWARE_REPORT + json.dumps([software_status, other_status]), flush=True)
    if defer_network:
        report(total - 1, '')
        print('Ограничения сети будут применены после проверки готовности.', flush=True)
    else:
        report(total, '')
    if warnings:
        print('Выполнено с предупреждениями: ' + ', '.join(warnings), flush=True)
    if errors:
        print('Требуют повторного запуска: ' + ', '.join(errors), flush=True)
        return 1
    return 2 if warnings else CRYPTO_ARCHIVE_RETRY if crypto_archive_failed else 0


def system_backup_request(request):
    if request['action'] == 'restore-results':
        result = {'participant': participants.job_status()}
        if not request.get('participant_only') and btrfs_backups.mount_row('/')['fstype'] == 'btrfs':
            try:
                result['system'] = btrfs_backups.execute({'action': 'restore-result'})
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                result['system_error'] = str(error)
        return result
    kind = btrfs_backups.mount_row('/')['fstype']
    if request['action'] == 'system-backup-plan':
        try:
            if kind == 'ext4':
                return {'kind': kind, **ext4_backups.estimate()}
            if kind == 'btrfs':
                btrfs_backups.check_backup_plan()
                return {'kind': kind, 'fits': True}
            raise RuntimeError(f'Системная копия для файловой системы {kind} недоступна.')
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            return {'kind': kind, 'fits': False, 'problem': str(error)}
    backend = ext4_backups if kind == 'ext4' else btrfs_backups
    if request['action'] in RECOVERY_BACKUP_ACTIONS:
        return recovery.perform('backup-' + request['action'], lambda: backend.execute(request))
    return backend.execute(request)


def administrative(action, payload):
    if os.geteuid() != 0:
        raise RuntimeError('Для этой операции требуются права администратора.')
    if action in RECOVERY_ADMIN_ACTIONS:
        key, _ = RECOVERY_ADMIN_ACTIONS[action]
        return recovery.perform(key, lambda: run_administrative(action, payload))
    return run_administrative(action, payload)


def run_administrative(action, payload):
    if action == 'launch-check':
        return 0
    if action == 'discover':
        print(printers.discovery_json(privileged=True))
    elif action == 'install':
        request = json.loads(payload)
        queue = printers.install(printers.Device(**request['device']), request['default'] is True)
        if request.get('test_page') is True:
            print(printers.test_page(queue), flush=True)
    elif action == 'test-print':
        print(printers.test_page(payload), flush=True)
    elif action == 'auto-printer':
        return console.configure_printer()
    elif action == 'reboot':
        with printers.locked():
            printers.checked('systemctl', 'reboot')
    elif action in {'software-plan', 'software-install'}:
        if action == 'software-plan':
            return exam_software.run(payload)
        key = 'software-gia9' if payload == 'koge' else 'software-gia11'
        return recovery.perform(key, lambda: exam_software.run(payload, apply=True))
    elif action == 'backups':
        print(json.dumps(system_backup_request(json.loads(payload)), ensure_ascii=False))
    elif action == 'backup-session':
        return serve_backup_session()
    elif action == 'recovery':
        print(json.dumps(recovery_request(json.loads(payload)), ensure_ascii=False))
    elif action == 'participants':
        print(json.dumps(participant_request(json.loads(payload)), ensure_ascii=False))
    elif action == 'network-restore':
        setup_actions.restore_network()
    elif action == 'network-final':
        request = json.loads(payload)
        user = preparation_user(request.get('user'))
        if request.get('until'):
            setup_actions.timed_network(request['until'], user)
        else:
            setup_actions.restrict_network(user=user)
    elif action == 'sync-clock':
        return setup_actions.synchronize_time()
    elif action == 'set-clock':
        return setup_actions.set_local_time(payload)
    elif action == 'kernel-install':
        return setup_actions.install_kernel(payload)
    elif action == 'station-install':
        package, _, version = payload.partition('/')
        return station_versions.install_station(package, version)
    elif action == 'cryptopro-install':
        def report(stage, task):
            print(PREPARATION_PROGRESS + json.dumps([stage, 4, task], ensure_ascii=False), flush=True)

        try:
            source = cryptopro_license.installer_source(payload)
            return cryptopro_license.install_bundle(report, path=source.get('cryptopro_installer_path'),
                                                    url=source.get('cryptopro_installer_url'))
        except cryptopro_license.ArchiveSourceError as error:
            print(f'{CRYPTO_ARCHIVE_ERROR} {error}', flush=True)
            return CRYPTO_ARCHIVE_RETRY
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            print(f'Ошибка КриптоПро: {error}', flush=True)
            return 1
    elif action == 'prepare':
        return run_preparation(json.loads(payload))
    elif action == 'prepare-piped':
        # Read the request without prefetching the STOP command.
        with os.fdopen(os.dup(sys.stdin.fileno()), 'rb', buffering=0) as stream:
            line = stream.readline(65537)
        if len(line) > 65536 or not line.endswith(b'\n'):
            raise ValueError('Не удалось прочитать параметры подготовки.')
        return run_preparation(json.loads(line))
    elif action == 'app-update':
        with printers.locked():
            return release_updates.install(APP_VERSION, payload)
    return 0


def recovery_request(request):
    action = request['action']
    if action == 'recovery-list':
        return recovery.list_actions()
    if action == 'recovery-undo':
        key = request.get('id')
        if key is not None and (not isinstance(key, str) or not recovery.ID.fullmatch(key)):
            raise ValueError('Неизвестный идентификатор действия.')
        if key is None and request.get('all') is not True:
            raise ValueError('Выберите действие для отмены.')
        return recovery.undo(entry_id=key)
    if action in {'recovery-user-backup', 'recovery-user-delete-backups'}:
        user = preparation_user(request['user'])
        kind = request['kind']
        if kind not in {'desktop', 'configs'}:
            raise ValueError('Неизвестный вид резервной копии.')
        operation = 'restore-' + kind
        config = request.get('config')
        if config is not None and (not isinstance(config, str) or not Path(config).is_absolute() or '\0' in config):
            raise ValueError('Некорректный путь к пользовательским настройкам.')
        if action == 'recovery-user-delete-backups':
            return recovery.perform(f'delete-{kind}-backups', lambda: recovery.user_command(
                user, 'delete-backups', kind, request['ids'], config=config), user=user, config=config)
        return recovery.perform(operation, lambda: recovery.user_command(
            user, 'restore-backup', operation, [request['stamp'], request.get('program', '')], config=config),
                                user=user, config=config)
    if action == 'recovery-external' and request.get('operation') in {'printer-settings', 'scanner-settings'}:
        recovery.perform(request['operation'], lambda: None)
        return None
    raise ValueError('Неизвестная операция восстановления.')


def participant_request(request):
    action = request['action']
    if action == 'participant-list':
        return participants.state()
    if action == 'participant-start':
        return participants.schedule(request['operation'], request.get('id'))
    if action == 'participant-export':
        participants.export(request['id'], request['path'])
        return None
    if action == 'participant-delete-all':
        return recovery.perform('participant-delete-all', lambda: participants.delete_all(request['ids']))
    raise ValueError('Неизвестная операция с профилем участника.')


def admin_command(kind, *args):
    if kind == 'core':
        direct = ['/bin/bash', str(CORE), *args]
    else:
        direct = ['/usr/bin/python3', '-Es', str(HERE / 'gia_gui.py'), '--admin', *args]
    if os.geteuid() == 0:
        return direct, os.environ.copy()
    if HERE == SYSTEM_INSTALL and (HERE / 'gia-admin').is_file() and shutil.which('pkexec'):
        return ['/usr/bin/pkexec', str(HERE / 'gia-admin'), kind, *args], os.environ.copy()
    env = dict(os.environ, SUDO_ASKPASS=str(HERE / 'gia_askpass.sh'))
    return ['/usr/bin/sudo', '-A', '--', *direct], env


def send_preparation_stop(process):
    try:
        process.stdin.write('STOP\n')
        process.stdin.flush()
    except (BrokenPipeError, ValueError):
        pass


def stream_admin_process(args, env, preparation, on_line, on_start, preparation_payload=None):
    with subprocess.Popen(args, env=env, stdin=subprocess.PIPE if preparation else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                          errors='replace') as process:
        if preparation:
            if preparation_payload is not None:
                try:
                    process.stdin.write(preparation_payload + '\n')
                    process.stdin.flush()
                except BrokenPipeError:
                    pass
            on_start(lambda: send_preparation_stop(process))
        for line in process.stdout:
            on_line(line)
        return process.wait()


def serve_backup_session():
    requests = queue.Queue()

    def receive():
        stop = None
        for line in sys.stdin:
            if line == 'STOP\n':
                if stop is not None:
                    stop.set()
                continue
            stop = threading.Event()
            requests.put((line, stop))
        if stop is not None:
            stop.set()
        requests.put((None, None))

    def reply(response):
        print(json.dumps(response, ensure_ascii=True), flush=True)

    def stream(request, stop):
        action = request['operation']
        if not isinstance(action, str) or action not in STREAM_ADMIN_ACTIONS:
            raise ValueError('Неизвестная административная операция.')
        payload = request.get('payload', '')
        if not isinstance(payload, str):
            raise ValueError('Неверные параметры административной операции.')
        preparation = action == 'prepare'
        args, env = admin_command('app', *(['prepare-piped'] if preparation else [action, payload]))
        watcher = None

        def watch(cancel):
            nonlocal watcher

            def run():
                stop.wait()
                cancel()

            watcher = threading.Thread(target=run, daemon=True)
            watcher.start()

        try:
            return stream_admin_process(args, env, preparation, lambda line: reply({'line': line}), watch,
                                        payload if preparation else None)
        finally:
            if watcher:
                stop.set()
                watcher.join()

    print('GIA_BACKUP_SESSION_1', flush=True)
    threading.Thread(target=receive, daemon=True).start()
    while True:
        line, stop = requests.get()
        if line is None:
            break
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError('Неверный формат административного запроса.')
            if request.get('action') == 'stream':
                result = stream(request, stop)
            elif request == {'action': 'discover'}:
                result = json.loads(printers.discovery_json(privileged=True))
            elif request == {'action': 'host-state'}:
                result = setup_actions.host_state()
            elif request == {'action': 'cryptopro-status'}:
                result = cryptopro_license.status()
                result['packages'] = cryptopro_license.installed_packages()
            elif request == {'action': 'cryptopro-verify'}:
                result = dict(cryptopro_license.bundle_health(), active=bool(cryptopro_license.query()))
            elif request.get('action') == 'autologin-users':
                result = setup_actions.autologin_users(create_examen=request.get('create_examen') is True)
            elif request == {'action': 'kernel-versions'}:
                result = setup_actions.kernel_versions()
            elif request == {'action': 'reboot'}:
                result = administrative('reboot', '')
            elif request.get('action') in {'recovery-list', 'recovery-undo', 'recovery-user-backup', 'recovery-user-delete-backups',
                                           'recovery-external'}:
                result = recovery_request(request)
            elif request.get('action') in {'participant-list', 'participant-start', 'participant-export', 'participant-delete-all'}:
                result = participant_request(request)
            else:
                result = system_backup_request(request)
            reply({'result': result})
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
            reply({'error': str(error)})
    return 0


class BackupSession:
    def __init__(self):
        self.process = None
        self.lock = threading.Lock()
        self.input_lock = threading.Lock()

    def authorize(self):
        args, env = admin_command('app', 'backup-session')
        self.process = subprocess.Popen(args, env=env, text=True, encoding='utf-8', stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE)
        return self.process.stdout.readline().strip() == 'GIA_BACKUP_SESSION_1'

    def request(self, request):
        return self.exchange(request)

    def stream(self, operation, payload, on_line, on_start):
        return self.exchange({'action': 'stream', 'operation': operation, 'payload': payload}, on_line,
                             on_start if operation == 'prepare' else None)

    def send(self, message):
        with self.input_lock:
            try:
                self.process.stdin.write(message)
                self.process.stdin.flush()
            except BrokenPipeError as error:
                raise RuntimeError('Сеанс администратора завершён. Откройте программу заново.') from error

    def exchange(self, request, on_line=None, on_start=None):
        with self.lock:
            self.send(json.dumps(request) + '\n')
            if on_start:
                on_start(lambda: self.send('STOP\n'))
            while True:
                response = self.process.stdout.readline()
                if not response:
                    raise RuntimeError('Сеанс администратора завершён. Откройте программу заново.')
                parsed = json.loads(response)
                if 'error' in parsed:
                    raise RuntimeError(parsed['error'])
                if on_line and 'line' in parsed:
                    on_line(parsed['line'])
                else:
                    return parsed['result']

    def close(self):
        if self.process is not None:
            self.process.stdin.close()
            self.process.stdout.close()
            self.process.wait()


def desktop_colors():
    settings = RawConfigParser(strict=False, delimiters=('=',))
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'kdeglobals'
    try:
        settings.read(config, encoding='utf-8')
        rgb = tuple(map(int, settings.get('Colors:Window', 'BackgroundNormal', fallback='').split(',')[:3]))
    except (OSError, ConfigError, ValueError):
        return LIGHT_COLORS
    if len(rgb) == 3 and (299 * rgb[0] + 587 * rgb[1] + 114 * rgb[2]) < 120_000:
        return DARK_COLORS
    return LIGHT_COLORS


def gui(target_user, backup_session=None):
    import tkinter as tk
    from tkinter import filedialog, font, messagebox, simpledialog, ttk

    colors = desktop_colors()
    environment_colors = {
        True: ('passed', 'Проверено', colors['good_fill'], colors['good'], colors['good_selected']),
        False: ('failed', 'Ошибка проверки', colors['bad_fill'], colors['bad'], colors['bad_selected']),
        ide_checks.NEEDS_FIRST_RUN: ('first-run', 'Нужен первый запуск', colors['warning_fill'], colors['warning'],
                                    colors['warning_selected']),
    }

    def make_icons(root):
        paths = {
            'scan': (((2, 7), (5, 12), (14, 12), (14, 15), (2, 15), (2, 7)),
                     ((2, 7), (10, 2), (14, 7), (6, 11)), ((5, 13), (7, 13))),
            'home': (((2, 8), (8, 2), (14, 8)), ((4, 7), (4, 14), (12, 14), (12, 7)), ((7, 14), (7, 10), (9, 10), (9, 14))),
            'manual': (((2, 4), (14, 4)), ((2, 8), (14, 8)), ((2, 12), (14, 12)),
                       ((5, 2), (5, 6)), ((11, 6), (11, 10)), ((7, 10), (7, 14))),
            'print': (((4, 6), (4, 2), (12, 2), (12, 6)), ((4, 11), (2, 11), (2, 6), (14, 6), (14, 11), (12, 11)),
                      ((4, 9), (12, 9), (12, 14), (4, 14), (4, 9))),
            'backup': (((2, 3), (14, 3), (14, 6), (2, 6), (2, 3)), ((3, 6), (3, 14), (13, 14), (13, 6)), ((6, 9), (10, 9))),
            'crypto': (((3, 8), (13, 8), (13, 15), (3, 15), (3, 8)),
                       ((5, 8), (5, 5), (7, 3), (9, 3), (11, 5), (11, 8)), ((8, 11), (8, 12))),
            'log': (((4, 2), (10, 2), (13, 5), (13, 14), (4, 14), (4, 2)), ((6, 8), (11, 8)), ((6, 11), (11, 11))),
            'play': (((5, 2), (13, 8), (5, 14), (5, 2)),),
            'chevron': (((4, 6), (8, 10), (12, 6)), ((4, 7), (8, 11), (12, 7))),
        }
        images = {}
        for name, contours in paths.items():
            if name in ('play', 'chevron'):
                variants = (('white', '#ffffff'), ('disabled', colors['disabled']))
            else:
                variants = ((False, colors['muted']), (True, colors['accent_text']))
            for active, tint in variants:
                image = tk.PhotoImage(master=root, width=17, height=17)
                for contour in contours:
                    for (x1, y1), (x2, y2) in zip(contour, contour[1:]):
                        length = max(abs(x2 - x1), abs(y2 - y1), 1)
                        for step in range(length + 1):
                            x = round(x1 + (x2 - x1) * step / length)
                            y = round(y1 + (y2 - y1) * step / length)
                            image.put(tint, (x, y))
                images[name, active] = image
        return images

    def configure_theme(root):
        c = colors
        root.configure(background=c['bg'])
        root.option_add('*TCombobox*Listbox.background', c['field'])
        root.option_add('*TCombobox*Listbox.foreground', c['text'])
        root.option_add('*TCombobox*Listbox.selectBackground', c['selected'])
        theme = ttk.Style()
        theme.theme_use('clam')
        surfaces = []

        def rounded(fill, outline, radius, *, edges='both', divider=None):
            # Tk tiles the image centre. A broad solid centre avoids per-pixel X11 copies.
            side = radius * 2 + 38
            image = tk.PhotoImage(master=root, width=side, height=side)
            left = edges != 'right'
            right = edges != 'left'
            for y in range(side):
                pixels = []
                start = None
                for x in range(side):
                    dx = max(radius - x if left else 0, x - side + radius + 1 if right else 0, 0)
                    dy = max(radius - y, y - side + radius + 1, 0)
                    if dx * dx + dy * dy <= radius * radius:
                        edge = ((left and x == 0) or (right and x == side - 1) or y in (0, side - 1)
                                or dx * dx + dy * dy > (radius - 1) ** 2)
                        if start is None:
                            start = x
                        pixel = outline if edge else fill
                        pixels.append(divider if divider and x == 0 else pixel)
                image.put('{' + ' '.join(pixels) + '}', (start, y))
            surfaces.append(image)
            return image

        def surface(style, fill, outline, radius, *states, edges='both', divider=None):
            element = f'Dno.{style}.surface'
            image = rounded(fill, outline, radius, edges=edges, divider=divider)
            variants = [(state, rounded(primary, border, radius, edges=edges,
                                        divider=border if divider and state == 'disabled' else divider))
                        for state, primary, border in states]
            size = (radius + 1) * 2
            theme.element_create(element, 'image', image, *variants, border=radius + 1,
                                 padding=0, width=size, height=size, sticky='nsew')
            return element

        def button(style, fill, rim, foreground, hover, padding=(12, 7), *,
                   edges='both', divider=None, background=None, **options):
            element = surface(style, fill, rim, 7, ('disabled', c['field'], c['border']),
                              ('pressed', hover, c['accent']), ('active focus', hover, c['accent']),
                              ('active', hover, rim), ('focus', fill, c['accent']), edges=edges, divider=divider)
            widget = 'Menubutton' if style.endswith('.TMenubutton') else 'Button'
            theme.layout(style, [(element, {'sticky': 'nsew', 'children': [
                (f'{widget}.padding', {'sticky': 'nsew', 'children': [(f'{widget}.label', {'sticky': 'nsew'})]})
            ]})])
            # The transparent corners expose the widget window, not its parent.
            canvas = background or c['bg']
            theme.configure(style, background=canvas, foreground=foreground, padding=padding, **options)
            theme.map(style, foreground=[('disabled', c['disabled'])],
                      background=[('disabled', canvas), ('pressed', canvas), ('active', canvas), ('focus', canvas)])

        theme.configure('.', background=c['bg'], foreground=c['text'], bordercolor=c['border'],
                        lightcolor=c['border'], darkcolor=c['border'], focuscolor=c['accent'],
                        font=('sans-serif', 10))
        theme.configure('TFrame', background=c['bg'])
        theme.configure('Nav.TFrame', background=c['nav'])
        theme.configure('Panel.TFrame', background=c['panel'])
        theme.configure('Divider.TFrame', background=c['border'])
        card = surface('Card', c['panel'], c['border'], 11)
        theme.layout('Card.TFrame', [(card, {'sticky': 'nsew'})])
        theme.configure('Card.TFrame', background=c['bg'])
        theme.configure('Footer.TFrame', background=c['nav'])
        theme.configure('Footer.TLabel', background=c['nav'], foreground=c['muted'])
        theme.configure('TLabel', background=c['bg'], foreground=c['text'])
        theme.configure('Title.TLabel', font=('sans-serif', 21, 'bold'))
        theme.configure('NavBrand.TLabel', background=c['nav'], foreground=c['text'], font=('sans-serif', 15, 'bold'))
        theme.configure('NavCity.TLabel', background=c['nav'], foreground=c['muted'], font=('sans-serif', 9))
        theme.configure('CompactTitle.TLabel', background=c['bg'], foreground=c['text'], font=('sans-serif', 15, 'bold'))
        theme.configure('Muted.TLabel', foreground=c['muted'])
        theme.configure('Card.TLabel', background=c['panel'])
        theme.configure('CardMuted.TLabel', background=c['panel'], foreground=c['muted'])
        theme.configure('CardGood.TLabel', background=c['panel'], foreground=c['good'])
        theme.configure('CardBad.TLabel', background=c['panel'], foreground=c['bad'])
        theme.configure('CardWarn.TLabel', background=c['panel'], foreground=c['warning'])
        theme.configure('CardTitle.TLabel', background=c['panel'], font=('sans-serif', 12, 'bold'))
        for state, fill, ink in (('ReadyGood', 'good_fill', 'good'), ('ReadyBad', 'bad_fill', 'bad'),
                                 ('ReadyPending', 'warning_fill', 'warning')):
            style = f'{state}.TLabel'
            element = surface(state, c[fill], c[fill], 6)
            theme.layout(style, [(element, {'sticky': 'nsew', 'children': [
                ('Label.padding', {'sticky': 'nsew', 'children': [('Label.label', {'sticky': 'w'})]})
            ]})])
            theme.configure(style, background=c['panel'], foreground=c[ink], padding=(6, 3), font=('sans-serif', 9, 'bold'))
        theme.configure('TCheckbutton', background=c['panel'], foreground=c['text'], indicatorcolor=c['field'])
        theme.map('TCheckbutton', foreground=[('disabled', c['disabled'])],
                  indicatorcolor=[('selected', c['accent']), ('disabled', c['field'])], background=[('active', c['panel'])])
        toggles = {}
        for name, fill, outline in (('off', c['field'], c['border']), ('on', c['green'], c['green']),
                                    ('disabled', c['nav'], c['border'])):
            icon = tk.PhotoImage(master=root, width=15, height=15)
            icon.put(outline, to=(0, 1, 15, 14))
            icon.put(outline, to=(1, 0, 14, 15))
            icon.put(fill, to=(1, 1, 14, 14))
            if name == 'on':
                for x, y in ((3, 7), (4, 8), (5, 9), (6, 8), (7, 7), (8, 6), (9, 5), (10, 4)):
                    icon.put('#ffffff', to=(x, y, x + 1, y + 2))
            toggles[name] = icon
        root.check_icons = toggles
        theme.element_create('GIA.Check.indicator', 'image', toggles['off'], ('disabled', toggles['disabled']),
                             ('selected', toggles['on']), width=19, sticky='w')
        theme.layout('TCheckbutton', [('Checkbutton.padding', {'sticky': 'nswe', 'children': [
            ('GIA.Check.indicator', {'side': 'left', 'sticky': 'w'}),
            ('Checkbutton.focus', {'side': 'left', 'sticky': 'w', 'children': [('Checkbutton.label', {'sticky': 'nswe'})]})]})])
        button('TButton', c['panel'], c['border'], c['text'], c['hover'])
        button('Tool.TButton', c['panel'], c['border'], c['text'], c['hover'], (8, 7))
        button('Action.TButton', c['selected'], c['selected'], c['accent_text'], c['hover'], font=('sans-serif', 10, 'bold'))
        button('Panel.TButton', c['panel'], c['border'], c['text'], c['hover'], background=c['panel'])
        button('PanelAction.TButton', c['selected'], c['selected'], c['accent_text'], c['hover'],
               background=c['panel'], font=('sans-serif', 10, 'bold'))
        button('NetworkOff.TButton', c['red'], c['red'], '#ffffff', c['red_hover'], background=c['panel'])
        button('NetworkOn.TButton', c['green'], c['green'], '#ffffff', c['green_hover'], background=c['panel'])
        button('Footer.TButton', c['panel'], c['border'], c['text'], c['hover'], background=c['nav'])
        button('Warn.TButton', c['panel'], c['border'], c['text'], c['warning_fill'])
        button('Danger.TButton', c['bad_fill'], c['bad_fill'], c['bad'], c['hover'])
        button('NavDanger.TButton', c['bad_fill'], c['bad_fill'], c['bad'], c['hover'], background=c['nav'])
        button('Prepare.TButton', c['green'], c['green'], '#ffffff', c['green_hover'], (14, 10),
               edges='left', font=('sans-serif', 10, 'bold'))
        button('Prepare.TMenubutton', c['green'], c['green'], '#ffffff', c['green_hover'], (8, 10),
               edges='right', divider=c['green_divider'])
        button('Nav.TButton', c['nav'], c['nav'], c['muted'], c['hover'], (8, 8), background=c['nav'], anchor='w')
        button('NavIcon.TButton', c['nav'], c['nav'], c['muted'], c['hover'], (8, 8), background=c['nav'], anchor='center')
        button('NavActive.TButton', c['selected'], c['selected'], c['accent_text'], c['hover'], (8, 8),
               background=c['nav'], anchor='w')
        root.dno_surfaces = surfaces
        root.dno_icons = make_icons(root)
        theme.configure('Treeview', background=c['field'], fieldbackground=c['field'], foreground=c['text'], rowheight=28)
        theme.configure('Treeview.Heading', background=c['nav'], foreground=c['muted'], relief='flat', padding=(6, 5))
        theme.map('Treeview', background=[('selected', c['selected'])], foreground=[('selected', c['text'])])
        theme.map('Treeview.Heading', background=[('active', c['selected'])])
        theme.configure('TCombobox', fieldbackground=c['field'], background=c['panel'], arrowcolor=c['muted'])
        theme.map('TCombobox', fieldbackground=[('readonly', c['field'])], foreground=[('readonly', c['text'])])
        theme.configure('Vertical.TScrollbar', background=c['border'], troughcolor=c['field'], arrowcolor=c['muted'],
                        gripcount=0, arrowsize=10)
        theme.map('Vertical.TScrollbar', background=[('active', c['selected']), ('!active', c['border'])])
        theme.configure('Horizontal.TScrollbar', background=c['border'], troughcolor=c['field'], arrowcolor=c['muted'],
                        gripcount=0, arrowsize=12)
        theme.map('Horizontal.TScrollbar', background=[('active', c['selected'])])
        theme.configure('Horizontal.TProgressbar', background=c['green'], troughcolor=c['field'], thickness=5)
        for state, fill in (('Good', c['green']), ('Warning', c['disk_warning']), ('Critical', c['red'])):
            theme.configure(f'Disk{state}.Horizontal.TProgressbar', background=fill, troughcolor=c['border'],
                            lightcolor=fill, darkcolor=fill, bordercolor=c['border'], thickness=7)
        theme.configure('Nav.TNotebook', borderwidth=0, padding=0,
                        lightcolor=c['bg'], darkcolor=c['bg'], bordercolor=c['bg'])
        theme.layout('Nav.TNotebook.Tab', [])
        theme.configure('TNotebook', background=c['bg'], borderwidth=0)
        theme.configure('TNotebook.Tab', background=c['nav'], foreground=c['muted'], padding=(11, 7))
        theme.map('TNotebook.Tab', background=[('selected', c['panel'])], foreground=[('selected', c['text'])])

    import license_dialog

    class App:
        def __init__(self, root):
            self.root = root
            self.events = queue.Queue()
            self.events_lock = threading.Lock()
            self.busy = False
            self.preparing = False
            self.preparation_cancel = None
            self.preparation_lock = threading.Lock()
            self.completed_percent = 0
            self.stop_requested = False
            self.preparation_started = None
            self.preparation_timer = None
            self.scanner_process = None
            self.peripherals_dialog = None
            self.network_deadline = None
            self.pending_network = None
            self.finalizing_network = False
            self.waiting_for_internet = False
            self.applying_network = False
            self.checking = False
            self.check_pending = False
            self.startup_update_checked = False
            self.license_state = {'installed': cryptopro_license.installed(), 'active': None, 'pending': False}
            self.crypto_installing = False
            self.update_check_running = False
            self.about_dialog = None
            self.update_feedback = tk.StringVar(root)
            self.closing = threading.Event()
            self.check_results = {}
            self.repo_issues = {}
            self.environment_results = {}
            self.environment_updates = {}
            self.environment_versions = {}
            self.opened_environments = {}
            self.testing_environment_names = set()
            self.available_environments = set()
            self.testing_environments = False
            self.environment_cancel = threading.Event()
            self.environment_dialog = None
            self.host_flags = {}
            self.satisfied_packages = None
            self.station_version_checks = {}
            self.devices = []
            self.backup_rows = []
            self.backup_status = ''
            self.backup_kind = None
            self.backup_problem = ''
            self.backup_audit = ''
            self.backups_requested = False
            self.file_backups = UserBackups()
            self.file_backup_tables = {}
            self.log_widgets = []
            config_home = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
            self.manual_profile_path = config_home / 'dno-gia' / 'manual-selection.json'
            self.exam_password = None
            self.profile_answers = {}
            self.profile_packages = {}
            self.profile_exam_scope = None
            self.profile_crypto_installer_url = None
            self.profile_autologin_user = None
            self.manual_answers = {}
            self.manual_autologin_user = None
            self.preparation_answers = {}
            self.full_run_profile = None
            self.confirming_drop = False
            self.preparation_settings = None
            self.state_dir = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'dno-gia'
            self.restore_notice_path = self.state_dir / 'restore-notices.json'
            try:
                notices = json.loads(self.restore_notice_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                notices = {}
            self.restore_notices = notices if isinstance(notices, dict) else {}
            self.environment_history_path = self.state_dir / 'ide-checks.json'
            history_error = ''
            try:
                self.environment_history = ide_checks.read_history(self.environment_history_path)
            except (OSError, ValueError) as error:
                history_error = f'Не удалось прочитать историю проверки сред: {error}'
                self.environment_history = {}
            self.logger, self.log_path = self.open_log()
            root.title(f'{APP_NAME} · версия {APP_VERSION}')
            width, height = root.winfo_screenwidth(), root.winfo_screenheight()
            root.geometry(f'{min(1140, width - 32)}x{min(700, height - 96)}')
            root.minsize(min(640, width - 24), min(445, height - 80))
            root.protocol('WM_DELETE_WINDOW', self.close)
            configure_theme(root)
            self.app_icon = tk.PhotoImage(master=root, file=str(ASSETS / 'dno-gia.png'))
            self.header_icon = tk.PhotoImage(master=root, file=str(ASSETS / 'dno-gia-header.png'))
            root.iconphoto(True, self.app_icon, self.header_icon)
            self.license_drop = license_dialog.enable_drop(root)
            if self.license_drop:
                license_dialog.target(root, self.drop_file)

            footer = ttk.Frame(root, padding=(12, 7), style='Footer.TFrame')
            footer.pack(side='bottom', fill='x')
            body = ttk.Frame(root)
            body.pack(fill='both', expand=True)
            navigation = ttk.Frame(body, padding=(12, 20), style='Nav.TFrame')
            navigation.pack(side='left', fill='y')
            ttk.Label(navigation, text=APP_AUTHOR, style='NavBrand.TLabel').pack(anchor='w', padx=8)
            ttk.Label(navigation, text='Москва', style='NavCity.TLabel').pack(anchor='w', padx=8, pady=(1, 14))
            ttk.Button(navigation, text='ⓘ', width=3, style='NavIcon.TButton', command=self.show_about).pack(
                side='bottom', anchor='w', pady=(8, 0))
            main = ttk.Frame(body, padding=(20, 18, 15, 10))
            main.pack(side='left', fill='both', expand=True)
            self.tabs = ttk.Notebook(main, style='Nav.TNotebook')
            self.tabs.pack(fill='both', expand=True)
            self.nav_buttons = {}
            self.nav_icons = {}
            for title, icon, build in (('Главная', 'home', self.build_prepare),
                                       ('Ручная настройка', 'manual', self.build_manual),
                                       ('Комплекты установки', 'backup', self.build_bundles),
                                       ('Принтеры', 'print', self.build_printers),
                                       ('Сканеры', 'scan', self.build_scanners),
                                       ('КриптоПро', 'crypto', self.build_cryptopro),
                                       ('Резервные копии', 'backup', self.build_backups),
                                       ('Восстановление', 'backup', self.build_recovery),
                                       ('Журнал', 'log', self.build_log)):
                page = ttk.Frame(self.tabs)
                build(page)
                button = ttk.Button(navigation, text=title, width=17, style='Nav.TButton', compound='left',
                                    image=root.dno_icons[icon, False],
                                    command=lambda page=page: self.tabs.select(page))
                button.pack(fill='x', pady=(0, 4))
                self.nav_buttons[str(page)] = button
                self.nav_icons[str(page)] = icon
            self.tabs.bind('<<NotebookTabChanged>>', self.highlight_section)
            self.highlight_section()
            self.status = tk.StringVar(value='Готово к работе')
            self.progress_percent = tk.StringVar()
            self.current_task = tk.StringVar()
            self.preparation_elapsed = tk.StringVar()
            status_label = ttk.Label(footer, textvariable=self.status, style='Footer.TLabel')
            status_label.pack(fill='x')
            task_label = ttk.Label(footer, textvariable=self.current_task, style='Footer.TLabel')
            progress_row = ttk.Frame(footer, style='Footer.TFrame')
            progress_row.pack(fill='x', pady=(4, 1))
            progress_row.columnconfigure(0, weight=1)
            self.progress = ttk.Progressbar(progress_row, mode='determinate')
            self.progress.grid(row=0, column=0, sticky='ew', padx=(0, 10))
            percent_label = ttk.Label(progress_row, textvariable=self.progress_percent, style='Footer.TLabel')
            percent_label.grid(row=0, column=1, padx=(0, 10))
            percent_label.grid_remove()
            self.stop_preparation = ttk.Button(progress_row, text='Остановить', command=self.request_preparation_stop,
                                               style='Footer.TButton')
            self.stop_preparation.grid(row=0, column=3)
            elapsed_label = ttk.Label(progress_row, textvariable=self.preparation_elapsed, style='Footer.TLabel')
            elapsed_label.grid(row=0, column=2, padx=(0, 10))
            elapsed_label.grid_remove()
            self.preparation_elapsed.trace_add('write', lambda *_: elapsed_label.grid())

            def show_task(*_):
                if self.current_task.get():
                    task_label.pack(fill='x', pady=(3, 0), before=progress_row)
                else:
                    task_label.pack_forget()

            def show_percent(*_):
                if self.progress_percent.get():
                    percent_label.grid()
                else:
                    percent_label.grid_remove()

            self.current_task.trace_add('write', show_task)
            self.progress_percent.trace_add('write', show_percent)

            def resize_footer(event):
                wrap = max(1, event.width - 24)
                status_label.configure(wraplength=wrap)
                task_label.configure(wraplength=wrap)

            footer.bind('<Configure>', resize_footer)

            nav_padding = 8

            def resize_navigation(event):
                nonlocal nav_padding
                if event.widget == root:
                    columns = 15 if event.width < 1030 else 17
                    for button in self.nav_buttons.values():
                        if int(button['width']) != columns:
                            button.configure(width=columns)
                    padding = 4 if event.height < 520 else 8
                    if padding != nav_padding:
                        nav_padding = padding
                        style = ttk.Style()
                        for name in ('Nav.TButton', 'NavActive.TButton', 'NavDanger.TButton', 'NavIcon.TButton'):
                            style.configure(name, padding=(8, padding))

            root.bind('<Configure>', resize_navigation)
            previous = self.log_tail()
            if previous:
                self.display_log(previous)
            if history_error:
                self.append(history_error)
            try:
                self.apply_profile(preparation_profile.read(self.manual_profile_path))
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as error:
                self.append(f'Не удалось загрузить сохранённый выбор ручной настройки: {error}')
            self.update_buttons()
            self.events_reader, self.events_writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
            root.createfilehandler(self.events_reader, tk.READABLE, self.dispatch_events)
            root.bind('<Destroy>', self.close_events, add='+')
            root.after_idle(self.check_readiness)
            root.after_idle(self.check_restore_outcomes)

        def open_crypto_installer(self):
            if self.busy or self.pending_network or self.testing_environments or self.finalizing_network:
                return
            source = self.request_crypto_installer()
            if source:
                self.install_crypto_archive(source.get('cryptopro_installer_url') or source['cryptopro_installer_path'])

        def drop_file(self, path):
            if Path(path).suffix.casefold() == '.json':
                self.root.after_idle(lambda: self.start_dropped_profile(Path(path)))
                return True
            if str(path).lower().endswith(('.gz', '.tgz')):
                self.root.after_idle(lambda: self.install_crypto_archive(path))
                return True
            return False

        def ask_topmost(self, title, note, *, accept_label='Запустить', alternate_label=None):
            dialog = tk.Toplevel(self.root)
            dialog.withdraw()
            dialog.title(title)
            dialog.transient(self.root)
            dialog.wm_attributes('-topmost', True)
            panel = ttk.Frame(dialog, padding=16)
            panel.pack(fill='both', expand=True)
            ttk.Label(panel, text=note, wraplength=430, justify='left').pack(anchor='w', pady=(0, 12))
            controls = ttk.Frame(panel)
            controls.pack(fill='x')
            answer = None

            def finish(value=None):
                nonlocal answer
                answer = value
                dialog.destroy()

            cancel = ttk.Button(controls, text='Отмена', command=finish)
            cancel.pack(side='right')
            if alternate_label:
                ttk.Button(controls, text=alternate_label, command=lambda: finish(False)).pack(side='right', padx=6)
            ttk.Button(controls, text=accept_label,
                       command=lambda: finish(True), style='Action.TButton').pack(side='right', padx=(0, 6))
            dialog.protocol('WM_DELETE_WINDOW', finish)
            dialog.bind('<Escape>', lambda _event: finish())
            previous_grab = self.root.grab_current()
            dialog.deiconify()
            dialog.wait_visibility()
            dialog.lift()
            dialog.grab_set()
            cancel.focus_force()
            self.root.wait_window(dialog)
            if previous_grab and previous_grab.winfo_exists():
                previous_grab.grab_set()
            return answer

        def start_dropped_profile(self, path, archive=None, *, offline_policy=None):
            if self.confirming_drop:
                return
            if self.busy or self.pending_network or self.testing_environments or self.scanner_process:
                messagebox.showinfo('Автоматическая подготовка', 'Дождитесь завершения текущей операции.', parent=self.root)
                return
            self.confirming_drop = True
            try:
                try:
                    profile = preparation_profile.read(path)
                    if offline_policy:
                        profile.packages['offline_policy'] = offline_policy
                    if set(profile.actions) - PREPARATION_ACTIONS.keys():
                        raise ValueError('Профиль содержит неизвестные действия подготовки.')
                except (OSError, ValueError, RuntimeError) as error:
                    messagebox.showerror('Автоматическая подготовка', str(error), parent=self.root)
                    return
                mode = profile.mode
                if mode is None:
                    full = self.ask_topmost('Режим подготовки',
                                                    'В этом профиле режим не указан. Выберите способ запуска.',
                                                    accept_label='Полная подготовка', alternate_label='Ручная подготовка')
                    if full is None:
                        return
                    mode = 'full' if full else 'manual'
                if mode == 'manual' and not profile.actions:
                    messagebox.showerror('Автоматическая подготовка', 'В профиле нет действий для ручной подготовки.',
                                         parent=self.root)
                    return
                full = mode == 'full'
                detail = 'полная подготовка' if full else 'ручная подготовка'
                note = f'Запустить автоматическую подготовку по пользовательским параметрам?\n\n{path.name} — {detail}.'
                if profile.answers.get('network', True) and (full or 'network-disable' in profile.actions):
                    note += '\nВ конце подготовки будет отключена сеть.'
                if profile.answers.get('reboot', full):
                    note += '\nПосле завершения запланирована перезагрузка.'
                uses_packages = full or bool(set(profile.actions) & (SOFTWARE_ACTIONS.keys() | install_bundle.STATIONS.keys() | {'cryptopro'}))
                if uses_packages:
                    try:
                        archive = archive or install_bundle.discover(path, profile.packages)
                        if archive is None and profile.packages.get('archive'):
                            choice = self.ask_topmost('Комплект не найден',
                                'Комплект из профиля не найден. Выберите архив или продолжите с репозиториями.',
                                accept_label='Выбрать архив', alternate_label='Из репозиториев')
                            if choice is None:
                                return
                            if choice:
                                archive = self.choose_bundle_file()
                                if not archive:
                                    return
                        if archive:
                            metadata = install_bundle.inspect(archive)
                            note += f'\nКомплект: {Path(archive).name}. RPM: {len(metadata["packages"])}.'
                            if metadata.get('cryptopro_sha256'):
                                note += '\nКриптоПро входит в комплект.'
                            online = self.check_results.get('internet', (None,))[0]
                            if online is False:
                                note += '\nАвтономная установка. Сверка с репозиториями недоступна.'
                    except (OSError, ValueError, RuntimeError) as error:
                        messagebox.showerror('Комплект установки', str(error), parent=self.root)
                        return
                if self.ask_topmost('Автоматическая подготовка', note):
                    profile.answers['confirm'] = True
                    self.prepare(full=full, profile=profile, automatic=True, bundle_path=archive if uses_packages else None)
            finally:
                self.confirming_drop = False

        def show_license_state(self, state):
            self.license_state = state
            self.update_crypto_page()
            text, style = self.license_readiness()
            self.crypto_readiness.configure(text=text, style=style)

        def license_readiness(self):
            packages = self.license_state.get('packages')
            active = self.license_state['active']
            total = len(cryptopro_license.RPM_PACKAGES)
            if packages is None or active is None:
                return 'КриптоПро — проверяется…', 'CardMuted.TLabel'
            ready = len(packages) == total and active
            license_note = 'активирован' if active else 'не активирован'
            return (f'{"✓" if ready else "✗"} КриптоПро — {len(packages)}/{total} пакетов · {license_note}',
                    'CardGood.TLabel' if ready else 'CardBad.TLabel')

        def show_about(self):
            if self.about_dialog is not None and self.about_dialog.winfo_exists():
                self.about_dialog.lift()
                return
            dialog = self.about_dialog = tk.Toplevel(self.root)
            dialog.title('О программе')
            dialog.transient(self.root)
            box = ttk.Frame(dialog, padding=16)
            box.pack(fill='both', expand=True)
            ttk.Label(box, text=APP_NAME, image=self.header_icon, compound='left').pack(anchor='w')
            ttk.Label(box, text=f'Версия {APP_VERSION} · {APP_AUTHOR} · Москва').pack(anchor='w', pady=(5, 12))
            ttk.Button(box, text='Открыть репозиторий на GitHub',
                       command=lambda: webbrowser.open(release_updates.REPOSITORY_URL)).pack(anchor='w', fill='x')
            self.update_check_button = ttk.Button(box, text='Проверить обновления', command=self.check_for_update)
            self.update_check_button.pack(anchor='w', fill='x', pady=(6, 0))
            self.update_check_button.configure(state='disabled' if self.update_check_running else 'normal')
            ttk.Button(box, text='Отправить отчёт об ошибке', command=self.show_bug_report).pack(fill='x', pady=(6, 0))
            ttk.Button(box, text='Сбросить настройки программы…', command=self.reset_app_settings).pack(fill='x', pady=(6, 0))
            ttk.Label(box, textvariable=self.update_feedback, wraplength=315).pack(anchor='w', pady=(6, 0))

        def reset_app_settings(self):
            if self.busy or self.testing_environments or self.checking or self.pending_network or self.finalizing_network:
                messagebox.showinfo('Сброс настроек', 'Дождитесь завершения текущей операции.', parent=self.about_dialog)
                return
            if not messagebox.askyesno('Сброс настроек программы',
                                       'Будут удалены локальные настройки программы, сохранённый выбор действий, '
                                       'ответы профилей и результаты проверки сред.\n\n'
                                       'Системные настройки, история действий, журналы и резервные копии сохранятся. '
                                       'Экспортированные JSON-файлы останутся на диске. Продолжить?',
                                       default='no', parent=self.about_dialog):
                return
            config = self.manual_profile_path.parent
            try:
                if config.is_symlink():
                    config.unlink()
                elif config.is_dir():
                    shutil.rmtree(config)
                self.environment_history_path.unlink(missing_ok=True)
                self.environment_history_path.with_suffix('.lock').unlink(missing_ok=True)
            except OSError as error:
                messagebox.showerror('Сброс настроек', str(error), parent=self.about_dialog)
                return
            self.apply_profile(preparation_profile.Profile())
            self.environment_history = {}
            self.environment_results = {}
            self.preparation_answers = {}
            self.full_run_profile = None
            if self.preparation_settings and self.preparation_settings[0].winfo_exists():
                self.preparation_settings[0].destroy()
            self.update_buttons()
            self.update_readiness_labels()
            self.status.set('Настройки программы сброшены.')
            messagebox.showinfo('Сброс настроек', 'Настройки программы сброшены.', parent=self.about_dialog)

        def show_bug_report(self):
            dialog = tk.Toplevel(self.root)
            dialog.title('Отчёт об ошибке')
            dialog.transient(self.about_dialog or self.root)
            panel = ttk.Frame(dialog, padding=12)
            panel.pack(fill='both', expand=True)
            title = tk.StringVar(dialog)
            ttk.Label(panel, text='Заголовок ошибки').pack(anchor='w')
            ttk.Entry(panel, textvariable=title).pack(fill='x', pady=(2, 6))
            ttk.Label(panel, text='Что произошло?').pack(anchor='w')
            description = tk.Text(panel, width=55, height=4, wrap='word')
            description.pack(fill='x', pady=(2, 6))
            ttk.Label(panel, text='Журнал для публичного отчёта на GitHub').pack(anchor='w')
            raw = self.log_tail() or self.log_widgets[-1].get('1.0', 'end-1c')
            log = bug_report.redact(raw) or 'Записей нет.'
            preview = tk.Text(panel, width=55, height=7, wrap='word')
            preview.insert('1.0', log)
            preview.configure(state='disabled')
            preview.pack(fill='both', expand=True, pady=(2, 8))

            def send(browser=False):
                subject = title.get().strip()
                detail = description.get('1.0', 'end-1c').strip()
                if not subject or not detail or len(subject) > 150 or len(detail) > 4000:
                    messagebox.showerror('Отчёт об ошибке', 'Укажите заголовок до 150 и описание до 4000 символов.',
                                         parent=dialog)
                    return
                content = bug_report.body(APP_VERSION, detail, log)
                if browser:
                    from urllib.parse import urlencode
                    self.root.clipboard_clear()
                    self.root.clipboard_append(content)
                    webbrowser.open(f'{release_updates.REPOSITORY_URL}/issues/new?' + urlencode({'title': subject}))
                    messagebox.showinfo('Отчёт об ошибке', 'Текст с журналом скопирован. Вставьте его в описание в GitHub.',
                                        parent=dialog)
                    return
                if self.busy or self.finalizing_network:
                    messagebox.showinfo('Отчёт об ошибке', 'Дождитесь завершения текущей операции.', parent=dialog)
                    return
                submit.state(['disabled'])

                def worker():
                    try:
                        return bug_report.submit(subject, content), ''
                    except RuntimeError as error:
                        return None, str(error)
                    except (OSError, subprocess.SubprocessError):
                        return None, 'Не удалось связаться с GitHub. Проверьте раздел Issues.'

                def done(result):
                    if not dialog.winfo_exists():
                        return
                    submit.state(['!disabled'])
                    url, error = result
                    if url:
                        messagebox.showinfo('Отчёт отправлен', url, parent=dialog)
                        dialog.destroy()
                    elif error:
                        messagebox.showerror('Отчёт об ошибке', error, parent=dialog)
                    else:
                        send(browser=True)

                self.execute('Отправка отчёта об ошибке…', worker, done)

            controls = ttk.Frame(panel)
            controls.pack(fill='x')
            submit = ttk.Button(controls, text='Отправить на GitHub', command=send, style='Action.TButton')
            submit.pack(side='left', padx=(0, 6))
            ttk.Button(controls, text='Открыть GitHub в браузере', command=lambda: send(browser=True)).pack(side='left')

        def check_for_update(self, automatic=False):
            if self.update_check_running:
                return
            self.update_check_running = True
            self.update_feedback.set('Проверка GitHub…')
            if self.about_dialog and self.about_dialog.winfo_exists():
                self.update_check_button.configure(state='disabled')

            def work():
                try:
                    on_disk = release_updates.installed_version(HERE / 'gia_gui.py')
                    if release_updates.version_key(on_disk) > release_updates.version_key(APP_VERSION):
                        self.post_event(('app-update-installed', automatic, on_disk))
                        return
                    release = release_updates.latest(APP_VERSION)
                except (OSError, ValueError, RuntimeError) as error:
                    self.post_event(('app-update-result', automatic, None, str(error)))
                else:
                    self.post_event(('app-update-result', automatic, release, ''))

            threading.Thread(target=work, daemon=True).start()

        def show_update_result(self, automatic, release, error):
            self.update_check_running = False
            dialog = self.about_dialog
            if dialog and dialog.winfo_exists():
                self.update_check_button.configure(state='normal')
            else:
                dialog = self.root
            if self.closing.is_set():
                return
            if not release:
                self.update_feedback.set(error or 'Установлена актуальная версия.')
                if error:
                    self.append(f'Проверка обновлений: {error}')
                return
            self.update_feedback.set(f'Доступна версия {release.version}.')
            occupied = self.busy or self.testing_environments or self.finalizing_network or self.pending_network
            if automatic and (occupied or self.root.tk.call('grab', 'current', self.root)):
                self.update_check_running = True
                self.root.after(500, lambda: self.show_update_result(True, release, ''))
                return
            if occupied:
                self.update_feedback.set(f'Доступна версия {release.version}. Повторите проверку после завершения операции.')
                return
            prompt = tk.Toplevel(dialog)
            prompt.title('Доступно обновление')
            prompt.transient(dialog)
            box = ttk.Frame(prompt, padding=16)
            box.pack(fill='both', expand=True)
            detail = ('Настройки и резервные копии сохранятся.' if HERE == SYSTEM_INSTALL
                      else 'Откроется страница загрузки.')
            ttk.Label(box, text=f'Ваша версия {APP_VERSION} устарела. Обновите программу до версии {release.version}.\n{detail}',
                      wraplength=420, justify='left').pack(anchor='w', pady=(0, 12))
            accepted = False

            def accept():
                nonlocal accepted
                accepted = True
                prompt.destroy()

            ttk.Button(box, text='Позже', command=prompt.destroy).pack(side='right')
            ttk.Button(box, text='Обновить', command=accept, style='Action.TButton').pack(side='right', padx=6)
            prompt.bind('<Escape>', lambda _event: prompt.destroy())
            prompt.grab_set()
            self.root.wait_window(prompt)
            if not accepted:
                return
            if HERE != SYSTEM_INSTALL:
                webbrowser.open(f'{release_updates.REPOSITORY_URL}/releases/latest')
                return

            def done(code):
                if code != 0:
                    self.status.set('Не удалось обновить программу. Подробности в журнале.')
                    messagebox.showerror('Обновление', self.status.get(), parent=self.root)
                    return
                self.status.set('Обновление установлено.')
                messagebox.showinfo('Обновление', 'Обновление установлено. Откройте программу заново.', parent=self.root)
                self.root.after_idle(self.root.destroy)

            self.execute('Обновление программы…', lambda: self.stream('app', 'app-update', release.version), done, True)

        def show_installed_update(self, automatic, version):
            self.update_check_running = False
            if self.closing.is_set():
                return
            text = f'Версия {version} уже установлена. Откройте программу заново.'
            self.update_feedback.set(text)
            self.append(text)
            dialog = self.about_dialog
            if dialog and dialog.winfo_exists():
                self.update_check_button.configure(state='normal')
            if automatic:
                messagebox.showinfo('Обновление', text, parent=self.root)

        def highlight_section(self, _event=None):
            for section, button in self.nav_buttons.items():
                active = section == self.tabs.select()
                button.configure(style='NavActive.TButton' if active else 'Nav.TButton',
                                 image=self.root.dno_icons[self.nav_icons[section], active])
            if self.tabs.select() == str(self.home_tab):
                self.update_disk_space()
            if (self.tabs.select() == str(self.backups_tab) and not self.backups_requested
                    and self.backup_tabs.select() == str(self.system_backup_tab)
                    and not self.busy and not self.finalizing_network):
                self.backups_requested = True
                self.root.after_idle(lambda: self.backup_request('list'))
            if self.tabs.select() != str(self.recovery_tab):
                self.recovery_requested = False
            elif not self.recovery_requested and not self.busy and not self.finalizing_network:
                self.recovery_requested = True
                self.root.after_idle(self.refresh_recovery)

        def on_backup_tab_changed(self, _event=None):
            if self.backup_tabs.select() == str(self.participants_tab):
                if self.tabs.select() == str(self.backups_tab):
                    self.refresh_participant_copies()
                return
            if self.backup_tabs.select() == str(self.system_backup_tab):
                self.highlight_section()
            for kind, (page, *_) in self.file_backup_tables.items():
                if self.backup_tabs.select() == str(page):
                    self.refresh_file_backups(kind)
                    break

        def scrollable_page(self, parent):
            viewport = tk.Canvas(parent, background=colors['bg'], highlightthickness=0, width=1, height=1)
            scrollbar = ttk.Scrollbar(parent, orient='vertical', command=viewport.yview)
            scrollbar.pack(side='right', fill='y')
            viewport.pack(side='left', fill='both', expand=True)
            viewport.configure(yscrollcommand=scrollbar.set)
            content = ttk.Frame(viewport, padding=(0, 0, 8, 5))
            page = viewport.create_window((0, 0), anchor='nw', window=content)
            content.bind('<Configure>', lambda _event: viewport.configure(scrollregion=viewport.bbox('all')))
            viewport.bind('<Configure>', lambda event: viewport.itemconfigure(page, width=event.width))
            return viewport, content

        def bind_page_scroll(self, viewport, widget):
            def wheel(event):
                up = event.num == 4 if event.num in (4, 5) else event.delta > 0
                viewport.yview_scroll(-1 if up else 1, 'units')

            def reveal(event):
                bounds = viewport.bbox('all')
                if bounds is None:
                    return
                top = viewport.canvasy(event.widget.winfo_rooty() - viewport.winfo_rooty())
                bottom = top + event.widget.winfo_height()
                extent = bounds[3]
                height = viewport.winfo_height()
                origin = viewport.canvasy(0)
                if extent > height:
                    if top < origin:
                        viewport.yview_moveto(max(0, top - 5) / extent)
                    elif bottom > origin + height:
                        viewport.yview_moveto((bottom - height + 5) / extent)

            def bind_tree(item):
                for pattern in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                    item.bind(pattern, wheel)
                if isinstance(item, (ttk.Button, ttk.Checkbutton)):
                    item.bind('<FocusIn>', reveal, add='+')
                for child in item.winfo_children():
                    bind_tree(child)

            bind_tree(widget)

        def pack_action_rows(self, frame, buttons):
            def arrange(event):
                widths = [button.winfo_reqwidth() + 7 for button in buttons]
                two_columns = max(widths[::2]) + max(widths[1::2], default=0)
                columns = len(buttons) if sum(widths) <= event.width else 2 if two_columns <= event.width else 1
                for index, button in enumerate(buttons):
                    row, column = divmod(index, columns)
                    button.grid(row=row, column=column, sticky='w', padx=(0, 7), pady=(0, 4))

            frame.bind('<Configure>', arrange)

        def build_prepare(self, tab):
            self.home_tab = tab
            self.tabs.add(tab, text='Главная')
            page_title = ttk.Label(tab, text=APP_NAME, image=self.header_icon, compound='left', style='Title.TLabel')
            page_title.pack(anchor='w', pady=(0, 15))

            def resize_heading(event):
                page_title.configure(style='CompactTitle.TLabel' if event.width < 510 else 'Title.TLabel',
                                     wraplength=max(1, event.width - 60))

            tab.bind('<Configure>', resize_heading, add='+')
            viewport, tab = self.scrollable_page(tab)
            actions = ttk.Frame(tab)
            actions.pack(fill='x', pady=(0, 14))
            primary = ttk.Frame(actions)
            primary.grid(row=0, column=0, sticky='w', padx=(0, 8))
            play = self.root.dno_icons['play', 'white'], 'disabled', self.root.dno_icons['play', 'disabled']
            self.start = ttk.Button(primary, text='Выполнить полную подготовку', image=play, compound='left',
                                    command=lambda: self.prepare(full=True), style='Prepare.TButton')
            self.start.pack(side='left', fill='y')
            arrow = self.root.dno_icons['chevron', 'white'], 'disabled', self.root.dno_icons['chevron', 'disabled']
            self.preparation_menu = ttk.Menubutton(primary, image=arrow, style='Prepare.TMenubutton', takefocus=True)
            variants = tk.Menu(self.preparation_menu, tearoff=False, background=colors['panel'],
                               foreground=colors['text'], activebackground=colors['selected'],
                               activeforeground=colors['accent_text'])
            for mode, label in EXAM_MODES.items():
                variants.add_command(label=f'Полная подготовка к {label}',
                                     command=lambda mode=mode: self.choose_exam(mode))
            self.preparation_menu.configure(menu=variants)
            self.preparation_menu.pack(side='left', fill='y', padx=(0, 5))
            ttk.Button(primary, text='⚙', width=2, style='Tool.TButton',
                       command=self.open_preparation_settings).pack(side='left', fill='y')
            self.reboot = ttk.Button(actions, text='Перезагрузить ПК', command=self.restart, style='Warn.TButton')
            self.reboot.grid(row=0, column=2, sticky='w')
            self.prepare_scanner = ttk.Button(actions, text='Подготовить сканер для ГИА', command=self.open_scanner)
            self.prepare_scanner.grid(row=0, column=1, sticky='w', padx=(0, 8))
            dashboard = ttk.Frame(tab)
            dashboard.pack(fill='x')
            dashboard.columnconfigure(0, weight=3)
            dashboard.columnconfigure(1, weight=2)
            info = ttk.Frame(dashboard, padding=(15, 14), style='Card.TFrame')
            info.grid(row=0, column=1, sticky='new')
            info.columnconfigure(1, weight=1)
            ttk.Label(info, text='Информация о системе', style='CardTitle.TLabel').grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 6))
            os_name = 'МОС12'
            try:
                os_name = next(line.split('=', 1)[1].strip('"') for line in Path('/etc/os-release').read_text().splitlines()
                               if line.startswith('PRETTY_NAME='))
            except (OSError, StopIteration):
                pass
            for row, (label, value) in enumerate((('Имя ПК', os.uname().nodename.split('.')[0]), ('ОС', os_name),
                                                  ('Пользователь', getuser()),
                                                  ('Рабочий стол', os.environ.get('XDG_CURRENT_DESKTOP', '—'))), start=1):
                ttk.Label(info, text=label, style='CardMuted.TLabel').grid(row=row, column=0, sticky='w', padx=(0, 10), pady=2)
                ttk.Label(info, text=value, style='Card.TLabel', wraplength=190).grid(row=row, column=1, sticky='w')
            ttk.Label(info, text='Свободно на /', style='CardMuted.TLabel').grid(row=5, column=0, sticky='w', padx=(0, 10), pady=2)
            self.disk_space = ttk.Label(info, style='Card.TLabel')
            self.disk_space.grid(row=5, column=1, sticky='w')
            disk = ttk.Frame(info, style='Panel.TFrame')
            disk.grid(row=6, column=0, columnspan=2, sticky='ew', pady=(0, 5))
            self.disk_meter = ttk.Progressbar(disk, mode='determinate', maximum=100, length=80,
                                              style='DiskGood.Horizontal.TProgressbar')
            self.disk_meter.pack(side='left', fill='x', expand=True, padx=(0, 8))
            self.disk_percent = ttk.Label(disk, style='CardMuted.TLabel', width=12, anchor='e')
            self.disk_percent.pack(side='right')
            self.update_disk_space()
            self.network_labels = {}
            for row, (key, title) in zip((7, 9, 10), (('internet', 'Интернет'), ('repos', 'Репозитории МОС'),
                                                    ('time', 'Время'))):
                ttk.Label(info, text=title, style='CardMuted.TLabel').grid(row=row, column=0, sticky='w', pady=2, padx=(0, 10))
                label = ttk.Label(info, text='Проверяется…', wraplength=137, style='CardMuted.TLabel')
                label.grid(row=row, column=1, sticky='w')
                self.network_labels[key] = label
            network_row = ttk.Frame(info, style='Card.TFrame')
            network_row.grid(row=8, column=0, columnspan=2, sticky='ew', pady=2)
            network_row.columnconfigure(0, weight=1)
            self.disable_internet = ttk.Button(network_row, text='Отключить интернет', command=self.request_network_disable,
                                               style='NetworkOff.TButton')
            self.disable_internet.grid(row=0, column=0, sticky='ew')
            self.restore_internet = ttk.Button(network_row, text='Включить интернет', command=self.restore_network,
                                               style='NetworkOn.TButton')
            self.restore_internet.grid(row=0, column=0, sticky='ew')
            self.restore_internet.grid_remove()
            self.timer_button = ttk.Menubutton(network_row, text='▾', width=2)
            self.timer_button.grid(row=0, column=1, padx=(4, 0), sticky='ns')
            menu = tk.Menu(self.timer_button, tearoff=False, background=colors['panel'], foreground=colors['text'],
                           activebackground=colors['selected'], activeforeground=colors['accent_text'])
            menu.add_command(label='Отключить интернет', command=self.request_network_disable)
            menu.add_command(label='Отключить до указанного времени…', command=self.request_timed_network)
            menu.add_command(label='Включить интернет', command=self.restore_network)
            menu.add_command(label='Отменить таймер и включить интернет', command=self.restore_network)
            self.timer_button.configure(menu=menu)
            self.timer_menu = menu
            self.root.after(5000, self.watch_timer)
            self.sync_clock = ttk.Button(info, text='Синхронизировать время', command=self.choose_clock_action,
                                         style='Panel.TButton')
            self.sync_clock.grid(row=11, column=0, columnspan=2, sticky='ew', pady=2)
            self.sync_clock.grid_remove()
            release = os.uname().release
            ttk.Label(info, text='Ядро Linux', style='CardMuted.TLabel').grid(row=12, column=0, sticky='w', pady=2, padx=(0, 10))
            ttk.Label(info, text=release, style='Card.TLabel', wraplength=145).grid(row=12, column=1, sticky='w')
            self.kernel_update = ttk.Button(info, text='Обновить ядро…', command=self.choose_kernel, style='Panel.TButton')
            self.kernel_update.grid(row=13, column=0, columnspan=2, sticky='ew', pady=2)
            ready_panel = ttk.Frame(dashboard)
            ready_panel.grid(row=0, column=0, sticky='new', padx=(0, 12))
            readiness = ttk.Frame(ready_panel, padding=(15, 14), style='Card.TFrame')
            readiness.pack(fill='x')
            readiness.columnconfigure((1, 2), weight=1)
            ttk.Label(readiness, text='Готовность к экзаменам', style='CardTitle.TLabel').grid(
                row=0, column=0, columnspan=3, sticky='w', pady=(0, 6))
            labels_by_column = [[], [], []]
            for column, title in enumerate(('Экзамен', 'Станция', 'Принтер / среды')):
                heading = ttk.Label(readiness, text=title, style='CardMuted.TLabel')
                heading.grid(row=1, column=column, sticky='w', padx=(0, 8), pady=(0, 3))
                labels_by_column[column].append(heading)
            self.exam_labels = {}
            self.exam_hints = {}
            for index, exam in enumerate(diagnostics.EXAMS):
                row = 2 + index * 2
                exam_label = ttk.Label(readiness, text=exam, style='Card.TLabel', wraplength=155)
                exam_label.grid(row=row, column=0, sticky='w', padx=(0, 8), pady=6)
                station = ttk.Label(readiness, text='Проверяется…', style='ReadyPending.TLabel', wraplength=100)
                station.grid(row=row, column=1, sticky='w', padx=(0, 8), pady=4)
                equipment = ttk.Label(readiness, text='Проверяется…', style='ReadyPending.TLabel', wraplength=135)
                equipment.grid(row=row, column=2, sticky='w', pady=4)
                self.exam_labels[exam] = station, equipment
                for widget in (station, equipment):
                    self.bind_hint(widget, lambda widget=widget: self.exam_hints.get(widget, ''))
                for labels, widget in zip(labels_by_column, (exam_label, station, equipment)):
                    labels.append(widget)
                ttk.Frame(readiness, height=1, style='Divider.TFrame').grid(
                    row=row + 1, column=0, columnspan=3, sticky='ew')
            license_text, license_style = self.license_readiness()
            self.crypto_readiness = ttk.Label(readiness, text=license_text, style=license_style)
            self.crypto_readiness.grid(row=10, column=0, columnspan=3, sticky='w', pady=(9, 0))
            self.environment_last_check = ttk.Label(readiness, style='CardMuted.TLabel')
            self.environment_last_check.grid(row=11, column=0, columnspan=3, sticky='w', pady=(4, 0))
            self.environment_reminder = ttk.Label(readiness, style='CardWarn.TLabel', wraplength=305,
                                                  text='Среды проверялись больше месяца назад. Рекомендуется проверить их ещё раз.')
            self.environment_reminder.grid(row=12, column=0, columnspan=3, sticky='w', pady=(4, 0))
            self.environment_reminder.grid_remove()
            self.readiness_remaining = ttk.Label(readiness, style='CardWarn.TLabel', wraplength=305)
            self.readiness_remaining.grid(row=13, column=0, columnspan=3, sticky='w', pady=(4, 0))
            self.readiness_remaining.grid_remove()
            controls = ttk.Frame(readiness, style='Panel.TFrame')
            controls.grid(row=15, column=0, columnspan=3, sticky='ew', pady=(7, 0))
            ttk.Button(controls, text='Подробности', command=self.show_check_details, style='Panel.TButton').pack(side='left')
            self.check_again = ttk.Button(controls, text='Перепроверить', command=self.check_readiness,
                                          style='Panel.TButton')
            self.check_again.pack(side='right')
            self.check_programming = ttk.Button(readiness, text='Проверить среды программирования',
                                                command=self.open_environment_checks, style='PanelAction.TButton')
            self.check_programming.grid(row=14, column=0, columnspan=3, sticky='w', pady=(9, 0))

            participant_card = ttk.Frame(ready_panel, padding=(15, 12), style='Card.TFrame')
            participant_card.pack(fill='x', pady=(10, 0))
            ttk.Label(participant_card, text='Компьютерный ГИА', style='CardTitle.TLabel').pack(anchor='w', pady=(0, 6))
            participant_style = ttk.Style(self.root)
            participant_button_styles = ('Participant.PanelAction.TButton', 'Participant.Panel.TButton')
            for name in participant_button_styles:
                participant_style.configure(name, anchor='center', justify='center', wraplength=300)
            self.next_participant = ttk.Button(participant_card, text='Подготовить к новому участнику компьютерного экзамена',
                                               command=self.prepare_participant, style=participant_button_styles[0])
            self.next_participant.pack(fill='x', pady=(0, 5))
            ttk.Button(participant_card, text='Восстановить старого участника', command=self.open_participant_copies,
                       style=participant_button_styles[1]).pack(fill='x')

            def fit_participant_buttons(event):
                wrap = max(1, event.width - 26)
                if int(participant_style.lookup(participant_button_styles[0], 'wraplength')) != wrap:
                    for name in participant_button_styles:
                        participant_style.configure(name, wraplength=wrap)

            self.next_participant.bind('<Configure>', fit_participant_buttons)

            layout = None

            def fit_readiness(event):
                space = max(180, event.width - 54)
                for column, (share, labels) in enumerate(zip((0.40, 0.25, 0.35), labels_by_column)):
                    for index, label in enumerate(labels):
                        width = round(space * share) - (10 if column and index else 0)
                        if int(label['wraplength'] or 0) != width:
                            label.configure(wraplength=width)

            def resize_dashboard(event):
                nonlocal layout
                usable = event.width - 8
                stacked = usable < 750
                secondary_width = self.reboot.winfo_reqwidth() + self.prepare_scanner.winfo_reqwidth() + 8
                inline = usable >= primary.winfo_reqwidth() + secondary_width + 8
                separate = not inline and usable < secondary_width
                next_layout = stacked, inline, separate
                if next_layout == layout:
                    return
                layout = next_layout
                if (int(info.grid_info()['row']) == 1) != stacked:
                    ready_panel.grid_configure(columnspan=2 if stacked else 1, padx=0 if stacked else (0, 12))
                    info.grid_configure(row=1 if stacked else 0, column=0 if stacked else 1, columnspan=2 if stacked else 1,
                                        pady=(10, 0) if stacked else 0)
                primary.grid_configure(columnspan=1 if inline else 3, padx=(0, 8) if inline else 0)
                self.prepare_scanner.grid_configure(row=0 if inline else 1, column=1 if inline else 0,
                                                    pady=0 if inline else (7, 0), padx=0 if separate else (0, 8))
                self.reboot.grid_configure(row=0 if inline else 2 if separate else 1,
                                           column=2 if inline else 0 if separate else 1, pady=0 if inline else (7, 0))

            viewport.bind('<Configure>', resize_dashboard, add='+')
            readiness.bind('<Configure>', fit_readiness)
            self.bind_page_scroll(viewport, viewport)

        def update_disk_space(self):
            try:
                usage = shutil.disk_usage('/')
            except OSError:
                self.disk_space.configure(text='Нет данных')
                self.disk_percent.configure(text='—')
                self.disk_meter.configure(value=0, style='DiskGood.Horizontal.TProgressbar')
                return
            used = round(100 * usage.used / (usage.used + usage.free)) if usage.used or usage.free else 0
            state = 'Critical' if used >= 90 else 'Warning' if used >= 75 else 'Good'
            self.disk_space.configure(text=f'{usage.free / 2**30:.1f} ГиБ')
            self.disk_percent.configure(text=f'Занято {used}%')
            self.disk_meter.configure(value=used, style=f'Disk{state}.Horizontal.TProgressbar')

        def bind_hint(self, widget, message):
            timer = tip = None

            def hide(_event=None):
                nonlocal timer, tip
                if timer is not None:
                    widget.after_cancel(timer)
                    timer = None
                if tip is not None:
                    tip.destroy()
                    tip = None

            def enter(event):
                nonlocal timer
                def show():
                    nonlocal timer, tip
                    timer = None
                    detail = message()
                    if not detail:
                        return
                    tip = tk.Toplevel(widget)
                    tip.wm_overrideredirect(True)
                    ttk.Label(tip, text=detail, padding=10, justify='left',
                              wraplength=min(580, widget.winfo_screenwidth() - 42), relief='solid').pack()
                    tip.update_idletasks()
                    x = max(0, min(event.x_root + 10, widget.winfo_screenwidth() - tip.winfo_reqwidth()))
                    y = event.y_root + 18
                    if y + tip.winfo_reqheight() > widget.winfo_screenheight():
                        y = max(0, event.y_root - tip.winfo_reqheight() - 10)
                    tip.wm_geometry(f'+{x}+{y}')
                hide()
                timer = widget.after(350, show)

            widget.bind('<Enter>', enter, add='+')
            for event in ('<Leave>', '<ButtonPress>', '<Destroy>', '<Unmap>'):
                widget.bind(event, hide, add='+')

        def choose_bundle_file(self):
            return filedialog.askopenfilename(parent=self.root, title='Открыть комплект установки',
                                              filetypes=[('Комплект RPM', '*.tar.gz')])

        def build_bundles(self, tab):
            self.bundle_tab = tab
            self.tabs.add(tab, text='Комплекты установки')
            ttk.Label(tab, text='Комплекты установки', style='Title.TLabel').pack(anchor='w')
            card = ttk.Frame(tab, padding=14, style='Card.TFrame')
            card.pack(fill='x', pady=(8, 0))
            profiles = {'КОГЭ': 'koge', 'КЕГЭ': 'kege', 'КОГЭ и КЕГЭ': 'all'}
            scope = tk.StringVar(value='КОГЭ и КЕГЭ')
            stations = tk.BooleanVar(value=True)
            ttk.Combobox(card, textvariable=scope, values=list(profiles), state='readonly').pack(anchor='w')
            ttk.Checkbutton(card, text='Включить станции ГИА', variable=stations).pack(anchor='w', pady=6)
            policy_names = {'Использовать проверенный комплект': 'use_verified',
                            'Требовать сверку с репозиторием': 'require_repo', 'Спросить': 'ask'}
            policy = tk.StringVar(value=next(iter(policy_names)))
            self.bundle_policy = policy
            self.bundle_policy_names = policy_names
            ttk.Label(card, text='Если сверка с репозиторием невозможна').pack(anchor='w', pady=(8, 0))
            ttk.Combobox(card, textvariable=policy, values=list(policy_names), state='readonly',
                         width=30).pack(anchor='w')
            self.bundle_summary = tk.StringVar(value='Комплект не выбран.')
            self.selected_bundle = None

            def create():
                if self.busy or self.pending_network or self.finalizing_network or self.testing_environments:
                    return
                path = filedialog.asksaveasfilename(parent=self.root, title='Сохранить комплект установки',
                    initialfile=install_bundle.FILENAME, defaultextension='.tar.gz', filetypes=[('Комплект RPM', '*.tar.gz')])
                if not path:
                    return
                args = [sys.executable, str(HERE / 'gia_gui.py'), '--build-bundle', profiles[scope.get()], '--output', path]
                if stations.get():
                    args.append('--include-stations')

                def build():
                    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                          encoding='utf-8', errors='replace', stdin=subprocess.DEVNULL) as process:
                        for line in process.stdout:
                            self.post_event(('log', line))
                    return process.returncode

                def done(code):
                    if code == 0:
                        self.selected_bundle = path
                        self.bundle_summary.set(f'Комплект сохранён: {Path(path).name}')
                        self.bundle_install.state(['!disabled'])
                        self.tabs.select(tab)
                    else:
                        messagebox.showerror('Комплект установки', 'Сборка комплекта не завершена. Подробности в журнале.',
                                             parent=self.root)
                    self.action_done('Сборка комплекта', code, refresh_checks=False)

                self.execute('Сборка комплекта установки…', build, done, True)

            def open_bundle():
                path = self.choose_bundle_file()
                if not path:
                    return
                try:
                    data = install_bundle.inspect(path)
                except (OSError, ValueError, RuntimeError) as error:
                    messagebox.showerror('Комплект установки', str(error), parent=self.root)
                    return
                self.selected_bundle = path
                self.bundle_summary.set(f'{Path(path).name} · RPM: {len(data["packages"])}')
                self.bundle_install.state(['!disabled'])

            def prepare_from_bundle():
                if not self.selected_bundle:
                    return
                path = filedialog.askopenfilename(parent=self.root, title='Открыть JSON-профиль',
                                                  filetypes=[('Профиль ГИА', '*.json')])
                if path:
                    self.start_dropped_profile(Path(path), self.selected_bundle,
                                               offline_policy=policy_names[policy.get()])

            ttk.Button(card, text='Создать комплект…', command=create, style='Action.TButton').pack(anchor='w', pady=6)
            ttk.Button(card, text='Открыть комплект…', command=open_bundle).pack(anchor='w')
            ttk.Label(card, textvariable=self.bundle_summary, wraplength=460).pack(anchor='w', pady=6)
            self.bundle_install = ttk.Button(card, text='Проверить и установить по JSON…', command=prepare_from_bundle)
            self.bundle_install.pack(anchor='w')
            self.bundle_install.state(['disabled'])
            ttk.Button(card, text='Список пакетов', command=self.show_bundle_packages).pack(anchor='w', pady=6)
            ttk.Button(card, text='Добавить КриптоПро в комплект…', command=self.add_bundle_cryptopro).pack(anchor='w')

        def add_bundle_cryptopro(self):
            if self.busy or self.pending_network or self.finalizing_network or self.testing_environments:
                return
            target = self.selected_bundle or self.choose_bundle_file()
            if not target:
                return
            source = filedialog.askopenfilename(parent=self.root, title='Выбрать экзаменационный архив КриптоПро',
                                                filetypes=[('Архив КриптоПро', ('*.tar.gz', '*.tgz'))])
            if not source:
                return
            if not messagebox.askokcancel('Добавить КриптоПро в комплект',
                    'В комплект будет записан архив с лицензией КриптоПро. Храните файл в закрытом месте. Продолжить?',
                    parent=self.root):
                return

            def done(_):
                self.selected_bundle = target
                self.bundle_summary.set(f'{Path(target).name} · КриптоПро добавлен')
                self.bundle_install.state(['!disabled'])
                self.status.set('КриптоПро добавлен в комплект.')
                messagebox.showinfo('Комплект установки', 'КриптоПро добавлен в комплект.', parent=self.root)

            self.execute('Добавление КриптоПро в комплект…',
                         lambda: install_bundle.add_cryptopro(target, source), done, error_title='Комплект установки')

        def show_bundle_packages(self):
            if not self.selected_bundle:
                return
            try:
                data = install_bundle.inspect(self.selected_bundle)
            except (OSError, ValueError, RuntimeError) as error:
                messagebox.showerror('Комплект установки', str(error), parent=self.root)
                return
            dialog = tk.Toplevel(self.root)
            dialog.title('Пакеты в комплекте')
            dialog.transient(self.root)
            panel = ttk.Frame(dialog, padding=12)
            panel.pack(fill='both', expand=True)
            text = tk.Text(panel, width=65, height=18, wrap='word')
            scrollbar = ttk.Scrollbar(panel, orient='vertical', command=text.yview)
            scrollbar.pack(side='right', fill='y')
            text.pack(fill='both', expand=True)
            text.configure(yscrollcommand=scrollbar.set)
            text.insert('1.0', '\n'.join(sorted(data['packages'])))
            text.configure(state='disabled')

        def build_manual(self, tab):
            self.tabs.add(tab, text='Ручная настройка')
            ttk.Label(tab, text='Ручная настройка', style='Title.TLabel').pack(anchor='w', pady=(0, 10))
            controls = ttk.Frame(tab, padding=(0, 7, 0, 0))
            controls.pack(side='bottom', fill='x')
            self.manual_backup = tk.BooleanVar(value=True)
            self.start_selected = ttk.Button(controls, text='Выполнить выбранное', command=self.prepare,
                                             style='Action.TButton')
            self.start_selected.pack(fill='x', pady=(0, 6))
            profile_controls = ttk.Frame(controls)
            profile_controls.pack(fill='x')
            self.clear_manual = ttk.Button(profile_controls, text='Снять все выделения', command=self.clear_manual_selection)
            self.pack_action_rows(profile_controls, (
                ttk.Button(profile_controls, text='Сохранить профиль…', command=self.save_manual_profile),
                ttk.Button(profile_controls, text='Загрузить профиль…', command=self.import_manual_profile),
                self.clear_manual,
            ))
            self.vars = {}
            self.option_buttons = {}
            viewport, groups = self.scrollable_page(tab)

            def option_row(group, key, title, variable, command):
                option = ttk.Frame(group, style='Card.TFrame')
                size = max(24, round(self.root.winfo_fpixels('16p')))
                help_icon = tk.Canvas(option, width=size, height=size, background=colors['panel'],
                                      borderwidth=0, highlightthickness=0, cursor='question_arrow')
                help_icon.create_oval(3, 3, size - 3, size - 3, outline=colors['muted'])
                help_icon.create_text(size / 2, size / 2, text='?', fill=colors['muted'], font='TkDefaultFont')
                help_icon.pack(side='left', padx=(0, 4))
                self.bind_hint(help_icon, lambda: ACTION_HELP[key])
                ttk.Checkbutton(option, text=title, variable=variable, command=command).pack(side='left')
                if key in REBOOT_REQUIRED:
                    restart_icon = ttk.Label(option, text='⟳', style='CardWarn.TLabel', cursor='question_arrow')
                    restart_icon.pack(side='left', padx=(6, 0))
                    self.bind_hint(restart_icon, lambda: 'Требуется перезагрузка. ' + REBOOT_REQUIRED[key])
                return option

            for name, actions in PREPARATION_GROUPS:
                group = ttk.Frame(groups, padding=(12, 9), style='Card.TFrame')
                group.pack(fill='x', pady=(0, 6))
                ttk.Label(group, text=name, style='CardTitle.TLabel').pack(anchor='w', pady=(0, 5))
                if name == 'Основные':
                    option_row(group, 'system-backup', preparation_profile.QUESTIONS['system_backup'],
                               self.manual_backup, self.manual_selection_changed).pack(anchor='w', pady=(1, 5))
                for key, title in actions:
                    self.vars[key] = variable = tk.BooleanVar()
                    command = self.manual_autologin_changed if key == 'autologin' else self.manual_selection_changed
                    option = option_row(group, key, title, variable, command)
                    self.option_buttons[key] = option
                    if key not in CONDITIONAL_ACTIONS:
                        option.pack(anchor='w', pady=2)
            self.bind_page_scroll(viewport, viewport)

        def set_manual_selection(self, actions):
            for key, variable in self.vars.items():
                variable.set(key in actions)

        def clear_manual_selection(self):
            self.set_manual_selection(())
            self.manual_backup.set(False)
            self.manual_autologin_changed()

        def manual_selection(self):
            return [key for key, variable in self.vars.items() if variable.get()]

        def available_manual_selection(self):
            return [key for key in self.manual_selection()
                    if key not in CONDITIONAL_ACTIONS or self.host_flags.get(CONDITIONAL_ACTIONS[key])]

        def current_profile(self):
            return preparation_profile.Profile(tuple(self.manual_selection()), self.profile_answers.copy(),
                                               self.exam_password,
                                               crypto_installer_url=self.profile_crypto_installer_url,
                                               autologin_user=self.profile_autologin_user,
                                               exam_scope=self.profile_exam_scope,
                                               manual_system_backup=self.manual_backup.get(),
                                               manual_answers=self.manual_answers.copy(),
                                               manual_autologin_user=self.manual_autologin_user,
                                               packages=self.profile_packages.copy())

        def apply_profile(self, profile):
            self.profile_answers = profile.answers.copy()
            self.profile_packages = profile.packages.copy()
            self.profile_exam_scope = profile.exam_scope
            self.exam_password = profile.password_hash
            self.profile_crypto_installer_url = profile.crypto_installer_url
            self.profile_autologin_user = profile.autologin_user
            self.manual_answers = profile.manual_answers.copy()
            self.manual_autologin_user = profile.manual_autologin_user
            self.manual_backup.set(profile.manual_system_backup is not False)
            self.set_manual_selection(profile.actions)

        def manual_autologin_changed(self):
            self.manual_answers.pop('autologin', None)
            self.manual_autologin_user = None
            if self.vars['autologin'].get():
                self.manual_autologin_user = self.choose_autologin_user(self.vars['exam-user'].get())
                if self.manual_autologin_user is None:
                    self.vars['autologin'].set(False)
            self.manual_selection_changed()

        def manual_selection_changed(self):
            try:
                preparation_profile.write(self.manual_profile_path, self.current_profile())
            except OSError as error:
                self.status.set('Не удалось сохранить выбор ручной настройки.')
                self.append(f'Ручная настройка: {error}')
            self.update_buttons()

        def export_manual_profile(self, profile=None, parent=None):
            parent = parent or self.root
            profile = profile or self.current_profile()
            name = 'dno_prepare_gia_full.json' if profile.mode == 'full' else 'dno_prepare_gia_manual.json'
            path = filedialog.asksaveasfilename(title='Сохранить профиль', initialfile=name,
                                                defaultextension='.json', filetypes=[('Профиль ГИА', '*.json')],
                                                parent=parent)
            if path:
                try:
                    preparation_profile.write(Path(path), replace(profile, manual_system_backup=None,
                                                                   manual_answers={}, manual_autologin_user=None))
                except (OSError, ValueError) as error:
                    messagebox.showerror('Не удалось сохранить профиль', str(error), parent=parent)
                else:
                    self.status.set('Профиль полной подготовки сохранён.' if profile.mode == 'full'
                                    else 'Профиль ручной настройки сохранён.')
                    return True
            return False

        def save_manual_profile(self):
            profile = self.current_profile()
            profile.mode = 'manual'
            profile.exam_scope = None
            profile.answers = {}
            profile.autologin_user = None
            selections = set(profile.actions)
            if not selections:
                messagebox.showinfo('Профиль ручной подготовки', 'Выберите действия для профиля.', parent=self.root)
                return
            if 'cryptopro' not in selections:
                profile.crypto_installer_url = None

            dialog = tk.Toplevel(self.root)
            dialog.title('Ответы ручного профиля')
            dialog.transient(self.root)
            panel = ttk.Frame(dialog, padding=14)
            panel.pack(fill='both', expand=True)
            panel.columnconfigure(1, weight=1)
            answers = {}
            labels = PREPARATION_CHOICES
            questions = (('machine-id', 'rename'), ('exam-user', 'exam_user'),
                         ('software-gia11', 'replace_yandex'), ('autologin', 'autologin'),
                         ('network-disable', 'network'))
            defaults = {} if profile.manual_system_backup else {'system_backup': False}
            defaults['reboot'] = False
            defaults.update((key, key in ('rename', 'exam_user') or (key == 'autologin' and bool(self.manual_autologin_user)))
                            for step, key in questions if step in selections)
            for row, (key, default) in enumerate(defaults.items()):
                default = profile.manual_answers.get(key, default) if key != 'system_backup' else default
                answers[key] = value = tk.StringVar(dialog, labels[default])
                ttk.Label(panel, text=preparation_profile.QUESTIONS[key]).grid(row=row, column=0, sticky='w', padx=(0, 10), pady=3)
                ttk.Combobox(panel, textvariable=value, values=(labels[True], labels[False]), width=9,
                             state='readonly').grid(row=row, column=1, sticky='w')

            def field(label, value, **options):
                row = panel.grid_size()[1]
                ttk.Label(panel, text=label).grid(row=row, column=0, sticky='w', padx=(0, 10), pady=3)
                ttk.Entry(panel, textvariable=value, width=35, **options).grid(row=row, column=1, sticky='ew')

            user = tk.StringVar(dialog, self.manual_autologin_user or setup_actions.EXAM_USER)
            password = tk.StringVar(dialog)
            repeat = tk.StringVar(dialog)
            installer = tk.StringVar(dialog, profile.crypto_installer_url or '')
            saved_password = profile.password_hash
            if 'autologin' in selections:
                field('Пользователь для автовхода', user)
            if 'exam-user' in selections:
                field('Новый пароль Examen', password, show='•')
                field('Повторите пароль Examen', repeat, show='•')
            if 'cryptopro' in selections:
                field('HTTPS-ссылка на архив КриптоПро', installer)
                ttk.Label(panel, text='Для запуска через -manual без интерактивного терминала укажите ссылку.',
                          wraplength=480).grid(row=panel.grid_size()[1], column=0, columnspan=2, sticky='w', pady=(3, 5))

            def save():
                try:
                    profile.answers = {key: value.get() == labels[True] for key, value in answers.items()}
                    profile.answers.setdefault('system_backup', True)
                    profile.autologin_user = (setup_actions.autologin_name(user.get().strip())
                                              if profile.answers.get('autologin') else None)
                    profile.password_hash = None
                    if profile.answers.get('exam_user'):
                        if password.get() or repeat.get():
                            if password.get() != repeat.get():
                                raise ValueError('Пароли Examen не совпадают.')
                            profile.password_hash = setup_actions.exam_password_hash(password.get())
                        elif not saved_password and not setup_actions.exam_user_exists():
                            raise ValueError('Укажите пароль для новой учётной записи Examen.')
                        else:
                            profile.password_hash = saved_password
                    url = installer.get().strip()
                    profile.crypto_installer_url = cryptopro_license.installer_url(url) if url else None
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    messagebox.showerror('Ответы ручного профиля', str(error), parent=dialog)
                    return
                if self.export_manual_profile(profile, parent=dialog):
                    dialog.destroy()

            buttons = ttk.Frame(panel)
            buttons.grid(row=panel.grid_size()[1], column=0, columnspan=2, sticky='e', pady=(10, 0))
            ttk.Button(buttons, text='Сохранить JSON…', command=save, style='Action.TButton').pack(side='left', padx=(0, 6))
            ttk.Button(buttons, text='Отмена', command=dialog.destroy).pack(side='left')
            dialog.bind('<Escape>', lambda _event: dialog.destroy())
            dialog.wait_visibility()
            dialog.grab_set()

        def import_manual_profile(self):
            path = filedialog.askopenfilename(title='Загрузить профиль', filetypes=[('Профиль ГИА', '*.json')],
                                             parent=self.root)
            if path:
                try:
                    profile = preparation_profile.read(Path(path))
                    manual_login = None
                    if profile.password_hash is None:
                        profile.password_hash = self.exam_password
                    if profile.mode == 'manual' or (profile.mode is None and profile.exam_scope is None):
                        if profile.answers.get('autologin') is False:
                            profile.actions = tuple(step for step in profile.actions if step != 'autologin')
                        else:
                            manual_login = profile.autologin_user
                        profile.manual_system_backup = profile.answers.get('system_backup')
                        profile.manual_answers = {key: value for key, value in profile.answers.items() if key != 'system_backup'}
                        profile.manual_autologin_user = manual_login
                        profile.mode = None
                        profile.answers = self.profile_answers
                        profile.autologin_user = self.profile_autologin_user
                        profile.exam_scope = self.profile_exam_scope
                    else:
                        profile.manual_system_backup = self.manual_backup.get()
                        profile.manual_answers = self.manual_answers.copy()
                        profile.manual_autologin_user = self.manual_autologin_user
                    preparation_profile.write(self.manual_profile_path, profile)
                except (OSError, ValueError) as error:
                    messagebox.showerror('Не удалось загрузить профиль', str(error), parent=self.root)
                else:
                    self.apply_profile(profile)
                    self.status.set('Профиль ручной настройки загружен.')
                    self.update_buttons()

        def open_preparation_settings(self):
            if self.preparation_settings and self.preparation_settings[0].winfo_exists():
                self.preparation_settings[0].lift()
                return
            dialog = tk.Toplevel(self.root)
            dialog.title('Настройки полной подготовки')
            dialog.transient(self.root)
            dialog.grab_set()
            panel = ttk.Frame(dialog, padding=14)
            panel.pack(fill='both', expand=True)
            choices = PREPARATION_CHOICES
            answers = {}
            for row, (key, title) in enumerate(preparation_profile.QUESTIONS.items()):
                ttk.Label(panel, text=title).grid(row=row, column=0, sticky='w', padx=(0, 10), pady=3)
                answers[key] = value = tk.StringVar(dialog, choices[self.profile_answers.get(key)])
                ttk.Combobox(panel, textvariable=value, values=tuple(choices.values()), width=10,
                             state='readonly').grid(row=row, column=1, sticky='ew')
            row = len(answers)
            user = tk.StringVar(dialog, self.profile_autologin_user or setup_actions.EXAM_USER)
            login_label = ttk.Label(panel, text='Пользователь для автовхода')
            login_field = ttk.Entry(panel, textvariable=user, width=22)
            login_label.grid(row=row, column=0, sticky='w', pady=4)
            login_field.grid(row=row, column=1, sticky='ew')

            def show_login_field(*_):
                if answers['autologin'].get() == 'Да':
                    login_label.grid()
                    login_field.grid()
                else:
                    login_label.grid_remove()
                    login_field.grid_remove()

            answers['autologin'].trace_add('write', show_login_field)
            show_login_field()
            row += 1
            password = tk.StringVar(dialog)
            repeat = tk.StringVar(dialog)
            installer = tk.StringVar(dialog, self.profile_crypto_installer_url or '')
            self.preparation_settings = (dialog,)
            saved_password = self.exam_password
            saved_scope = self.profile_exam_scope
            remove_password = tk.BooleanVar(dialog)
            for offset, (label, value) in enumerate((('Новый пароль Examen', password), ('Повторите пароль Examen', repeat))):
                ttk.Label(panel, text=label).grid(row=row + offset, column=0, sticky='w', pady=4)
                ttk.Entry(panel, textvariable=value, width=22, show='•').grid(row=row + offset, column=1, sticky='ew')
            ttk.Label(panel, text='Ссылка на архив КриптоПро').grid(row=row + 2, column=0, sticky='w', pady=4)
            ttk.Entry(panel, textvariable=installer, width=22).grid(row=row + 2, column=1, sticky='ew')
            ttk.Checkbutton(panel, text='Удалить сохранённый пароль Examen', variable=remove_password).grid(
                row=row + 3, column=0, columnspan=2, sticky='w', pady=4)
            controls = ttk.Frame(panel)
            controls.grid(row=row + 5, column=0, columnspan=2, sticky='e', pady=(10, 0))

            def save(export=False):
                try:
                    profile = self.current_profile()
                    profile.mode = 'full'
                    profile.password_hash = saved_password
                    profile.exam_scope = saved_scope
                    profile.answers = {key: value.get() == 'Да' for key, value in answers.items()
                                       if value.get() != 'Спросить'}
                    profile.autologin_user = (setup_actions.autologin_name(user.get().strip())
                                              if profile.answers.get('autologin') else None)
                    if password.get() or repeat.get():
                        if password.get() != repeat.get():
                            raise ValueError('Пароли Examen не совпадают.')
                        profile.password_hash = setup_actions.exam_password_hash(password.get())
                    elif remove_password.get():
                        profile.password_hash = None
                    url = installer.get().strip()
                    profile.crypto_installer_url = cryptopro_license.installer_url(url) if url else None
                    if export:
                        self.export_manual_profile(profile, parent=dialog)
                        return
                    preparation_profile.write(self.manual_profile_path, profile)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    messagebox.showerror('Настройки подготовки', str(error), parent=dialog)
                    return
                self.apply_profile(profile)
                dialog.destroy()

            def load():
                nonlocal saved_password, saved_scope
                path = filedialog.askopenfilename(title='Загрузить настройки полной подготовки',
                                                  filetypes=[('Профиль ГИА', '*.json')], parent=dialog)
                if not path:
                    return
                try:
                    profile = preparation_profile.read(Path(path))
                    if profile.mode == 'manual':
                        raise ValueError('Выберите JSON полной подготовки.')
                except (OSError, ValueError, RuntimeError) as error:
                    messagebox.showerror('Настройки подготовки', str(error), parent=dialog)
                    return
                for key, field in answers.items():
                    field.set(choices[profile.answers.get(key)])
                user.set(profile.autologin_user or setup_actions.EXAM_USER)
                installer.set(profile.crypto_installer_url or '')
                saved_password = profile.password_hash
                saved_scope = profile.exam_scope
                password.set('')
                repeat.set('')
                remove_password.set(False)
                self.status.set('Настройки полной подготовки загружены.')

            ttk.Button(controls, text='Загрузить JSON…', command=load).pack(side='left', padx=(0, 6))
            ttk.Button(controls, text='Выгрузить JSON…', command=lambda: save(export=True)).pack(side='left', padx=(0, 6))
            ttk.Button(controls, text='Сохранить', command=save, style='Action.TButton').pack(side='left', padx=(0, 6))
            ttk.Button(controls, text='Отмена', command=dialog.destroy).pack(side='left')

        def build_printers(self, tab):
            self.printers_tab = tab
            self.tabs.add(tab, text='Принтеры')
            ttk.Label(tab, text='Обнаруженные принтеры', font=('sans-serif', 13, 'bold')).pack(anchor='w')
            self.summary = tk.StringVar(value='Нажмите «Обновить», чтобы найти подключённые принтеры.')
            ttk.Label(tab, textvariable=self.summary, wraplength=700, style='Muted.TLabel').pack(anchor='w', pady=(4, 9))
            table = ttk.Frame(tab)
            table.pack(fill='both', expand=True)
            self.tree = ttk.Treeview(table, columns=('printer', 'link', 'state'), show='headings', selectmode='browse', height=7)
            for column, text, width in [('printer', 'Устройство', 420), ('link', 'Подключение', 130), ('state', 'Очередь CUPS', 220)]:
                self.tree.heading(column, text=text)
                self.tree.column(column, width=width, minwidth=95, stretch=column != 'link')
            scroll = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview)
            self.tree.configure(yscrollcommand=scroll.set)
            self.tree.pack(side='left', fill='both', expand=True)
            scroll.pack(side='right', fill='y')
            self.tree.bind('<<TreeviewSelect>>', lambda _event: self.update_buttons())
            self.detail = tk.StringVar()
            ttk.Label(tab, textvariable=self.detail, wraplength=690, style='Muted.TLabel').pack(anchor='w', pady=(7, 5))
            self.default = tk.BooleanVar()
            self.as_default = ttk.Checkbutton(tab, text='Назначить системным принтером по умолчанию', variable=self.default)
            self.as_default.pack(anchor='w', pady=(0, 8))
            controls = ttk.Frame(tab)
            controls.pack(fill='x')
            self.search = ttk.Button(controls, text='Обновить', command=lambda: self.refresh(True))
            self.add = ttk.Button(controls, text='Настроить принтер', command=self.add_printer)
            self.printer_test = ttk.Button(controls, text='Пробная страница', command=self.print_selected_test_page)
            self.wiki = ttk.Button(controls, text='Открыть рецепт', command=self.open_recipe)
            native = ttk.Button(controls, text='Ручная настройка принтера', command=self.open_print_settings)
            self.pack_action_rows(controls, (self.search, self.add, self.printer_test, self.wiki, native))

        def build_scanners(self, tab):
            self.tabs.add(tab, text='Сканеры')
            ttk.Label(tab, text='Сканеры', style='Title.TLabel').pack(anchor='w', pady=(0, 12))
            card = ttk.Frame(tab, padding=12, style='Card.TFrame')
            card.pack(fill='x')
            self.scanner_summary = ttk.Label(card, text='Проверяется…', style='CardMuted.TLabel')
            self.scanner_summary.pack(anchor='w')
            card.bind('<Configure>', lambda event: self.scanner_summary.configure(wraplength=max(1, event.width - 24)))
            controls = ttk.Frame(tab)
            controls.pack(fill='x', pady=(12, 0))
            self.scanner_refresh = ttk.Button(controls, text='Проверить сканеры', command=self.check_scanners)
            self.scanner_setup = ttk.Button(controls, text='Подготовить сканер для ГИА', command=self.open_scanner,
                                            style='Action.TButton')
            self.pack_action_rows(controls, (self.scanner_refresh, self.scanner_setup))

        def build_cryptopro(self, tab):
            self.crypto_tab = tab
            self.tabs.add(tab, text='КриптоПро')
            ttk.Label(tab, text='КриптоПро', style='Title.TLabel').pack(anchor='w', pady=(0, 10))
            controls = ttk.Frame(tab)
            controls.pack(side='bottom', fill='x', pady=(7, 0))
            self.crypto_archive_button = ttk.Button(controls, text='Установить из архива…',
                                                    command=self.choose_crypto_archive, style='Action.TButton')
            self.crypto_key_button = ttk.Button(controls, text='Указать ссылку или архив…', command=self.open_crypto_installer)
            self.pack_action_rows(controls, (self.crypto_archive_button, self.crypto_key_button))
            self.crypto_summary = ttk.Label(tab, style='Muted.TLabel')
            self.crypto_summary.pack(anchor='w', pady=(0, 8))
            tab.bind('<Configure>', lambda event: self.crypto_summary.configure(wraplength=max(1, event.width - 8)))
            table = ttk.Frame(tab)
            table.pack(fill='both', expand=True)
            self.crypto_tree = ttk.Treeview(table, columns=('package', 'version', 'state'), show='headings')
            for column, title, width, minimum in (('package', 'Пакет', 275, 215),
                                                   ('version', 'Комплект', 165, 155),
                                                   ('state', 'Статус', 145, 115)):
                self.crypto_tree.heading(column, text=title)
                self.crypto_tree.column(column, width=width, minwidth=minimum)
            self.place_scrollable_tree(table, self.crypto_tree)
            self.update_crypto_page()

        def update_crypto_page(self):
            text, _ = self.license_readiness()
            self.crypto_summary.configure(text=text)
            packages = self.license_state.get('packages')
            installed = set(packages or [])
            for name, version, _ in cryptopro_license.RPM_PACKAGES:
                state = 'Проверяется…' if packages is None else 'Установлен' if name in installed else 'Не подтверждён'
                row = (name, version, state)
                if self.crypto_tree.exists(name):
                    self.crypto_tree.item(name, values=row)
                else:
                    self.crypto_tree.insert('', 'end', iid=name, values=row)

        def choose_crypto_archive(self):
            path = filedialog.askopenfilename(parent=self.root, title='Архив установки КриптоПро',
                                              filetypes=(('Архивы установки', ('*.tar.gz', '*.tgz')), ('Все файлы', '*')))
            if path:
                self.install_crypto_archive(path)

        def request_crypto_installer(self, state=None, *, error=None):
            dialog = tk.Toplevel(self.root)
            dialog.title('Установщик КриптоПро')
            dialog.transient(self.root)
            panel = ttk.Frame(dialog, padding=12)
            panel.pack(fill='both', expand=True)
            if error:
                ttk.Label(panel, text=error, wraplength=410, justify='left', style='CardBad.TLabel').pack(
                    anchor='w', pady=(0, 7))
            if state is not None:
                installed = len(state['packages'])
                total = len(cryptopro_license.RPM_PACKAGES)
                damaged = len(state['damaged'])
                detail = f'Установлено {installed} из {total} требуемых пакетов КриптоПро.'
                if damaged:
                    detail += f' Требуется восстановить файлы в пакетах: {damaged}.'
                ttk.Label(panel, text=detail, wraplength=410).pack(anchor='w', pady=(0, 7))
            ttk.Label(panel, text='Ссылка на архив установщика КриптоПро (HTTPS)').pack(anchor='w')
            location = tk.StringVar(dialog)
            field = ttk.Entry(panel, textvariable=location, width=44)
            field.pack(fill='x', pady=(4, 8))
            controls = ttk.Frame(panel)
            controls.pack(fill='x')
            result = None

            def browse():
                path = filedialog.askopenfilename(parent=dialog, title='Архив КриптоПро',
                                                  filetypes=(('Архивы установки', ('*.tar.gz', '*.tgz')), ('Все файлы', '*')))
                if path:
                    location.set(path)

            def accept():
                nonlocal result
                try:
                    result = cryptopro_license.installer_source(location.get())
                    if path := result.get('cryptopro_installer_path'):
                        cryptopro_license.validate_local_archive(path)
                except (OSError, ValueError, RuntimeError) as error:
                    result = None
                    messagebox.showerror('Установщик КриптоПро', str(error), parent=dialog)
                else:
                    dialog.destroy()

            if self.license_drop:
                def dropped(path):
                    location.set(path)
                    dialog.after_idle(accept)
                    return True

                license_dialog.target(dialog, dropped)
                license_dialog.target(field, dropped)
            ttk.Button(controls, text='Выбрать архив…', command=browse).pack(side='left')
            ttk.Button(controls, text='Пропустить установку' if error else 'Отмена', command=dialog.destroy).pack(side='right')
            ttk.Button(controls, text='Продолжить', style='Action.TButton', command=accept).pack(side='right', padx=5)
            dialog.bind('<Return>', lambda _event: accept())
            dialog.bind('<Escape>', lambda _event: dialog.destroy())
            dialog.wait_visibility()
            dialog.grab_set()
            field.focus_set()
            self.root.wait_window(dialog)
            return result

        def install_crypto_archive(self, path):
            if self.busy or self.testing_environments or self.finalizing_network or self.pending_network:
                messagebox.showinfo('КриптоПро', 'Дождитесь завершения текущей операции.', parent=self.root)
                return
            if not messagebox.askokcancel('Установка КриптоПро',
                                          'Установить комплект КриптоПро и активировать ключом из выбранного архива?',
                                          parent=self.root):
                return
            self.tabs.select(self.crypto_tab)

            def done(code, errors, source):
                self.action_done('Установка КриптоПро', code, refresh_checks=False)
                self.check_readiness()
                if code == 0:
                    if source.startswith('https://'):
                        self.profile_crypto_installer_url = source
                        try:
                            preparation_profile.write(self.manual_profile_path, self.current_profile())
                        except (OSError, ValueError) as error:
                            self.append(f'Не удалось сохранить ссылку на архив КриптоПро: {error}')
                    messagebox.showinfo('КриптоПро', 'Установка завершена. Комплект установлен, лицензия активирована.',
                                        parent=self.root)
                elif code != 2 or errors:
                    messagebox.showerror('КриптоПро', '\n'.join(errors) or 'Установка не завершена. Подробности в журнале.',
                                         parent=self.root)

            self.run_crypto_install(path, done)

        def retry_crypto_archive(self, errors, done):
            source = self.request_crypto_installer(error='\n'.join(errors) or 'Не удалось получить архив КриптоПро.')
            if source:
                self.run_crypto_install(source.get('cryptopro_installer_url') or source['cryptopro_installer_path'], done)
            else:
                self.status.set('Установка КриптоПро пропущена.')
                self.append('Установка КриптоПро пропущена.')
                done(2, [], None)

        def run_crypto_install(self, source, on_done):
            self.crypto_installing = True
            errors, download_errors = [], []

            def install():
                try:
                    return self.stream('app', 'cryptopro-install', str(source), crypto_errors=errors,
                                       crypto_download_errors=download_errors)
                except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                    errors.append(str(error))
                    self.post_event(('log', str(error)))
                    return 1

            def done(code):
                self.crypto_installing = False
                if code == CRYPTO_ARCHIVE_RETRY:
                    self.retry_crypto_archive(download_errors, on_done)
                else:
                    on_done(code, errors, str(source))

            self.execute('Установка КриптоПро…', install, done, determinate=True)

        def build_backups(self, tab):
            self.backups_tab = tab
            self.tabs.add(tab, text='Резервные копии')
            ttk.Label(tab, text='Резервные копии', style='Title.TLabel').pack(anchor='w', pady=(0, 10))
            self.backup_tabs = ttk.Notebook(tab)
            self.backup_tabs.pack(fill='both', expand=True)
            tab = self.system_backup_tab = ttk.Frame(self.backup_tabs, padding=(0, 10, 0, 0))
            self.backup_tabs.add(tab, text='Системные копии')
            buttons = ttk.Frame(tab)
            buttons.pack(side='bottom', fill='x', pady=(7, 0))
            self.backup_refresh = ttk.Button(buttons, text='Обновить', command=lambda: self.backup_request('list'))
            self.backup_create = ttk.Button(buttons, text='Создать копию', command=self.create_system_backup,
                                            style='Action.TButton')
            self.backup_restore = ttk.Button(buttons, text='Восстановить…', command=self.confirm_restore)
            self.backup_delete = ttk.Button(buttons, text='Удалить…', command=self.confirm_backup_delete,
                                            style='Danger.TButton')
            self.backup_delete_all = ttk.Button(buttons, text='Удалить все…', command=self.delete_all_system_backups,
                                                style='Danger.TButton')
            self.pack_action_rows(buttons, (self.backup_refresh, self.backup_create, self.backup_restore,
                                             self.backup_delete, self.backup_delete_all))
            description = ttk.Label(tab, text='Копии системы (/) и домашнего раздела (/home)', style='Muted.TLabel')
            description.pack(anchor='w', pady=(2, 8))
            tab.bind('<Configure>', lambda event: description.configure(wraplength=max(1, event.width - 6)))
            card = ttk.Frame(tab, padding=10, style='Card.TFrame')
            card.pack(fill='both', expand=True)
            self.backup_summary = tk.StringVar(value='Обновите список, чтобы загрузить системные копии.')
            summary = ttk.Label(card, textvariable=self.backup_summary, style='CardMuted.TLabel')
            summary.pack(side='bottom', anchor='w', pady=(7, 0))
            card.bind('<Configure>', lambda event: summary.configure(wraplength=max(1, event.width - 20)))
            table = ttk.Frame(card, style='Panel.TFrame')
            table.pack(fill='both', expand=True)
            self.backup_tree = ttk.Treeview(table, columns=('date', 'volumes', 'reason', 'size'), show='headings', selectmode='browse')
            for column, name, width, minimum in (('date', 'Дата и время', 200, 165),
                                                 ('volumes', 'Подтома', 115, 85),
                                                 ('reason', 'Создание', 175, 115), ('size', 'Размер', 105, 85)):
                self.backup_tree.heading(column, text=name)
                self.backup_tree.column(column, width=width, minwidth=minimum)
            self.place_scrollable_tree(table, self.backup_tree)
            self.backup_tree.bind('<<TreeviewSelect>>', lambda _event: self.update_buttons())
            self.build_file_backups('desktop', 'Копии рабочего стола', (('date', 'Дата и время'),))
            self.build_file_backups('configs', 'Копии конфигураций ГИА',
                                    (('date', 'Дата и время'), ('program', 'Программа')))
            self.build_participant_backups()
            self.backup_tabs.bind('<<NotebookTabChanged>>', self.on_backup_tab_changed)
            tabs = self.backup_tabs.tabs()
            captions = [self.backup_tabs.tab(page, 'text') for page in tabs]
            compact = False

            def resize_backup_tabs(event):
                nonlocal compact
                narrow = event.width < 530
                if narrow != compact:
                    compact = narrow
                    texts = ('Система', 'Рабочий стол', 'Конфигурации ГИА', 'Копии участников') if compact else captions
                    for page, caption in zip(tabs, texts):
                        self.backup_tabs.tab(page, text=caption)

            self.backup_tabs.bind('<Configure>', resize_backup_tabs)

        def build_participant_backups(self):
            page = self.participants_tab = ttk.Frame(self.backup_tabs, padding=(0, 10, 0, 0))
            self.backup_tabs.add(page, text='Копии участников')
            self.participant_rows = {}
            self.participant_template = False
            self.participant_job_running = False
            self.participant_summary = tk.StringVar(value='Обновите список, чтобы загрузить копии Examen.')
            controls = ttk.Frame(page)
            controls.pack(side='bottom', fill='x', pady=(6, 0))
            self.participant_restore = ttk.Button(controls, text='Восстановить профиль…', command=self.restore_participant)
            self.participant_export = ttk.Button(controls, text='Забрать файлы…', command=self.export_participant)
            self.participant_template_button = ttk.Button(controls, text='Сохранить эталон Examen…', command=self.save_participant_template)
            self.participant_delete_all = ttk.Button(controls, text='Удалить все…', command=self.delete_all_participant_copies,
                                                     style='Danger.TButton')
            self.pack_action_rows(controls, (ttk.Button(controls, text='Обновить', command=self.refresh_participant_copies),
                                             self.participant_restore, self.participant_export, self.participant_template_button,
                                             self.participant_delete_all))
            summary = ttk.Label(page, textvariable=self.participant_summary, style='Muted.TLabel', justify='left', wraplength=480)
            summary.pack(side='bottom', fill='x', pady=(6, 0))
            page.bind('<Configure>', lambda event: summary.configure(wraplength=max(1, event.width - 10)))
            table = ttk.Frame(page)
            table.pack(fill='both', expand=True)
            self.participant_tree = ttk.Treeview(table, columns=('date', 'reason', 'size'), show='headings', selectmode='browse')
            self.participant_tree.heading('date', text='Дата и время')
            self.participant_tree.heading('reason', text='Когда создана')
            self.participant_tree.heading('size', text='Размер')
            self.participant_tree.column('date', width=165, minwidth=120)
            self.participant_tree.column('reason', width=210, minwidth=110)
            self.participant_tree.column('size', width=105, minwidth=85)
            self.place_scrollable_tree(table, self.participant_tree)
            self.participant_tree.bind('<<TreeviewSelect>>', lambda _event: self.update_buttons())

        def read_participants(self, action, **values):
            request = {'action': action, **values}
            if backup_session:
                return backup_session.request(request)
            args, env = admin_command('app', 'participants', json.dumps(request, ensure_ascii=False))
            result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8')
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or 'Не удалось прочитать копии участников.')
            return json.loads(result.stdout)

        def show_participant_copies(self, data):
            self.update_disk_space()
            self.participant_template = data['template']
            self.participant_rows = {row['id']: row for row in data['copies']}
            selected = self.participant_tree.selection()
            self.participant_tree.delete(*self.participant_tree.get_children())
            for key, row in self.participant_rows.items():
                self.participant_tree.insert('', 'end', iid=key, values=(self.copy_date(row), row['reason'],
                                                                        backup_inventory.format_size(row.get('bytes'))))
            if selected and selected[0] in self.participant_rows:
                self.participant_tree.selection_set(selected[0])
            summary = self.backup_usage_text(self.participant_rows.values()) + '\n'
            summary += 'Эталон Examen сохранён.' if self.participant_template else 'Эталон Examen ещё не создан.'
            job = data.get('job')
            self.participant_job_running = bool(job and job['state'] == 'running')
            if job:
                report = job.get('detail') or 'Замена профиля выполняется.'
                summary += '\n' + report
            self.participant_summary.set(summary)
            self.update_buttons()

        def refresh_participant_copies(self):
            self.execute('Чтение копий участников…', lambda: self.read_participants('participant-list'),
                         self.show_participant_copies)

        def delete_all_participant_copies(self):
            self.remove_all_copies('Копии участников', self.participant_rows,
                                   lambda ids: self.read_participants('participant-delete-all', ids=ids),
                                   self.show_participant_copies, self.refresh_participant_copies)

        def open_participant_copies(self):
            already_open = (self.tabs.select() == str(self.backups_tab)
                            and self.backup_tabs.select() == str(self.participants_tab))
            self.backup_tabs.select(self.participants_tab)
            self.tabs.select(self.backups_tab)
            if not already_open:
                self.root.after_idle(self.refresh_participant_copies)

        def start_participant_job(self, operation, **values):
            def done(result):
                text = 'Операция запущена. Результат появится во вкладке «Копии участников».'
                self.status.set(text)
                self.append(text)
                if operation == 'restore' and result.get('job_id'):
                    self.root.after(1500, self.check_restore_outcomes, result['job_id'], time.monotonic() + 1900)

            self.execute('Запуск операции с профилем Examen…', lambda: self.read_participants(
                'participant-start', operation=operation, **values), done,
                error_title='Не удалось запустить восстановление профиля' if operation == 'restore' else 'Ошибка')

        def save_participant_template(self):
            if messagebox.askyesno('Эталон Examen', 'Сохранить текущий профиль Examen как эталон?\n\n'
                                    'Перед первым участником настройте и проверьте среды программирования в Examen, '
                                    'закройте их и удалите временные проекты. Убедитесь, что в профиле нет работ участников. '
                                    'Активный сеанс Examen будет завершён.', default='no', parent=self.root):
                self.start_participant_job('template')

        def prepare_participant(self):
            def ready(data):
                self.show_participant_copies(data)
                if not data['template']:
                    self.save_participant_template()
                    return
                if messagebox.askyesno('Подготовка к новому участнику',
                                       'Работа предыдущего участника сохранена?\n\n'
                                       'Сеанс Examen будет завершён. Текущий профиль попадёт в закрытую резервную копию. '
                                       'Для следующего участника будет восстановлен эталон с действующими настройками станций ГИА.',
                                       default='no', parent=self.root):
                    self.start_participant_job('prepare')

            self.execute('Проверка эталона Examen…', lambda: self.read_participants('participant-list'), ready)

        def restore_participant(self):
            selection = self.participant_tree.selection()
            if not selection or selection[0] not in self.participant_rows:
                return
            if messagebox.askyesno('Восстановление участника',
                                    'Восстановить профиль из выбранной копии?\n\n'
                                    'Сеанс Examen будет завершён. Текущий профиль сохранится в новую копию, '
                                    'а настройки станций ГИА останутся актуальными.', default='no', parent=self.root):
                self.start_participant_job('restore', id=selection[0])

        def export_participant(self):
            selection = self.participant_tree.selection()
            if not selection or selection[0] not in self.participant_rows:
                return
            path = filedialog.asksaveasfilename(title='Сохранить файлы участника', defaultextension='.tar.gz',
                                                initialfile=f'Examen-{selection[0]}.tar.gz',
                                                filetypes=[('Архив профиля', '*.tar.gz')], parent=self.root)
            if path:
                self.execute('Выгрузка копии участника…', lambda: self.read_participants(
                    'participant-export', id=selection[0], path=path),
                    lambda _result: self.status.set('Архив участника сохранён.'))

        def build_file_backups(self, kind, title, columns):
            page = ttk.Frame(self.backup_tabs, padding=(0, 10, 0, 0))
            self.backup_tabs.add(page, text=title)
            buttons = ttk.Frame(page)
            buttons.pack(side='bottom', fill='x', pady=(7, 0))
            refresh = ttk.Button(buttons, text='Обновить', command=lambda: self.refresh_file_backups(kind))
            restore = ttk.Button(buttons, text='Восстановить…', command=lambda: self.restore_file_backup(kind))
            delete_all = ttk.Button(buttons, text='Удалить все…', command=lambda: self.delete_all_file_backups(kind),
                                    style='Danger.TButton')
            self.pack_action_rows(buttons, (refresh, restore, delete_all))
            card = ttk.Frame(page, padding=10, style='Card.TFrame')
            card.pack(fill='both', expand=True)
            summary = tk.StringVar()
            summary_label = ttk.Label(card, textvariable=summary, style='CardMuted.TLabel')
            summary_label.pack(side='bottom', anchor='w', pady=(7, 0))
            card.bind('<Configure>', lambda event: summary_label.configure(wraplength=max(1, event.width - 20)))
            table = ttk.Frame(card, style='Panel.TFrame')
            table.pack(fill='both', expand=True)
            columns = (*columns, ('size', 'Размер'))
            tree = ttk.Treeview(table, columns=[key for key, _ in columns], show='headings', selectmode='browse')
            for key, label in columns:
                tree.heading(key, text=label)
                tree.column(key, minwidth=85 if key == 'size' else 155, width=105 if key == 'size' else 190)
            self.place_scrollable_tree(table, tree)
            tree.bind('<<TreeviewSelect>>', lambda _event: self.update_buttons())
            self.file_backup_tables[kind] = page, tree, summary, {}, refresh, restore, delete_all

        def place_scrollable_tree(self, table, tree):
            table.columnconfigure(0, weight=1)
            table.rowconfigure(0, weight=1)
            tree.grid(row=0, column=0, sticky='nsew')
            vertical = ttk.Scrollbar(table, orient='vertical', command=tree.yview)
            vertical.grid(row=0, column=1, sticky='ns')
            horizontal = ttk.Scrollbar(table, orient='horizontal', command=tree.xview)
            horizontal.grid(row=1, column=0, sticky='ew')
            horizontal.grid_remove()

            def scroll_width(first, last):
                horizontal.set(first, last)
                if float(first) > 0 or float(last) < 1:
                    horizontal.grid()
                else:
                    horizontal.grid_remove()

            tree.configure(yscrollcommand=vertical.set, xscrollcommand=scroll_width)

        def refresh_file_backups(self, kind):
            self.execute('Подсчёт размера резервных копий…', lambda: self.file_backups.inventory(kind),
                         lambda entries: self.show_file_backups(kind, entries))

        def show_file_backups(self, kind, entries):
            self.update_disk_space()
            _, tree, summary, rows, *_ = self.file_backup_tables[kind]
            selected = tree.selection()
            tree.delete(*tree.get_children())
            rows.clear()
            for item in entries:
                rows[item['id']] = item
                columns = (item['date'], item['program']) if item['program'] else (item['date'],)
                tree.insert('', 'end', iid=item['id'], values=(*columns, backup_inventory.format_size(item.get('bytes'))))
            if selected and selected[0] in rows:
                tree.selection_set(selected[0])
            text = self.backup_usage_text(entries)
            if os.geteuid() == 0:
                text += '\nОткройте программу из учётной записи, которой принадлежат резервные копии.'
            summary.set(text)
            self.update_buttons()

        def delete_all_file_backups(self, kind):
            _, _, _, rows, *_ = self.file_backup_tables[kind]
            section = 'Копии рабочего стола' if kind == 'desktop' else 'Копии конфигураций ГИА'
            self.remove_all_copies(section, rows, lambda ids: self.read_recovery(
                'recovery-user-delete-backups', user=pwd.getpwuid(os.getuid()).pw_name, kind=kind, ids=ids,
                config=str(self.file_backups.config)), lambda _data: self.show_file_backups(kind, []),
                lambda: self.refresh_file_backups(kind))

        def restore_file_backup(self, kind):
            _, tree, _, rows, *_ = self.file_backup_tables[kind]
            selected = tree.selection()
            if not selected:
                return
            item = rows[selected[0]]
            stamp, date, program = item['stamp'], item['date'], item['program']
            subject = f'конфигурацию {program}' if program else 'рабочий стол'
            prompt = (f'Восстановить {subject} из копии от {date}?\n\n'
                      'Текущая версия будет сохранена в отдельную копию.')
            if program:
                prompt += '\n\nПеред восстановлением закройте эту программу.'
            if not messagebox.askokcancel('Восстановление',
                                          prompt, parent=self.root):
                return

            def done(saved):
                if saved:
                    self.append(f'Копия текущей версии сохранена в {saved}.')
                self.refresh_file_backups(kind)
                text = 'Конфигурация восстановлена из резервной копии.' if program else 'Рабочий стол восстановлен из резервной копии.'
                self.status.set(text)
                self.append(text)
                messagebox.showinfo('Восстановление завершено', text, parent=self.root)

            if os.geteuid() == 0:
                messagebox.showwarning('Восстановление', 'Откройте программу из нужной учётной записи.', parent=self.root)
                return
            self.execute(f'Восстанавливаем {subject}…', lambda: self.read_recovery(
                'recovery-user-backup', user=pwd.getpwuid(os.getuid()).pw_name, kind=kind, stamp=stamp,
                program=program, config=str(self.file_backups.config)), done,
                error_title='Не удалось восстановить резервную копию')

        def selection_backup(self):
            row = self.backup_tree.selection()
            return next((item for item in self.backup_rows if row and item['id'] == row[0]), None)

        def build_recovery(self, tab):
            self.recovery_tab = tab
            self.recovery_rows = {}
            self.recovery_requested = False
            self.tabs.add(tab, text='Восстановление')
            ttk.Label(tab, text='Восстановление', style='Title.TLabel').pack(anchor='w', pady=(0, 10))
            controls = ttk.Frame(tab)
            controls.pack(side='bottom', fill='x', pady=(7, 0))
            self.recovery_restore = ttk.Button(controls, text='Отменить выбранное действие…',
                                               command=lambda: self.undo_recovery(False), state='disabled')
            self.recovery_snapshot_button = ttk.Button(controls, text='Открыть системную копию…',
                                                       command=self.open_recovery_snapshot, state='disabled')
            self.pack_action_rows(controls, (ttk.Button(controls, text='Обновить', command=self.refresh_recovery),
                                  self.recovery_restore, ttk.Button(controls, text='Восстановить все настройки…',
                                                                    command=lambda: self.undo_recovery(True)),
                                  self.recovery_snapshot_button,
                                  ttk.Button(controls, text='Экспорт отмены…', command=self.export_recovery)))
            self.recovery_summary = tk.StringVar(value='Выберите действие, чтобы посмотреть способ отмены.')
            detail = ttk.Label(tab, textvariable=self.recovery_summary, style='Muted.TLabel', justify='left', wraplength=650)
            detail.pack(side='bottom', fill='x', pady=(7, 0))
            tab.bind('<Configure>', lambda event: detail.configure(wraplength=max(1, event.width - 18)))
            table = ttk.Frame(tab)
            table.pack(fill='both', expand=True)
            self.recovery_tree = ttk.Treeview(table, columns=('date', 'action', 'account', 'status'),
                                              show='headings', selectmode='browse')
            for key, label, width in (('date', 'Дата и время', 145), ('action', 'Действие', 290),
                                      ('account', 'Пользователь', 105), ('status', 'Состояние', 145)):
                self.recovery_tree.heading(key, text=label)
                self.recovery_tree.column(key, width=width, minwidth=75, stretch=key == 'action')
            self.place_scrollable_tree(table, self.recovery_tree)
            self.recovery_tree.bind('<<TreeviewSelect>>', lambda _event: self.show_recovery_selection())

        def read_recovery(self, action, **values):
            request = {'action': action, **values}
            if backup_session:
                return backup_session.request(request)
            args, env = admin_command('app', 'recovery', json.dumps(request, ensure_ascii=False))
            result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8')
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or 'Не удалось прочитать историю восстановления.')
            return json.loads(result.stdout)

        def recovery_selection(self):
            selected = self.recovery_tree.selection()
            return self.recovery_rows.get(selected[0], {}) if selected else {}

        def show_recovery_selection(self):
            entry = self.recovery_selection()
            available = entry.get('method') == 'direct' and not entry.get('undo')
            self.recovery_restore.configure(state='normal' if available else 'disabled')
            self.recovery_snapshot_button.configure(state='normal' if entry.get('snapshot') else 'disabled')
            details = {'direct': 'Доступна отмена с проверкой текущего состояния.', 'unchanged': 'Настройки не изменились.',
                       'snapshot': 'Для отмены используйте системную копию.',
                       'unavailable': 'Для точечной отмены этого действия нет сохранённого состояния.'}
            detail = 'Действие отменено.' if entry.get('undo') else details.get(entry.get('method'), '')
            if entry.get('problem'):
                detail += ' ' + entry['problem']
            if entry.get('snapshot'):
                detail += ' Доступность системной копии проверяется при открытии.'
            self.recovery_summary.set(detail or ('Выберите выполненное действие.' if self.recovery_rows else 'Записей пока нет.'))

        def refresh_recovery(self):
            def show(rows):
                selected = self.recovery_tree.selection()
                self.recovery_rows = {entry['id']: entry for entry in rows}
                self.recovery_tree.delete(*self.recovery_tree.get_children())
                states = {'success': 'Выполнено', 'warning': 'Предупреждение', 'error': 'Ошибка', 'started': 'Прервано'}
                for entry in rows:
                    state = 'Отменено' if entry.get('undo') else states.get(entry['status'], entry['status'])
                    stamp = datetime.fromisoformat(entry['time']).astimezone().strftime('%d.%m.%Y %H:%M:%S')
                    self.recovery_tree.insert('', 'end', iid=entry['id'], values=(stamp, RECOVERY_LABELS.get(entry['action'], entry['action']),
                                                                               entry.get('user') or '—', state))
                if selected and selected[0] in self.recovery_rows:
                    self.recovery_tree.selection_set(selected[0])
                self.show_recovery_selection()
                self.status.set('История восстановления обновлена.')

            self.execute('Чтение истории восстановления…', lambda: self.read_recovery('recovery-list'), show)

        def undo_recovery(self, all_settings):
            if self.busy or self.finalizing_network:
                return
            entry = self.recovery_selection()
            if not all_settings and (entry.get('method') != 'direct' or entry.get('undo')):
                return
            if all_settings:
                snapshot = entry.get('snapshot') or next((item['snapshot'] for item in self.recovery_rows.values()
                                                          if item.get('snapshot')), None)
                if snapshot:
                    use_snapshot = messagebox.askyesnocancel(
                        'Восстановить все настройки', 'Для подготовки сохранена системная копия. Открыть её?\n\n'
                        'Да — восстановление системы и /home из копии. Оно откатит и более поздние изменения.\n'
                        'Нет — точечная отмена доступных действий в обратном порядке.', default='cancel', parent=self.root)
                    if use_snapshot is None:
                        return
                    if use_snapshot:
                        self.open_recovery_snapshot(snapshot, restore=True)
                        return
                prompt = ('Отменить все действия, для которых доступно точечное восстановление? '
                          'Они будут обработаны от новых к старым. Для остальных действий откройте системную копию.')
            else:
                prompt = f'Отменить действие «{RECOVERY_LABELS.get(entry["action"], entry["action"])}»?'
            if not messagebox.askyesno('Восстановление', prompt, default='no', parent=self.root):
                return

            def done(report):
                restored = sum(item['ok'] is True for item in report)
                for item in report:
                    name = RECOVERY_LABELS.get(item['action'], item['action'])
                    detail = item['detail'] or 'Операция отменена.'
                    self.append(f'{name} · {detail}')
                summary = f'Отменено действий: {restored} из {len(report)}. Подробности в журнале.'
                if any(not item['ok'] for item in report):
                    messagebox.showwarning('Восстановление', summary, parent=self.root)
                else:
                    messagebox.showinfo('Восстановление', summary, parent=self.root)
                self.refresh_recovery()

            values = {'all': True} if all_settings else {'id': entry['id']}
            self.execute('Восстановление настроек…', lambda: self.read_recovery('recovery-undo', **values), done)

        def open_recovery_snapshot(self, snapshot=None, *, restore=False):
            snapshot = snapshot or self.recovery_selection().get('snapshot')
            if not snapshot:
                return

            def done(data):
                if not any(item['id'] == snapshot for item in data['copies']):
                    messagebox.showerror('Системная копия', 'Копия больше недоступна на этом компьютере.', parent=self.root)
                    return
                self.backups_requested = True
                self.show_backups(data)
                self.tabs.select(self.backups_tab)
                self.backup_tree.selection_set(snapshot)
                self.backup_tree.see(snapshot)
                self.update_backup_summary()
                self.update_buttons()
                if restore and self.backup_kind == 'btrfs':
                    self.confirm_restore()

            self.execute('Проверка системной копии…', lambda: self.read_system_backups('list'), done)

        def export_recovery(self):
            selected = self.recovery_selection()
            entries = [entry for entry in self.recovery_rows.values() if entry.get('method') == 'direct' and not entry.get('undo')]
            if not entries:
                messagebox.showinfo('Экспорт отмены', 'Нет действий с точечной отменой для экспорта.', parent=self.root)
                return
            if selected in entries:
                choice = messagebox.askyesnocancel('Экспорт отмены', 'Экспортировать только выбранный тип действия?\n\n'
                                                    'Да — выбранный тип. Нет — все доступные типы действий.', parent=self.root)
                if choice is None:
                    return
                if choice:
                    entries = [selected]
            path = filedialog.asksaveasfilename(title='Экспорт профиля отмены', initialfile='dno_prepare_gia_undo.json',
                                               defaultextension='.json', filetypes=[('Профиль отмены', '*.json')], parent=self.root)
            if path:
                actions = list(dict.fromkeys(entry['action'] for entry in entries))
                try:
                    btrfs_backups.write_json(Path(path), {'version': 1, 'mode': 'undo', 'actions': actions})
                except OSError as error:
                    messagebox.showerror('Экспорт отмены', str(error), parent=self.root)
                else:
                    self.status.set('Профиль отмены сохранён.')

        def read_system_backups(self, action, **values):
            request = {'action': action, **values}
            if backup_session:
                return backup_session.request(request)
            args, env = admin_command('app', 'backups', json.dumps(request, ensure_ascii=False))
            result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                    encoding='utf-8', errors='replace')
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or 'Операция с резервными копиями отменена.')
            return json.loads(result.stdout)

        def check_restore_outcomes(self, job_id=None, deadline=0):
            def work():
                try:
                    data = self.read_system_backups('restore-results', participant_only=job_id is not None)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    self.post_event(('log', f'Результат восстановления не получен. {error}'))
                    data = {}
                self.post_event(('restore-outcomes', data, job_id, deadline))

            threading.Thread(target=work, daemon=True).start()

        def show_restore_outcomes(self, data, job_id, deadline):
            if self.closing.is_set():
                return
            if self.root.grab_current() is not None:
                self.root.after(350, self.show_restore_outcomes, data, job_id, deadline)
                return
            if data.get('system_error'):
                self.append(f'Результат системного восстановления не получен. {data["system_error"]}')
            system = data.get('system') or {}
            state = system.get('status')
            if state == 'booted':
                self.restore_notice('system', system['id'], True, 'Система и /home успешно восстановлены из копии.')
            elif state in ('aborted', 'interrupted'):
                self.restore_notice('system', system['id'], False,
                                    'Системное восстановление не завершилось. Подробности в разделе «Резервные копии».')

            participant = data.get('participant') or {}
            if participant.get('action') == 'restore' and participant.get('state') in ('success', 'error'):
                if not job_id or participant.get('id') == job_id:
                    self.restore_notice('participant', participant.get('id') or participant['date'],
                                        participant['state'] == 'success', participant['detail'])
                    return
            if not job_id and participant.get('action') == 'restore' and participant.get('state') == 'running':
                job_id = participant.get('id')
                deadline = time.monotonic() + 1900
            if job_id and time.monotonic() < deadline:
                self.root.after(2000, self.check_restore_outcomes, job_id, deadline)
            elif job_id:
                messagebox.showwarning('Результат восстановления', 'Последний результат недоступен. '
                                       'Проверьте вкладку «Копии участников».', parent=self.root)

        def restore_notice(self, source, key, success, detail):
            if self.restore_notices.get(source) == key:
                return
            self.restore_notices[source] = key
            try:
                btrfs_backups.write_json(self.restore_notice_path, self.restore_notices)
            except OSError as error:
                self.append(f'Не удалось сохранить отметку об уведомлении. {error}')
            self.append(detail)
            if success:
                messagebox.showinfo('Восстановление завершено', detail, parent=self.root)
            else:
                messagebox.showerror('Восстановление не завершено', detail, parent=self.root)

        def choose_system_backup(self, estimate, allow_skip, keep_one=None, *, confirmed=False):
            ext4 = estimate['kind'] == 'ext4'
            detail = (estimate.get('problem') or (ext4_backups.estimate_message(estimate) if ext4 else
                      'Сохранить снимки Btrfs системы (/) и /home?'))
            if not estimate['fits']:
                if 'problem' in estimate:
                    message = detail
                elif ext4:
                    message = detail + '\n\nНедостаточно места для архива.'
                else:
                    message = 'Системная копия для этой разметки недоступна.'
                if allow_skip and messagebox.askyesno('Системная копия', message + '\n\nПродолжить без системной копии?',
                                                       parent=self.root):
                    return {'system_backup': False}
                if not allow_skip:
                    messagebox.showwarning('Системная копия', message, parent=self.root)
                return None
            if not confirmed and allow_skip:
                choice = messagebox.askyesnocancel('Системная копия', detail + '\n\nДа — создать копию. Нет — продолжить без неё.',
                                                    parent=self.root)
                if choice is not True:
                    return {'system_backup': False} if choice is False else None
            elif not confirmed:
                prompt = detail + '\n\nСоздать файловый архив?' if ext4 else detail
                if not messagebox.askokcancel('Системная копия', prompt, parent=self.root):
                    return None
            if ext4 and estimate['large'] and keep_one is None:
                keep_one = messagebox.askyesno('Хранение системных копий',
                                               'Архив большой. Оставить только одну копию? Старые архивы будут удалены '
                                               'после успешной проверки нового. Выберите «Нет», чтобы оставить все.',
                                               parent=self.root)
            return {'system_backup': True, 'keep_one_backup': ext4 and keep_one is True}

        def create_system_backup(self):
            def done(estimate):
                choice = self.choose_system_backup(estimate, allow_skip=False)
                if choice is not None:
                    self.append(ext4_backups.estimate_message(estimate) if estimate['kind'] == 'ext4'
                                else 'Создание снимков Btrfs для / и /home.')
                    self.backup_request('create', keep_one_backup=choice['keep_one_backup'])

            self.execute('Проверка места для системной копии…',
                         lambda: self.read_system_backups('system-backup-plan'), done)

        def backup_request(self, action, **values):
            if self.busy:
                return
            if action == 'list':
                self.backups_requested = True
            labels = {'list': 'Чтение системных копий…', 'create': 'Создание системной копии…',
                      'restore': 'Подготовка восстановления Btrfs…', 'delete': 'Удаление системной копии…'}

            def done(data):
                self.show_backups(data)
                if action == 'restore':
                    text = 'Снимки успешно подготовлены. Изменения вступят в силу после перезагрузки.'
                    self.status.set(text)
                    self.append(text)
                    if messagebox.askyesno('Восстановление подготовлено', text + '\n\nПерезагрузить компьютер сейчас?', parent=self.root):
                        reboot = (lambda: backup_session.request({'action': 'reboot'})) if backup_session else (lambda: self.stream('app', 'reboot'))
                        self.execute('Запрос на перезагрузку…', reboot,
                                     lambda code: self.action_done('Перезагрузка', code), True)
                elif action == 'create':
                    message = 'Создана резервная копия системы и /home.'
                    self.status.set(message)
                    self.append(message)
                elif action == 'delete':
                    self.append('Резервная копия удалена.\n')

            self.execute(labels[action], lambda: self.read_system_backups(action, **values), done,
                         error_title='Не удалось восстановить системную копию' if action == 'restore' else 'Ошибка')

        def show_backups(self, data):
            self.update_disk_space()
            self.backup_rows = data['copies']
            self.backup_kind = data.get('kind', 'btrfs')
            ext4 = self.backup_kind == 'ext4'
            self.backup_tree.heading('volumes', text='Состав' if ext4 else 'Подтома')
            self.backup_tree.heading('reason', text='Источник' if ext4 else 'Создание')
            self.backup_tree.heading('size', text='Размер' if ext4 else 'Объём данных')
            self.backup_status = data['status']
            self.backup_problem = data['problem']
            self.backup_audit = data['audit']
            selected = self.backup_tree.selection()
            self.backup_tree.delete(*self.backup_tree.get_children())
            for item in self.backup_rows:
                date = self.copy_date(item)
                self.backup_tree.insert('', 'end', iid=item['id'], values=(date, item.get('contents', '/ и /home'), item['reason'],
                                                                           backup_inventory.format_size(item.get('bytes'))))
            if selected and self.backup_tree.exists(selected[0]):
                self.backup_tree.selection_set(selected[0])
            self.update_backup_summary()
            self.status.set('Список резервных копий обновлён')

        def update_backup_summary(self):
            details = {'restart': 'Восстановление подготовлено. Чтобы применить его, перезагрузите компьютер.',
                       'interrupted': 'Обнаружено прерванное восстановление. Сведения доступны в журнале Btrfs.'}
            selected = self.selection_backup() or {}
            report = details.get(self.backup_status)
            if not report and selected:
                problem = selected.get('restore_problem') or self.backup_problem
                date = self.copy_date(selected)
                if self.backup_kind == 'ext4':
                    report = f'Копию от {date} можно восстановить из среды восстановления.'
                elif problem:
                    report = f'Копия от {date} недоступна для восстановления. {problem}'
                elif selected.get('restore_kernel'):
                    report = f'Копия от {date} прошла проверку совместимости с ядром {selected["restore_kernel"]}.'
            if not report:
                report = self.backup_problem
            usage = self.backup_usage_text(self.backup_rows, logical=self.backup_kind == 'btrfs')
            self.backup_summary.set(usage + ('\n' + report if report else ''))

        @staticmethod
        def backup_usage_text(rows, *, logical=False):
            if not rows:
                return 'Резервных копий пока нет.'
            size = backup_inventory.total(row.get('bytes') for row in rows)
            label = 'Общий объём данных' if logical else 'Общий размер'
            text = f'Копий: {len(rows)} · {label.lower()}: {backup_inventory.format_size(size)}'
            if logical:
                text += '\nСнимки Btrfs могут использовать общие блоки. Освобождаемое место может отличаться.'
            return text

        def remove_all_copies(self, section, rows, operation, apply, refresh):
            if self.busy or not rows:
                return
            ids = list(rows)
            if not messagebox.askyesno('Удалить все резервные копии', f'Удалить все копии в разделе «{section}»?\n\n'
                                        f'Будет удалено копий: {len(ids)}. Отменить удаление нельзя.',
                                        icon='warning', default='no', parent=self.root):
                return

            def done(result):
                apply(result)
                text = f'Удалено копий: {result["deleted"]}. Раздел «{section}».'
                self.status.set(text)
                self.append(text)

            self.execute('Удаление резервных копий…', lambda: operation(ids), done,
                         error_title='Не удалось удалить все резервные копии', on_error=refresh)

        def delete_all_system_backups(self):
            self.remove_all_copies('Системные копии', {row['id']: row for row in self.backup_rows},
                                   lambda ids: self.read_system_backups('delete-all', ids=ids),
                                   self.show_backups, lambda: self.backup_request('list'))

        @staticmethod
        def copy_date(copy):
            return datetime.fromisoformat(copy['date']).astimezone().strftime('%d.%m.%Y  %H:%M:%S')

        def confirm_restore(self):
            copy = self.selection_backup()
            if not copy or self.backup_problem or copy.get('restore_problem'):
                return
            dialog = tk.Toplevel(self.root)
            dialog.title('Восстановить резервную копию')
            dialog.configure(background=colors['bg'])
            dialog.transient(self.root)
            dialog.resizable(False, False)
            content = ttk.Frame(dialog, padding=20)
            content.pack(fill='both', expand=True)
            ttk.Label(content, text='Восстановление / и /home', style='Title.TLabel').pack(anchor='w')
            kernel = copy.get('restore_kernel')
            boot_message = f'Проверена совместимость с ядром {kernel}.\n' if kernel else ''
            ttk.Label(content, text=f'Будет использована копия от {self.copy_date(copy)}. Изменения вступят в силу после перезагрузки.\n'
                                   f'{boot_message}\n'
                                   'Создать резервную копию текущего состояния перед восстановлением?',
                      wraplength=565, justify='left', style='Muted.TLabel').pack(anchor='w', pady=(10, 16))
            buttons = ttk.Frame(content)
            buttons.pack(fill='x')

            def proceed(preserve):
                dialog.destroy()
                check = {'expected_kernel': kernel} if kernel else {}
                self.backup_request('restore', id=copy['id'], preserve=preserve, **check)

            primary = ttk.Button(buttons, text='Создать копию и восстановить', command=lambda: proceed(True), style='Action.TButton')
            primary.pack(side='left', padx=(0, 7))
            ttk.Button(buttons, text='Восстановить без копии', command=lambda: proceed(False)).pack(side='left', padx=(0, 7))
            ttk.Button(buttons, text='Отмена', command=dialog.destroy).pack(side='left')
            dialog.bind('<Escape>', lambda _event: dialog.destroy())
            dialog.update_idletasks()
            left = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
            top = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_reqheight()) // 2
            dialog.geometry(f'+{max(0, left)}+{max(0, top)}')
            dialog.grab_set()
            primary.focus_set()

        def confirm_backup_delete(self):
            copy = self.selection_backup()
            target = 'архив' if self.backup_kind == 'ext4' else 'оба снимка'
            if copy and messagebox.askyesno('Удалить резервную копию',
                                           f'Удалить {target} из копии от {self.copy_date(copy)}?',
                                           icon='warning', default='no', parent=self.root):
                self.backup_request('delete', id=copy['id'])

        def build_log(self, tab):
            self.log_tab = tab
            self.tabs.add(tab, text='Журнал')
            header = ttk.Frame(tab)
            header.pack(fill='x', pady=(0, 11))
            ttk.Label(header, text='Журнал', style='Title.TLabel').pack(side='left')
            ttk.Button(header, text='Сохранить журнал…', command=self.save_log, style='Action.TButton').pack(side='right')
            self.add_log_view(tab, 20)

        def add_log_view(self, parent, height):
            view = ttk.Frame(parent)
            view.pack(fill='both', expand=True)
            log = tk.Text(view, wrap='word', state='disabled', relief='flat', padx=9, pady=6, height=height,
                          font=('monospace', 9), background=colors['field'], foreground=colors['text'],
                          selectbackground=colors['selected'], highlightthickness=0)
            scroll = ttk.Scrollbar(view, orient='vertical', command=log.yview)
            log.config(yscrollcommand=scroll.set)
            log.pack(side='left', fill='both', expand=True)
            scroll.pack(side='right', fill='y')
            self.log_widgets.append(log)

        def open_log(self):
            logger = logging.getLogger('dno-gia.application')
            logger.setLevel(logging.INFO)
            logger.propagate = False
            state = self.state_dir
            log_path = state / f'gia-{datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}.log'
            try:
                state.mkdir(mode=0o700, parents=True, exist_ok=True)
                handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=2, encoding='utf-8', delay=True)
                handler.setFormatter(logging.Formatter('%(asctime)s  %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
                logger.addHandler(handler)
            except OSError:
                log_path = None
            return logger, log_path

        def log_tail(self, complete=False):
            if not self.log_path:
                return ''
            def order(path):
                name, _, rotation = path.name.partition('.log')
                return name, -int(rotation[1:] or 0)

            files = sorted(self.log_path.parent.glob('gia-*.log'), reverse=True)[:6]
            retained = [log for base in files for log in (base, Path(str(base) + '.1'), Path(str(base) + '.2')) if log.is_file()]
            result = []
            for path in sorted(retained, key=order):
                try:
                    with path.open('rb') as stream:
                        if not complete:
                            stream.seek(max(0, path.stat().st_size - 28_000))
                        result.append(stream.read().decode('utf-8', errors='replace'))
                except OSError:
                    continue
            return ''.join(result)

        def save_log(self):
            name = filedialog.asksaveasfilename(title='Сохранить журнал', initialfile=f'DNO-GIA-{datetime.now():%Y-%m-%d}.log',
                                                defaultextension='.log', filetypes=[('Журнал', '*.log'), ('Все файлы', '*')],
                                                parent=self.root)
            if not name:
                return
            log = self.log_tail(complete=True) or self.log_widgets[-1].get('1.0', 'end-1c')
            if self.backup_audit:
                log += '\nЖурнал операций Btrfs (UTC)\n' + self.backup_audit
            try:
                Path(name).write_text(log, encoding='utf-8')
            except OSError as error:
                messagebox.showerror('Не удалось сохранить журнал', str(error), parent=self.root)
            else:
                self.status.set(f'Журнал сохранён: {Path(name).name}')

        def selected(self):
            rows = self.tree.selection()
            return self.devices[int(rows[0])] if rows and int(rows[0]) < len(self.devices) else None

        def update_buttons(self):
            device = self.selected()
            blocked = self.busy or self.testing_environments or self.finalizing_network
            for button in (self.search, self.backup_refresh, self.sync_clock, self.kernel_update):
                button.configure(state='disabled' if blocked else 'normal')
            self.restore_internet.configure(state='disabled' if blocked or self.checking or self.waiting_for_internet
                                            else 'normal')
            self.check_again.configure(state='disabled' if self.checking or self.waiting_for_internet else 'normal')
            preparing_blocked = blocked or self.pending_network or self.waiting_for_internet
            network_blocked = preparing_blocked or self.scanner_process or self.host_flags.get('network')
            self.disable_internet.configure(state='disabled' if network_blocked else 'normal')
            self.timer_button.configure(state='disabled' if preparing_blocked or self.checking or self.scanner_process else 'normal')
            for index, enabled in enumerate((not network_blocked, not network_blocked, self.host_flags.get('network'),
                                             self.host_flags.get('network_until'))):
                self.timer_menu.entryconfigure(index, state='normal' if enabled else 'disabled')
            for button in (self.start, self.preparation_menu, self.reboot):
                button.configure(state='disabled' if preparing_blocked else 'normal')
            for button in (self.prepare_scanner, self.scanner_setup, self.scanner_refresh):
                button.configure(state='disabled' if blocked or self.scanner_process else 'normal')
            has_dialog = self.environment_dialog is not None and self.environment_dialog.winfo_exists()
            can_open_checks = self.testing_environments or (self.available_environments and (has_dialog or not blocked))
            self.check_programming.configure(state='normal' if can_open_checks else 'disabled')
            self.update_environment_actions()
            can_change_backups = not blocked and self.backup_status not in {'restart', 'interrupted'}
            selected_backup = self.selection_backup()
            self.update_backup_summary()
            self.backup_create.configure(state='normal' if can_change_backups else 'disabled')
            self.backup_delete.configure(state='normal' if can_change_backups and selected_backup else 'disabled')
            self.backup_delete_all.configure(state='normal' if can_change_backups and self.backup_rows else 'disabled')
            self.backup_restore.configure(state='normal' if can_change_backups and selected_backup and not self.backup_problem
                                          and not selected_backup.get('restore_problem')
                                          and self.backup_kind != 'ext4'
                                          else 'disabled')
            for button in (self.crypto_archive_button, self.crypto_key_button):
                button.configure(state='disabled' if preparing_blocked else 'normal')
            can_stop = (self.preparing and not self.stop_requested and not self.crypto_installing) or self.pending_network
            self.stop_preparation.configure(state='normal' if can_stop and not self.applying_network else 'disabled')
            for _, tree, _, rows, refresh, restore, delete_all in self.file_backup_tables.values():
                refresh.configure(state='disabled' if blocked else 'normal')
                restore.configure(state='normal' if not blocked and tree.selection() and os.geteuid() != 0 else 'disabled')
                delete_all.configure(state='normal' if not blocked and rows and os.geteuid() != 0 else 'disabled')
            self.start_selected.configure(state='normal' if not preparing_blocked and self.available_manual_selection()
                                          else 'disabled')
            self.clear_manual.configure(state='normal' if self.manual_selection() or self.manual_backup.get() else 'disabled')
            participant_selected = bool(self.participant_tree.selection())
            self.next_participant.configure(state='disabled' if preparing_blocked else 'normal')
            self.participant_template_button.configure(state='disabled' if preparing_blocked else 'normal')
            self.participant_delete_all.configure(state='normal' if not preparing_blocked and self.participant_rows
                                                 and not self.participant_job_running else 'disabled')
            for button in (self.participant_restore, self.participant_export):
                button.configure(state='normal' if participant_selected and not preparing_blocked else 'disabled')
            can_add = bool(device and not device.queue and not blocked)
            self.add.configure(state='normal' if can_add else 'disabled')
            self.printer_test.configure(state='normal' if device and device.queue and not blocked else 'disabled')
            self.as_default.configure(state='normal' if can_add else 'disabled')
            profile = printers.recipe(device) if device else None
            if not device:
                detail = ''
            elif device.queue:
                detail = f'Очередь {device.queue} уже настроена.'
            elif printers.m402dne(device):
                detail = profile.note
            elif printers.scheme(device.uri) in printers.IPP:
                detail = 'Рекомендуется IPP Everywhere. CUPS создаст постоянную очередь печати.'
            else:
                detail = profile.note or 'CUPS подберёт драйвер по модели и возможностям устройства.'
                if profile.packages:
                    detail += ' При необходимости: ' + ', '.join(profile.packages) + '.'
            self.detail.set(detail)

        def display_log(self, text):
            for log in self.log_widgets:
                log.configure(state='normal')
                log.insert('end', text)
                log.see('end')
                log.configure(state='disabled')

        def update_preparation_timer(self, running=True):
            seconds = int(time.monotonic() - self.preparation_started)
            hours, remaining = divmod(seconds, 3600)
            minutes, seconds = divmod(remaining, 60)
            self.preparation_elapsed.set(f'Время {hours:02}:{minutes:02}:{seconds:02}')
            if running:
                self.preparation_timer = self.root.after(500, self.update_preparation_timer)

        def finish_preparation_timer(self):
            if self.preparation_started is None:
                return
            self.root.after_cancel(self.preparation_timer)
            self.update_preparation_timer(running=False)
            self.preparation_timer = None
            self.preparation_started = None
            duration = self.preparation_elapsed.get().split(' ', 1)[1]
            self.append(f'Длительность подготовки — {duration}.')

        def append(self, line):
            for entry in line.strip('\n').splitlines():
                self.logger.info('%s', entry)
                self.display_log(f'{datetime.now():%H:%M:%S}  {entry}\n')

        def execute(self, label, operation, callback, show_log=False, determinate=False, initial_percent=0, *,
                    error_title='Ошибка', on_error=None):
            if self.busy or self.finalizing_network:
                return
            self.busy = True
            self.preparing = determinate
            self.stop_requested = False
            self.completed_percent = initial_percent
            self.status.set(label)
            self.progress.configure(mode='determinate' if determinate else 'indeterminate', value=initial_percent)
            self.progress_percent.set(f'{initial_percent} %' if determinate else '')
            self.current_task.set('Ожидание запуска' if determinate else '')
            if not determinate:
                self.progress.start(14)
            self.update_buttons()
            self.append(f'\n{label}\n')
            if show_log:
                self.tabs.select(self.log_tab)

            def work():
                try:
                    result = operation()
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    self.post_event(('error', str(exc), error_title, on_error))
                else:
                    self.post_event(('done', callback, result))

            threading.Thread(target=work, daemon=True).start()

        def post_event(self, event):
            with self.events_lock:
                if self.events_writer is None:
                    return
                self.events.put(event)
                try:
                    os.write(self.events_writer, b'\0')
                except BlockingIOError:
                    pass  # An existing notification already makes the pipe readable.

        def close_events(self, event):
            if event.widget is self.root:
                with self.events_lock:
                    self.root.deletefilehandler(self.events_reader)
                    os.close(self.events_reader)
                    os.close(self.events_writer)
                    self.events_writer = None

        def dispatch_events(self, reader, _mask):
            # On МОС, Tk can receive file events even when a backwards clock step delays its timers.
            # Suspend dispatch during modal dialogs to keep another callback from consuming the same queue.
            self.root.deletefilehandler(reader)
            try:
                while os.read(reader, 4096):
                    pass
            except BlockingIOError:
                pass
            try:
                self.poll()
            finally:
                if self.events_writer is not None:
                    self.root.createfilehandler(reader, tk.READABLE, self.dispatch_events)

        def poll(self):
            while True:
                try:
                    kind, *values = self.events.get_nowait()
                except queue.Empty:
                    break
                if kind == 'log':
                    self.append(values[0])
                    continue
                if kind == 'progress':
                    completed, total, task = values
                    self.completed_percent = completed * 100 // total
                    self.progress.configure(value=self.completed_percent)
                    self.progress_percent.set(f'{self.completed_percent} %')
                    self.current_task.set(task)
                    continue
                if kind.startswith('check-'):
                    self.update_diagnostics(kind, *values)
                    continue
                if kind == 'app-update-result':
                    self.show_update_result(*values)
                    continue
                if kind == 'app-update-installed':
                    self.show_installed_update(*values)
                    continue
                if kind == 'restore-outcomes':
                    self.show_restore_outcomes(*values)
                    continue
                if kind == 'internet-after-restore':
                    self.finish_internet_probe(values[0])
                    continue
                if kind == 'license-state':
                    self.show_license_state(values[0])
                    continue
                if kind == 'scanner-done':
                    self.scanner_process = None
                    self.update_buttons()
                    self.check_readiness()
                    continue
                self.busy = False
                if self.preparing:
                    self.current_task.set('')
                else:
                    self.progress.stop()
                    self.progress.configure(mode='determinate', value=0)
                self.preparing = False
                if kind == 'error':
                    self.finish_preparation_timer()
                    self.applying_network = False
                    self.status.set('Операция завершилась с ошибкой. Подробности в журнале.')
                    self.append(values[0] + '\n')
                    messagebox.showerror(values[1] if len(values) > 1 else 'Ошибка', values[0], parent=self.root)
                    if len(values) > 2 and values[2]:
                        self.root.after_idle(values[2])
                else:
                    callback, result = values
                    callback(result)
                if self.pending_network and not self.busy:
                    self.show_pending_network_progress()
                self.update_buttons()
                self.highlight_section()

        def check_readiness(self, online=None):
            if self.waiting_for_internet:
                return
            if self.checking:
                self.check_pending = True
                return
            self.checking = True
            self.check_again.state(['disabled'])
            self.check_results.clear()
            self.station_version_checks.clear()
            self.update_readiness_labels()
            self.append('Проверка готовности к экзаменам…')

            def work():
                def check(key, operation):
                    self.post_event(('check-result', key, diagnostics.attempt(operation)))

                try:
                    host = backup_session.request({'action': 'host-state'}) if backup_session else setup_actions.host_state()
                    self.post_event(('check-host', host))
                except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
                    self.post_event(('log', f'Настройки компьютера: {error}'))
                try:
                    if backup_session:
                        license_state = backup_session.request({'action': 'cryptopro-status'})
                    else:
                        license_state = dict(cryptopro_license.status(), packages=cryptopro_license.installed_packages())
                    self.post_event(('license-state', license_state))
                except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
                    self.post_event(('log', f'Статус КриптоПро: {error}'))
                try:
                    check('time', setup_actions.time_synchronized)
                    access = online if online is not None else diagnostics.attempt(diagnostics.internet)
                    self.post_event(('check-result', 'internet', access))
                    snapshot = None
                    try:
                        snapshot = station_versions.audit(access[0] is True)
                        self.post_event(('check-station-versions', station_versions.readiness(snapshot)))
                    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
                        self.post_event(('log', f'Сверка версий станций: {error}'))
                    check('printer', diagnostics.configured_printer)
                    check('power', diagnostics.power_saving)
                    try:
                        installed, satisfied = diagnostics.inventory()
                    except (RuntimeError, OSError, ImportError, subprocess.SubprocessError) as error:
                        self.post_event(('log', f'Пакеты: {error}.\n'))
                        self.post_event(('check-inventory', None, {}))
                    else:
                        self.post_event(('check-inventory', satisfied, installed))
                    check('repos', diagnostics.repositories)
                    check('scanner', scanner.status)
                finally:
                    self.post_event(('check-done',))

            threading.Thread(target=work, daemon=True).start()

        def update_diagnostics(self, kind, *values):
            if kind == 'check-done':
                self.checking = False
                self.update_disk_space()
                if self.closing.is_set() and not self.testing_environments:
                    self.root.after_idle(self.root.destroy)
                    return
                if self.check_pending:
                    self.check_pending = False
                    self.check_readiness()
                elif self.finalizing_network:
                    self.apply_final_network()
            elif kind == 'check-inventory':
                self.satisfied_packages, installed = values
                satisfied = self.satisfied_packages or set()
                versions = console.environment_versions(satisfied, installed)
                for name in tuple(self.environment_results):
                    if name not in versions or self.environment_versions.get(name) != versions[name]:
                        self.environment_results.pop(name)
                for name, version in versions.items():
                    record = self.environment_history.get(name)
                    if (record and record.versions == version and name not in self.environment_results
                            and name not in self.testing_environment_names):
                        self.environment_results[name] = record.state, record.detail
                for name, version in list(self.opened_environments.items()):
                    if version != versions.get(name):
                        self.opened_environments.pop(name)
                self.available_environments = set(versions)
                self.environment_versions = versions
            elif kind == 'check-station-versions':
                self.station_version_checks = values[0]
            elif kind == 'check-host':
                self.host_flags = values[0]
                for action, flag in CONDITIONAL_ACTIONS.items():
                    if self.host_flags.get(flag):
                        self.option_buttons[action].pack(anchor='w', pady=2)
                    else:
                        self.option_buttons[action].pack_forget()
            elif kind == 'check-env-done':
                cancelled = values[0]
                self.testing_environments = False
                if cancelled:
                    for name in self.testing_environment_names:
                        record = self.environment_history.get(name)
                        if record and record.versions == self.environment_versions.get(name):
                            self.environment_results.setdefault(name, (record.state, record.detail))
                self.testing_environment_names.clear()
                if self.environment_updates:
                    try:
                        ide_checks.save_history(self.environment_history_path, self.environment_updates)
                    except (OSError, ValueError) as error:
                        self.append(f'Не удалось сохранить историю проверки сред: {error}')
                    else:
                        self.environment_updates.clear()
                if self.closing.is_set() and not self.checking:
                    self.root.after_idle(self.root.destroy)
                    return
                status = 'Проверка остановлена.' if cancelled else 'Проверка завершена.'
                self.environment_status.set(status)
                if cancelled:
                    self.append(status)
            else:
                key, result = values[:2]
                if kind == 'check-env':
                    if self.environment_versions.get(key) != values[2]:
                        return
                    self.environment_results[key] = result
                    state, detail = result
                    if state is not None:
                        record = ide_checks.EnvironmentResult(values[2], datetime.now().astimezone(), state, detail)
                        self.environment_history[key] = record
                        self.environment_updates[key] = record
                    if result[0] is True:
                        self.opened_environments.pop(key, None)
                else:
                    self.check_results[key] = result
                if key == 'internet' and not self.startup_update_checked:
                    self.startup_update_checked = True
                    if result[0] is True:
                        self.check_for_update(automatic=True)
                if key == 'scanner':
                    self.scanner_summary.configure(text=result[1])
                names = {'internet': 'Интернет', 'repos': 'Репозитории МОС', 'printer': 'Принтер',
                         'power': 'Энергосбережение', 'scanner': 'Сканеры'}
                self.append(f'{names.get(key, key)}: {result[1]}')
            self.update_readiness_labels()
            self.update_environment_rows()
            self.update_buttons()

        def open_environment_checks(self):
            if self.environment_dialog is None or not self.environment_dialog.winfo_exists():
                self.environment_dialog = tk.Toplevel(self.root)
                self.environment_dialog.title('Проверка сред программирования')
                self.environment_dialog.protocol('WM_DELETE_WINDOW', self.environment_dialog.withdraw)
                width = min(910, self.root.winfo_screenwidth() - 32)
                height = min(585, self.root.winfo_screenheight() - 96)
                self.environment_dialog.geometry(f'{width}x{height}')
                panel = ttk.Frame(self.environment_dialog, padding=12)
                panel.pack(fill='both', expand=True)
                ttk.Label(panel, text='Проверка сред программирования', style='Title.TLabel').pack(anchor='w', pady=(0, 5))
                self.environment_count = ttk.Label(panel)
                self.environment_count.pack(anchor='w', pady=(0, 3))
                self.environment_totals = ttk.Label(panel, style='Muted.TLabel', wraplength=width - 32)
                self.environment_totals.pack(anchor='w', pady=(0, 9))
                panel.bind('<Configure>', lambda event: self.environment_totals.configure(wraplength=max(1, event.width - 28)))
                controls = ttk.Frame(panel)
                controls.pack(side='bottom', fill='x', pady=(5, 0))
                self.environment_status = tk.StringVar(value='Нажмите «Начать проверку».')
                ttk.Label(panel, textvariable=self.environment_status, style='Muted.TLabel').pack(
                    side='bottom', anchor='w', pady=(7, 0))
                table = ttk.Frame(panel)
                table.pack(fill='both', expand=True)
                self.environment_table = ttk.Treeview(table, columns=('name', 'state', 'detail'), show='headings',
                                                      selectmode='browse', style='Environment.Treeview')
                self.environment_table_font = font.Font(font=ttk.Style().lookup('Environment.Treeview', 'font'))
                for tag, _, background, foreground, _ in environment_colors.values():
                    self.environment_table.tag_configure(tag, background=background, foreground=foreground)
                self.environment_table.bind('<<TreeviewSelect>>', lambda _event: self.update_environment_actions())
                for key, title, width in (('name', 'Среда или инструмент', 215), ('state', 'Заключение', 150),
                                          ('detail', 'Подробности', 480)):
                    self.environment_table.heading(key, text=title)
                    self.environment_table.column(key, width=width, stretch=key == 'detail', minwidth=width)
                scrollbar = ttk.Scrollbar(table, orient='vertical', command=self.environment_table.yview)
                horizontal = ttk.Scrollbar(table, orient='horizontal', command=self.environment_table.xview)
                horizontal.pack(side='bottom', fill='x')
                scrollbar.pack(side='right', fill='y')
                self.environment_table.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
                self.environment_table.pack(side='left', fill='both', expand=True)
                self.open_environment_button = ttk.Button(controls, text='Открыть программу', command=self.open_environment)
                self.open_environment_button.grid(row=1, column=0, padx=(0, 7), pady=(5, 0), sticky='w')
                self.open_environment_button.grid_remove()
                self.recheck_environment_button = ttk.Button(controls, text='Перепроверить программу',
                                                             command=self.recheck_environment)
                self.recheck_environment_button.grid(row=1, column=1, pady=(5, 0), sticky='w')
                self.recheck_environment_button.grid_remove()
                self.check_all_environments = ttk.Button(controls, text='Начать проверку', command=self.check_environments,
                                                         style='Action.TButton')
                self.check_all_environments.grid(row=0, column=0, padx=(0, 7), sticky='w')
                self.stop_environment_button = ttk.Button(controls, text='Остановить проверку', command=self.stop_environment_checks)
                self.stop_environment_button.grid(row=0, column=1, sticky='w')
                self.update_environment_rows()
            self.environment_dialog.deiconify()
            self.environment_dialog.lift()

        def check_environments(self, only=None):
            if self.testing_environments or self.busy or self.finalizing_network:
                return
            names = [name for name in diagnostics.TEST_PACKAGES
                     if name in self.available_environments and (only is None or name == only)]
            if not names:
                return
            self.open_environment_checks()
            self.environment_status.set(f'Проверяется {only}…' if only else 'Выполняются проверки установленных сред…')
            self.environment_cancel.clear()
            self.testing_environments = True
            self.testing_environment_names = set(names)
            versions = self.environment_versions.copy()
            for name in names:
                self.environment_results.pop(name, None)
            self.update_environment_rows()
            self.update_readiness_labels()
            self.update_buttons()

            def cancelled():
                return self.environment_cancel.is_set() or self.closing.is_set()

            def work():
                def report(name, state, detail):
                    self.post_event(('check-env', name, (state, detail), versions[name]))
                try:
                    ide_checks.run_checks(names, report, cancelled)
                except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                    self.post_event(('log', f'Проверка сред: {error}'))
                finally:
                    self.post_event(('check-env-done', cancelled()))

            threading.Thread(target=work, daemon=True).start()

        def stop_environment_checks(self):
            if self.testing_environments and not self.environment_cancel.is_set():
                self.environment_cancel.set()
                self.environment_status.set('Остановка проверки…')
                self.update_environment_actions()

        def selected_environment(self):
            selected = self.environment_table.selection()
            return selected[0] if selected else None

        def update_environment_actions(self):
            if self.environment_dialog is None or not self.environment_dialog.winfo_exists():
                return
            name = self.selected_environment()
            state = self.environment_results.get(name, (None, ''))[0]
            status_colors = environment_colors.get(state)
            ttk.Style(self.root).map('Environment.Treeview',
                                      background=[('selected', status_colors[4] if status_colors else colors['selected'])],
                                      foreground=[('selected', status_colors[3] if status_colors else colors['text'])])
            available = name in self.available_environments
            opened = available and self.opened_environments.get(name) == self.environment_versions[name]
            blocked = self.busy or self.finalizing_network
            can_check_all = self.available_environments and not (blocked or self.testing_environments)
            self.check_all_environments.configure(state='normal' if can_check_all else 'disabled')
            can_stop = self.testing_environments and not self.environment_cancel.is_set()
            self.stop_environment_button.configure(state='normal' if can_stop else 'disabled')
            actions = ((self.open_environment_button, available and state == ide_checks.NEEDS_FIRST_RUN, blocked),
                       (self.recheck_environment_button, opened and state is not True, blocked or self.testing_environments))
            for button, visible, disabled in actions:
                (button.grid if visible else button.grid_remove)()
                button.configure(state='disabled' if disabled else 'normal')

        def open_environment(self):
            name = self.selected_environment()
            if (self.busy or self.finalizing_network or name not in self.available_environments
                    or self.environment_results.get(name, (None, ''))[0] != ide_checks.NEEDS_FIRST_RUN):
                return
            try:
                command = ide_checks.launch_command(name)
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
            except (OSError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
                messagebox.showerror('Не удалось открыть программу', str(error), parent=self.environment_dialog)
                return
            threading.Thread(target=process.wait, daemon=True).start()
            self.opened_environments[name] = self.environment_versions[name]
            self.environment_status.set(f'Завершите первый запуск {name}, затем перепроверьте программу.')
            self.update_environment_actions()

        def recheck_environment(self):
            name = self.selected_environment()
            if name in self.opened_environments:
                self.check_environments(only=name)

        def update_environment_rows(self):
            if self.environment_dialog is None or not self.environment_dialog.winfo_exists():
                return
            table = self.environment_table
            states = [self.environment_results.get(name, (None, ''))[0] for name in self.available_environments]
            passed = sum(state is True for state in states)
            failed = sum(state is False for state in states)
            first_runs = states.count(ide_checks.NEEDS_FIRST_RUN)
            waiting = states.count(None)
            self.environment_count.configure(text=f'Проверено {passed + failed} из {len(states)} установленных сред и инструментов')
            self.environment_totals.configure(text=f'Успешно — {passed}   Ошибки — {failed}   '
                                                   f'Нужен первый запуск — {first_runs}   Ожидают результата — {waiting}')
            first_run = None
            detail_width = 480
            for name, packages in diagnostics.TEST_PACKAGES.items():
                waiting = name in self.testing_environment_names
                state, detail = self.environment_results.get(name, (None, 'Ожидает результата.' if waiting else 'Проверка ещё не запущена.'))
                caption, tags = ('Проверяется…' if waiting else 'Не проверено'), ()
                if name not in self.available_environments:
                    caption, detail = 'Не установлено', ', '.join(pkg for pkg in packages if pkg not in (self.satisfied_packages or set()))
                elif state in environment_colors:
                    tag, caption, *_ = environment_colors[state]
                    tags = (tag,)
                    if first_run is None and state == ide_checks.NEEDS_FIRST_RUN:
                        first_run = name
                columns = (name, caption, detail)
                detail_width = max(detail_width, self.environment_table_font.measure(detail) + 22)
                if table.exists(name):
                    table.item(name, values=columns, tags=tags)
                else:
                    table.insert('', 'end', iid=name, values=columns, tags=tags)
            if table.column('detail', 'minwidth') != detail_width:
                table.column('detail', minwidth=detail_width, width=detail_width)
            if first_run and not table.selection():
                table.selection_set(first_run)
                table.see(first_run)
            self.update_environment_actions()

        def readiness_results(self):
            waiting = (None, 'Проверка не завершена.')
            return diagnostics.exam_results(self.satisfied_packages, self.check_results.get('printer', waiting),
                                            self.check_results.get('power', waiting), self.environment_results,
                                            self.station_version_checks)

        def update_environment_history_label(self):
            records = [record for name, record in self.environment_history.items()
                       if self.environment_versions.get(name) == record.versions]
            if records:
                last = max(record.checked_at for record in records).astimezone()
                self.environment_last_check.configure(text=f'Последняя проверка сред — {last:%d.%m.%Y %H:%M}')
            else:
                self.environment_last_check.configure(text='Установленные среды ещё не проверены')
            today = datetime.now().date()
            overdue = sum(record.outdated(today) for record in records)
            if overdue:
                scope = 'Некоторые среды' if overdue < len(records) else 'Среды'
                self.environment_reminder.configure(
                    text=f'{scope} проверялись больше месяца назад. Рекомендуется проверить их ещё раз.')
            (self.environment_reminder.grid if overdue else self.environment_reminder.grid_remove)()

        def update_readiness_labels(self):
            styles = {True: 'CardGood.TLabel', False: 'CardBad.TLabel', None: 'CardMuted.TLabel'}
            for key, label in self.network_labels.items():
                outcome, _ = self.check_results.get(key, (None, ''))
                phrases = {'internet': {True: '✓ Есть', False: '✗ Нет доступа', None: 'Не подтверждён'},
                           'repos': {True: '✓ В порядке', False: '✗ Есть проблемы', None: 'Требуется проверка'},
                           'time': {True: '✓ Синхронизировано', False: '✗ Не синхронизировано', None: 'Не подтверждено'}}
                text = phrases[key][outcome] if key in self.check_results or not self.checking else 'Проверяется…'
                if key == 'repos' and self.repo_issues:
                    outcome, text = False, '✗ Ошибка загрузки ПО'
                if key == 'internet' and self.host_flags.get('network'):
                    until = self.host_flags.get('network_until')
                    text = f'Включение сети\n{until}' if until else 'Сеть ограничена'
                elif key == 'internet' and self.waiting_for_internet:
                    text = 'Ожидание интернета…'
                label.configure(text=text, style=styles[outcome], wraplength=0 if key == 'time' and outcome is True else 137)
            restricted = self.host_flags.get('network')
            (self.disable_internet.grid_remove if restricted else self.disable_internet.grid)()
            (self.restore_internet.grid if restricted else self.restore_internet.grid_remove)()
            manual_clock = self.clock_offline()
            self.sync_clock.configure(text='Настроить время' if manual_clock else 'Синхронизировать время')
            (self.sync_clock.grid if manual_clock or self.check_results.get('time', (None,))[0] is False
             else self.sync_clock.grid_remove)()
            def update(label, outcome, pending):
                pill = {True: 'ReadyGood.TLabel', False: 'ReadyBad.TLabel', None: 'ReadyPending.TLabel'}
                label.configure(text={True: '✓ Готово', False: '✗ Не готово', None: pending}[outcome], style=pill[outcome])

            remaining = []
            for name, checks in self.readiness_results().items():
                states = [state for state, _ in checks.station]
                station = False if False in states else None if None in states else True
                equipment = checks.equipment[0]
                equipment_checks = (checks.equipment, *checks.additional)
                if any(state is False for state, _ in equipment_checks):
                    equipment = False
                station_label, equipment_label = self.exam_labels[name]
                for label, outcome, details in ((station_label, station, checks.station),
                                                (equipment_label, equipment, equipment_checks)):
                    self.exam_hints[label] = '\n'.join(detail for state, detail in details if state is not True
                                                       ) if outcome is not True else ''
                update(station_label, station, 'Проверяется…' if self.checking else 'Нужна проверка')
                if name in ('КОГЭ', 'КЕГЭ'):
                    pending = 'Проверяется…' if self.testing_environments or self.checking else 'Нужна проверка сред'
                else:
                    pending = 'Проверяется…' if self.checking else 'Нужна проверка'
                update(equipment_label, equipment, pending)
                if station is True and equipment is True and any(state is not True for state, _ in checks.additional):
                    remaining.append(name)
            if remaining:
                self.readiness_remaining.configure(text=f'{", ".join(remaining)} — см. остальные требования в подробностях.')
            (self.readiness_remaining.grid if remaining else self.readiness_remaining.grid_remove)()
            self.update_environment_history_label()

        def show_check_details(self):
            lines = [self.license_readiness()[0], '']
            for key, title in (('internet', 'Интернет'), ('repos', 'Репозитории МОС'), ('time', 'Время'), ('scanner', 'Сканеры')):
                lines.extend((title, self.check_results.get(key, (None, 'Проверка не завершена.'))[1], ''))
            if self.repo_issues:
                lines.extend(('Последняя ошибка загрузки ПО', *dict.fromkeys(self.repo_issues.values()), ''))
            for exam, checks in self.readiness_results().items():
                lines.extend((exam, *(('✓ ' if state else '✗ ' if state is False else '— ') + detail
                                      for state, detail in checks.checks), ''))
            if self.environment_results:
                lines.extend(('Среды программирования', *(f'{name}: {detail}' for name, (_, detail) in self.environment_results.items())))
            dialog = tk.Toplevel(self.root)
            dialog.title('Результаты проверки готовности')
            width = min(700, self.root.winfo_screenwidth() - 32)
            height = min(580, self.root.winfo_screenheight() - 96)
            dialog.geometry(f'{width}x{height}')
            panel = ttk.Frame(dialog, padding=10)
            panel.pack(fill='both', expand=True)
            text = tk.Text(panel, wrap='word', background=colors['field'], foreground=colors['text'], padx=9, pady=8)
            scrollbar = ttk.Scrollbar(panel, orient='vertical', command=text.yview)
            text.configure(yscrollcommand=scrollbar.set)
            text.pack(side='left', fill='both', expand=True)
            scrollbar.pack(side='right', fill='y')
            text.insert('1.0', '\n'.join(lines))
            text.configure(state='disabled')

        def find_printers(self, privileged=False):
            if not privileged:
                return printers.discover()
            if backup_session:
                data = backup_session.request({'action': 'discover'})
            else:
                args, env = admin_command('app', 'discover')
                result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                        encoding='utf-8', errors='replace')
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or 'Расширенный поиск не выполнен.')
                data = json.loads(result.stdout)
            return [printers.Device(**row) for row in data['devices']], data['warnings']

        def refresh(self, privileged=False):
            self.execute('Поиск принтеров…', lambda: self.find_printers(privileged), self.show_devices)

        def show_devices(self, result):
            self.devices, warnings = result
            self.tree.delete(*self.tree.get_children())
            for index, device in enumerate(self.devices):
                link = 'USB / IPP' if device.usb and printers.scheme(device.uri) in printers.IPP else 'USB' if device.usb else 'Сеть'
                self.tree.insert('', 'end', iid=str(index), values=(device.name, link, device.queue or 'Доступна настройка'))
            pending = [i for i, device in enumerate(self.devices) if not device.queue]
            self.tabs.tab(self.printers_tab, text=f'Принтеры ({len(pending)} к настройке)' if pending else 'Принтеры')
            self.nav_buttons[str(self.printers_tab)].configure(text=f'Принтеры  ·  {len(pending)}' if pending else 'Принтеры')
            if self.devices:
                self.tree.selection_set(str(pending[0] if pending else 0))
            self.summary.set(f'Найдено устройств: {len(self.devices)}. Требуют настройки: {len(pending)}.' if self.devices
                             else 'Принтеры не обнаружены. Подключите устройство и обновите список.')
            self.status.set('Поиск завершён' + (' с предупреждениями' if warnings else ''))
            for warning in warnings:
                self.append(warning + '\n')

        def stream(self, kind, *params, crypto_errors=None, backup_errors=None, crypto_download_errors=None,
                   software_warnings=None, software_result=None):
            preparation = kind == 'app' and params and params[0] == 'prepare'
            show_progress = preparation or (kind == 'app' and params and params[0] == 'cryptopro-install')

            def started(cancel):
                with self.preparation_lock:
                    self.preparation_cancel = cancel
                    if self.stop_requested:
                        self.send_stop_command()

            def receive(line):
                if show_progress and line.startswith(PREPARATION_PROGRESS):
                    try:
                        completed, total, task = json.loads(line[len(PREPARATION_PROGRESS):])
                        if (type(completed) is int and type(total) is int and 0 <= completed <= total
                                and total > 0 and isinstance(task, str)):
                            self.post_event(('progress', completed, total, task))
                            return
                    except (ValueError, TypeError):
                        pass
                if crypto_errors is not None and line.startswith('Ошибка КриптоПро:'):
                    crypto_errors.append(line.strip())
                if crypto_download_errors is not None and line.startswith(CRYPTO_ARCHIVE_ERROR):
                    crypto_download_errors.append(line.strip())
                if backup_errors is not None and line.startswith('Подготовка остановлена до первого действия.'):
                    backup_errors.append(line.strip())
                if software_result is not None and line.startswith(SOFTWARE_REPORT):
                    statuses, residual = json.loads(line[len(SOFTWARE_REPORT):])
                    software_result.update(statuses=statuses, residual=residual)
                    return
                if software_warnings is not None and (line.startswith(exam_software.SOFTWARE_PENDING)
                                                      or line.startswith(exam_software.REPO_ERROR)
                                                      or line.startswith(f'⚠ Яндекс Браузер: {exam_software.YANDEX_EXTRA_REMOVALS}')):
                    software_warnings.append(line.strip())
                self.post_event(('log', line))

            try:
                if backup_session and kind == 'app':
                    action, *payload = params
                    return backup_session.stream(action, payload[0] if payload else '', receive, started)
                args, env = admin_command(kind, *(['prepare-piped'] if preparation else params))
                return stream_admin_process(args, env, preparation, receive, started, params[1] if preparation else None)
            finally:
                if preparation:
                    with self.preparation_lock:
                        self.preparation_cancel = None

        def send_stop_command(self):
            if self.preparation_cancel:
                try:
                    self.preparation_cancel()
                except RuntimeError as error:
                    self.post_event(('log', str(error)))

        def request_preparation_stop(self):
            if self.pending_network:
                self.cancel_final_network()
                return
            with self.preparation_lock:
                self.stop_requested = True
                self.send_stop_command()
            self.status.set('Остановка после текущей задачи…')
            self.append('Запрошена остановка подготовки после текущей задачи.')
            self.update_buttons()

        def autologin_users(self, create_examen=False):
            if backup_session:
                return backup_session.request({'action': 'autologin-users', 'create_examen': create_examen})
            return setup_actions.autologin_users(create_examen=create_examen)

        def choose_autologin_user(self, create_examen=False):
            try:
                users = self.autologin_users(create_examen)
            except (OSError, RuntimeError) as error:
                messagebox.showerror('Автоматический вход', f'Не удалось загрузить список пользователей. {error}',
                                     parent=self.root)
                return None
            dialog = tk.Toplevel(self.root)
            dialog.title('Автоматический вход')
            dialog.transient(self.root)
            panel = ttk.Frame(dialog, padding=12)
            panel.pack(fill='both', expand=True)
            ttk.Label(panel, text='В какой профиль входить автоматически после запуска ПК?').pack(anchor='w')
            name = tk.StringVar(dialog, users[0] if users else '')
            selector = ttk.Combobox(panel, values=users, textvariable=name, state='readonly')
            selector.pack(fill='x', pady=(6, 8))
            if not users:
                ttk.Label(panel, text='Для автовхода нужна обычная локальная учётная запись.').pack(anchor='w')
            buttons = ttk.Frame(panel)
            buttons.pack(fill='x')
            selection = None

            def confirm():
                nonlocal selection
                if name.get() in users:
                    selection = name.get()
                    dialog.destroy()

            ttk.Button(buttons, text='Пропустить', command=dialog.destroy).pack(side='right')
            ttk.Button(buttons, text='Настроить автовход', style='Action.TButton', command=confirm,
                       state='normal' if users else 'disabled').pack(side='right', padx=(0, 6))
            dialog.bind('<Return>', lambda _event: confirm())
            dialog.bind('<Escape>', lambda _event: dialog.destroy())
            dialog.wait_visibility()
            dialog.grab_set()
            selector.focus_set()
            self.root.wait_window(dialog)
            return selection

        def request_exam_password(self):
            if self.exam_password:
                reuse = messagebox.askyesnocancel('Пароль Examen',
                                                  'Использовать пароль Examen из профиля?\n\nНет — задать другой пароль.',
                                                  parent=self.root)
                if reuse is None:
                    return None
                if reuse:
                    return self.exam_password
            while True:
                password = simpledialog.askstring('Пароль Examen', 'Введите пароль для новой учётной записи Examen.',
                                                  show='•', parent=self.root)
                if password is None:
                    return None
                repeat = simpledialog.askstring('Пароль Examen', 'Повторите пароль Examen.', show='•', parent=self.root)
                if repeat is None:
                    return None
                if password == repeat:
                    break
                messagebox.showerror('Пароль Examen', 'Пароли не совпадают.', parent=self.root)
            try:
                encoded = setup_actions.exam_password_hash(password)
                profile = self.current_profile()
                profile.password_hash = encoded
                preparation_profile.write(self.manual_profile_path, profile)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                messagebox.showerror('Пароль Examen', str(error), parent=self.root)
                return None
            self.exam_password = encoded
            return encoded

        def choose_exam(self, mode):
            dialog = tk.Toplevel(self.root)
            dialog.title('Выберите экзамен для подготовки')
            dialog.transient(self.root)
            dialog.resizable(False, False)
            panel = ttk.Frame(dialog, padding=14)
            panel.pack(fill='both', expand=True)
            ttk.Label(panel, text=f'Полная подготовка к {EXAM_MODES[mode]}', style='CardTitle.TLabel').pack(
                anchor='w', pady=(0, 8))

            def start(level):
                dialog.destroy()
                self.prepare(full=True, exam=(mode, level))

            for level, title in EXAM_CHOICES.items():
                ttk.Button(panel, text=title, command=lambda level=level: start(level)).pack(fill='x', pady=2)
            dialog.bind('<Escape>', lambda _event: dialog.destroy())
            dialog.wait_visibility()
            dialog.grab_set()
            dialog.focus_set()

        def retry_software_dialog(self, warnings, failed):
            dialog = tk.Toplevel(self.root)
            dialog.title('Не всё экзаменационное ПО установлено')
            dialog.transient(self.root)
            dialog.geometry(f'{min(600, self.root.winfo_screenwidth()-40)}x{min(360, self.root.winfo_screenheight()-96)}')
            panel = ttk.Frame(dialog, padding=14)
            panel.pack(fill='both', expand=True)
            result = False

            def retry():
                nonlocal result
                result = True
                dialog.destroy()

            buttons = ttk.Frame(panel)
            buttons.pack(side='bottom', fill='x', pady=(10, 0))
            ttk.Button(buttons, text='Продолжить без повтора', command=dialog.destroy).pack(side='right')
            ttk.Button(buttons, text='Повторить установку', command=retry,
                       style='Action.TButton').pack(side='right', padx=6)
            ttk.Label(panel, text='Не удалось установить всё ПО. Проверьте список перед продолжением.',
                      wraplength=480).pack(anchor='w', pady=(0, 8))
            text = tk.Text(panel, wrap='word', background=colors['field'], foreground=colors['text'], padx=8, pady=8)
            scrollbar = ttk.Scrollbar(panel, orient='vertical', command=text.yview)
            text.configure(yscrollcommand=scrollbar.set)
            scrollbar.pack(side='right', fill='y')
            text.pack(fill='both', expand=True)
            details = list(dict.fromkeys(warnings)) or [PREPARATION_STEP_LABELS[key] + ' — см. журнал.' for key in failed]
            text.insert('1.0', '\n\n'.join(details))
            text.configure(state='disabled')
            dialog.wait_visibility()
            dialog.grab_set()
            self.root.wait_window(dialog)
            return result

        def prepare(self, full=False, profile=None, automatic=False, exam=None, bundle_path=None):
            if self.busy or self.testing_environments or self.pending_network or self.waiting_for_internet:
                return
            self.full_run_profile = None
            current_user = target_user or (pwd.getpwuid(os.getuid()).pw_name if os.getuid() != 0 else preparation_user(None))
            overrides = profile is not None
            profile = profile or self.current_profile()
            answers = profile.answers.copy() if full or overrides else profile.manual_answers.copy()
            if not full and not overrides:
                answers['system_backup'] = profile.manual_system_backup
            if full and exam is None and profile.exam_scope:
                exam = tuple(profile.exam_scope.split('-', 1))
            if exam and exam[0] == 'computer':
                answers.setdefault('printer', False)
                answers.setdefault('scanner', False)
            if automatic:
                for key in preparation_profile.QUESTIONS:
                    if key not in ('autologin', 'system_backup', 'keep_one_backup', 'replace_yandex'):
                        answers.setdefault(key, full or key not in ('printer', 'scanner', 'reboot'))
            if full:
                rename = answers.get('rename')
                if rename is None:
                    rename = messagebox.askyesnocancel(
                        'Имя ПК и machine-id', 'Переименовать компьютер и сменить machine-id?\n\n'
                        'Новое имя будет сгенерировано автоматически. Для применения machine-id нужна перезагрузка.',
                        parent=self.root)
                if rename is None:
                    return
                use_exam_user = answers.get('exam_user')
                if use_exam_user is None:
                    use_exam_user = messagebox.askyesnocancel(
                        'Учётная запись для подготовки', 'Подготовить локальную учётную запись Examen с группой wheel?\n\n'
                        'Да — настроить Examen и применить к ней пользовательские настройки.\n'
                        'Нет — применить настройки к активному пользователю.', parent=self.root)
                if use_exam_user is None:
                    return
                if not use_exam_user and not current_user:
                    try:
                        current_user = setup_actions.active_graphical_user()
                    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                        self.append(f'Не удалось определить активного пользователя: {error}')
                    if not current_user:
                        messagebox.showerror('Учётная запись для подготовки',
                                             'Активный графический пользователь не найден. Выберите Examen или укажите --user.',
                                             parent=self.root)
                        return
                candidates = targeted_preparation_actions(*exam) if exam else PREPARATION_ACTIONS
                selected = [key for key in candidates
                            if (key != 'machine-id' or rename) and (key != 'exam-user' or use_exam_user)
                            and (key not in CONDITIONAL_ACTIONS or self.host_flags.get(CONDITIONAL_ACTIONS[key]))]
            else:
                selected = [name for name in profile.actions if name in PREPARATION_ACTIONS
                            and (name not in CONDITIONAL_ACTIONS or self.host_flags.get(CONDITIONAL_ACTIONS[name]))]
            for answer, step in (('rename', 'machine-id'), ('exam_user', 'exam-user'), ('network', 'network-disable'),
                                 ('autologin', 'autologin')):
                if answers.get(answer) is False and step in selected:
                    selected.remove(step)
            autologin_user = None
            if 'autologin' in selected:
                create_examen = 'exam-user' in selected
                name = profile.autologin_user if full or overrides else self.manual_autologin_user
                try:
                    if (full or overrides) and answers.get('autologin') is True:
                        autologin_user = setup_actions.autologin_name(name or setup_actions.EXAM_USER)
                        if autologin_user not in self.autologin_users(create_examen):
                            raise ValueError(f'Учётная запись {autologin_user} недоступна для автовхода.')
                    elif name and name in self.autologin_users(create_examen):
                        autologin_user = name
                    else:
                        autologin_user = self.choose_autologin_user(create_examen)
                except (OSError, ValueError, RuntimeError) as error:
                    messagebox.showerror('Автоматический вход', str(error), parent=self.root)
                    return
                if autologin_user is None:
                    selected.remove('autologin')
            if automatic and not selected:
                messagebox.showinfo('Автоматическая подготовка', 'В профиле нет доступных действий.', parent=self.root)
                return
            configuration_user = setup_actions.EXAM_USER if 'exam-user' in selected else current_user
            new_exam_user = 'exam-user' in selected and not setup_actions.exam_user_exists()
            selected.sort(key=lambda key: key == 'network-disable')
            defer_network = 'network-disable' in selected
            title = 'Полная подготовка' if full else 'Выбранные действия'
            if exam:
                title = f'Полная подготовка к {EXAM_MODES[exam[0]]} · {EXAM_CHOICES[exam[1]]}'
            prompt = 'Настройка компьютера к ГИА.'
            if answers.get('system_backup') is False:
                prompt += '\nСистемная резервная копия отключена в профиле.'
            if full:
                prompt += f'\n\nПолная подготовка включает {len(selected)} действий. Их список есть в разделе «Ручная настройка».'
            else:
                prompt += '\n\n' + '\n'.join(f'• {PREPARATION_ACTIONS[key]}' for key in selected[:7])
                if len(selected) > 7:
                    prompt += f'\n• И ещё действий: {len(selected) - 7}'
            if configuration_user:
                prompt += f'\n\nПользовательские настройки будут применены к учётной записи {configuration_user}.'
            elif 'power-saving' in selected and os.geteuid() == 0:
                prompt += '\n\nДля настройки KDE при запуске от root укажите обычного пользователя через --user.'
            if autologin_user:
                prompt += f'\n\nАвтоматический вход в KDE Plasma будет настроен для {autologin_user}.'
            if 'disable-mos-appstore' in selected:
                prompt += '\n\nКоманда setup-gia удалит пакет магазина приложений МОС.'
            equipment = [name for key, name in (('printer', 'принтер'), ('scanner', 'сканер'))
                         if answers.get(key) is not False]
            if full and equipment:
                prompt += f'\n\nПосле основных действий можно сразу настроить {" и ".join(equipment)}.'
            if defer_network:
                prompt += '\n\nОграничение сети применяется последним, после проверки готовности.'
            confirm = answers.get('confirm')
            if not selected or confirm is False or (confirm is None and not messagebox.askokcancel(title, prompt, parent=self.root)):
                return
            request = {'steps': selected, 'user': configuration_user, 'allow_stop': True, 'defer_network': defer_network,
                       'full_preparation': full}
            embedded_crypto = False
            if bundle_path and set(selected) & (SOFTWARE_ACTIONS.keys() | install_bundle.STATIONS.keys() | {'cryptopro'}):
                policy = profile.packages.get('offline_policy', 'use_verified')
                if policy == 'ask':
                    fallback = messagebox.askyesno('Комплект установки',
                        'Использовать проверенные пакеты из комплекта, если сверка с репозиторием невозможна?',
                        parent=self.root)
                    policy = 'use_verified' if fallback else 'require_repo'
                try:
                    embedded_crypto = bool(install_bundle.inspect(bundle_path).get('cryptopro_sha256'))
                except (OSError, ValueError, RuntimeError) as error:
                    messagebox.showerror('Комплект установки', str(error), parent=self.root)
                    return
                request.update(offline_bundle=str(Path(bundle_path).resolve()), offline_policy=policy)
            if 'software-gia11' in selected:
                replace_yandex = answers.get('replace_yandex')
                if replace_yandex is None:
                    try:
                        legacy_installer = exam_software.yandex_installer_present()
                    except (OSError, subprocess.SubprocessError) as error:
                        self.append(f'Не удалось проверить наличие пакета get-yandex-browser: {error}')
                    else:
                        if legacy_installer:
                            replace_yandex = messagebox.askyesno(
                                'Яндекс Браузер', exam_software.YANDEX_REPLACEMENT_QUESTION + '?\n\n'
                                'Если DNF потребует удалить другие пакеты, замена будет пропущена. '
                                'Остальное ПО будет устанавливаться в любом случае.', parent=self.root)
                            answers['replace_yandex'] = replace_yandex
                request['replace_yandex'] = replace_yandex is True
            if 'exam-user' in selected and not new_exam_user:
                choice = self.ask_topmost('Учётная запись Examen',
                    'Учётная запись Examen уже существует. Можно применить настройки поверх неё или создать чистый профиль. '
                    'При пересоздании предыдущая домашняя папка сохраняется, а пароль и идентификатор пользователя сохраняются. '
                    'Для пересоздания нужно выйти из Examen.',
                    accept_label='Пересоздать профиль', alternate_label='Настроить поверх')
                if choice is None:
                    return
                request['recreate_examen'] = choice
            if autologin_user:
                request['autologin_user'] = autologin_user
            if exam:
                request['exam_scope'] = '-'.join(exam)
            if new_exam_user:
                password_hash = profile.password_hash if automatic or answers.get('exam_user') is True else None
                if not automatic and not password_hash:
                    password_hash = self.request_exam_password()
                    if password_hash is None:
                        return
                if password_hash:
                    request['examen_password_hash'] = password_hash
            if profile.crypto_installer_url and 'cryptopro' in selected:
                request['cryptopro_installer_url'] = profile.crypto_installer_url
            self.preparation_answers = answers
            self.full_run_profile = None
            crypto_errors = []
            crypto_download_errors = []
            backup_errors = []
            software_warnings = []
            software_result = {}
            prepare_hardware = full or (automatic and (answers.get('printer') or answers.get('scanner')))
            self.backups_requested = False
            if self.peripherals_dialog and self.peripherals_dialog.winfo_exists():
                self.finish_preparation_timer()
                self.peripherals_dialog.destroy()

            def done(code):
                percent = self.completed_percent
                if (code == CRYPTO_ARCHIVE_RETRY or crypto_download_errors) and code in (1, 2, CRYPTO_ARCHIVE_RETRY) and not self.stop_requested:
                    def recovered(retry_code, errors, source):
                        self.completed_percent = percent
                        if retry_code == 0 and self.full_run_profile is not None:
                            self.full_run_profile.crypto_installer_url = source if source.startswith('https://') else None
                            self.save_full_answers()
                        if errors:
                            crypto_errors.extend(errors)
                        elif retry_code == 1:
                            crypto_errors.append('Установка КриптоПро не завершена. Подробности в журнале.')
                        initial = 0 if code == CRYPTO_ARCHIVE_RETRY else code
                        if retry_code in (0, 2):
                            finish(1 if initial == 1 else max(initial, retry_code), percent)
                        else:
                            finish(retry_code, percent)

                    self.retry_crypto_archive(crypto_download_errors, recovered)
                    return
                finish(code, percent)

            def finish(code, percent):
                if crypto_errors:
                    messagebox.showerror('КриптоПро', '\n'.join(crypto_errors), parent=self.root)
                if backup_errors:
                    messagebox.showerror('Системная копия', '\n'.join(backup_errors), parent=self.root)
                review_software(code, percent, software_result.get('residual', 0))

            def review_software(code, percent, residual):
                statuses = software_result.get('statuses', {})
                failed = [step for step, result in statuses.items() if result and step in SOFTWARE_ACTIONS]
                issues = [line for line in software_warnings if line.startswith(exam_software.REPO_ERROR)]
                for step in statuses:
                    if step in failed and issues:
                        self.repo_issues[step] = '\n'.join(dict.fromkeys(issues))
                    elif not statuses[step]:
                        self.repo_issues.pop(step, None)
                self.update_readiness_labels()
                if failed and not self.stop_requested and code in (1, 2):
                    if self.retry_software_dialog(software_warnings, failed):
                        steps = list(failed)
                        if 'shortcuts-ides' in selected:
                            steps.append('shortcuts-ides')
                        retry = dict(steps=steps, user=configuration_user, system_backup=False, allow_stop=True,
                                     replace_yandex=request.get('replace_yandex', False), exam_scope=request.get('exam_scope'))
                        retry.update({key: request[key] for key in ('offline_bundle', 'offline_policy') if key in request})
                        software_warnings.clear()
                        software_result.clear()

                        def retried(result):
                            self.completed_percent = percent
                            if result == 130 or self.stop_requested:
                                complete(130, percent)
                                return
                            remaining = software_result.get('residual', 0)
                            combined = 1 if 1 in (remaining, residual) else max(remaining, residual)
                            if result == 0:
                                self.append('Повторная установка экзаменационного ПО завершена.')
                            review_software(1 if 1 in (result, combined) else max(result, combined), percent, combined)

                        self.execute('Повторная установка экзаменационного ПО…',
                                     lambda: self.stream('app', 'prepare', json.dumps(retry),
                                                         software_warnings=software_warnings, software_result=software_result),
                                     retried, True, determinate=True)
                        return
                complete(code, percent)

            def complete(code, percent):
                if code == 3:
                    self.finish_preparation_timer()
                    self.status.set(f'{title} — не удалось подготовить Examen. Подробности в журнале.')
                    return
                if defer_network and code in (0, 1, 2) and 0 < percent < 100 and not self.stop_requested:
                    self.pending_network = title, code, percent, configuration_user
                    if prepare_hardware:
                        self.status.set('Настройте оборудование или завершите подготовку.')
                        self.finish_full_preparation(code)
                    else:
                        self.finish_preparation_network()
                    return
                self.action_done(title, code, completed=percent == 100)
                if code in (0, 2) or (code == 1 and percent == 100):
                    if prepare_hardware:
                        self.finish_full_preparation(code)
                    else:
                        self.offer_restart(code)
                else:
                    self.finish_preparation_timer()

            def begin():
                if full:
                    self.full_run_profile = preparation_profile.Profile(
                        tuple(self.manual_selection()), answers, request.get('examen_password_hash') or profile.password_hash,
                        mode='full', crypto_installer_url=request.get('cryptopro_installer_url'),
                        autologin_user=autologin_user, exam_scope=request.get('exam_scope'), packages=profile.packages.copy())
                    self.save_full_answers(rename=rename, exam_user=use_exam_user, autologin=bool(autologin_user),
                                           confirm=True, system_backup=request.get('system_backup', True))
                self.finish_preparation_timer()
                self.preparation_started = time.monotonic()
                self.update_preparation_timer()
                payload = json.dumps(request)
                self.execute(f'{title}…', lambda: self.stream('app', 'prepare', payload, crypto_errors=crypto_errors,
                                                               backup_errors=backup_errors,
                                                               crypto_download_errors=crypto_download_errors,
                                                               software_warnings=software_warnings, software_result=software_result),
                             done, True, determinate=True)

            def launch():
                requested = answers.get('system_backup')
                if requested is False:
                    request['system_backup'] = False
                    begin()
                    return

                def planned(estimate):
                    if not estimate['fits']:
                        if 'problem' in estimate:
                            self.append(estimate['problem'])
                        choice = self.choose_system_backup(estimate, True, answers.get('keep_one_backup'))
                    elif automatic or (requested is True and estimate['kind'] == 'btrfs'):
                        if estimate['kind'] == 'ext4':
                            self.append(ext4_backups.estimate_message(estimate))
                        choice = {'system_backup': True, 'keep_one_backup': answers.get('keep_one_backup') is True}
                    else:
                        confirmed = not full and not overrides and requested is True
                        if confirmed and estimate['kind'] == 'ext4':
                            self.append(ext4_backups.estimate_message(estimate))
                        choice = self.choose_system_backup(estimate, True, answers.get('keep_one_backup'), confirmed=confirmed)
                    if choice is None:
                        self.status.set('Подготовка отменена.')
                        return
                    request.update(choice)
                    if estimate['kind'] == 'ext4' and choice['system_backup']:
                        answers['keep_one_backup'] = choice['keep_one_backup']
                    begin()

                self.execute('Проверка системной копии…', lambda: self.read_system_backups('system-backup-plan'), planned)

            def launch_with_crypto_source(state=None):
                source = self.request_crypto_installer(state)
                if source is None:
                    self.status.set('Полная подготовка отменена.' if full else 'Ручная настройка отменена.')
                    return
                request.update(source)
                launch()

            if 'cryptopro' not in selected or profile.crypto_installer_url or embedded_crypto:
                launch()
            else:
                def audit():
                    if backup_session:
                        return backup_session.request({'action': 'cryptopro-verify'})
                    return dict(cryptopro_license.bundle_health(), active=bool(cryptopro_license.query()))

                def checked(state):
                    if (len(state['packages']) != len(cryptopro_license.RPM_PACKAGES) or state['damaged']
                            or not state['active']):
                        launch_with_crypto_source(state)
                    else:
                        launch()

                self.execute('Проверка комплекта КриптоПро…', audit, checked)

        def save_full_answers(self, **decisions):
            profile = self.full_run_profile
            if profile is None:
                return
            profile.answers.update(decisions)
            profile.manual_system_backup = self.manual_backup.get()
            profile.manual_answers = self.manual_answers.copy()
            profile.manual_autologin_user = self.manual_autologin_user
            try:
                preparation_profile.write(self.manual_profile_path, profile)
            except (OSError, ValueError) as error:
                self.append(f'Не удалось сохранить ответы полной подготовки: {error}')
                return
            self.profile_answers = profile.answers.copy()
            self.profile_packages = profile.packages.copy()
            self.profile_exam_scope = profile.exam_scope
            self.profile_crypto_installer_url = profile.crypto_installer_url
            self.profile_autologin_user = profile.autologin_user
            self.exam_password = profile.password_hash

        def finish_full_preparation(self, code):
            answers = self.preparation_answers

            def choose_printer():
                if self.busy or self.testing_environments or self.scanner_process:
                    return
                if self.peripherals_dialog and self.peripherals_dialog.winfo_exists():
                    self.peripherals_dialog.destroy()
                self.choose_preparation_printer(hardware_ready)

            def hardware_ready(printer_code=None):
                show_printer = answers.get('printer') is not False and printer_code != 0
                show_scanner = answers.get('scanner') is not False
                if show_printer or show_scanner or (self.pending_network and 'network' not in answers):
                    self.offer_peripherals(lambda: self.offer_restart(code),
                                           choose_printer if show_printer else None, show_scanner)
                    if answers.get('scanner') is True:
                        self.open_scanner()
                elif self.pending_network:
                    self.finish_preparation_network()
                else:
                    self.offer_restart(code)

            if answers.get('printer') is not False:
                choose_printer()
            else:
                hardware_ready()

        def choose_preparation_printer(self, on_done):
            def scan():
                try:
                    return self.find_printers(privileged=True)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    return [], [str(error)]

            def show(result):
                devices = []
                refreshing = False
                dialog = tk.Toplevel(self.root)
                dialog.title('Выбор принтера для ГИА')
                dialog.transient(self.root)
                panel = ttk.Frame(dialog, padding=14)
                panel.pack(fill='both', expand=True)
                hint = tk.StringVar(dialog)
                ttk.Label(panel, textvariable=hint).pack(anchor='w')
                select_printer = ttk.Combobox(panel, state='readonly', width=48)
                select_printer.pack(fill='x', pady=(5, 8))
                make_default = tk.BooleanVar(dialog, value=True)
                test = tk.BooleanVar(dialog)
                ttk.Checkbutton(panel, text='Назначить принтером по умолчанию', variable=make_default).pack(anchor='w')
                ttk.Checkbutton(panel, text='Отправить пробную страницу после настройки', variable=test).pack(anchor='w', pady=4)
                ttk.Button(panel, text='Ручная настройка принтера',
                           command=lambda: self.open_print_settings(dialog)).pack(anchor='w', pady=(3, 0))
                controls = ttk.Frame(panel)
                controls.pack(fill='x', pady=(7, 0))

                def skip():
                    dialog.destroy()
                    self.append('Настройка принтера пропущена.')
                    self.save_full_answers(printer=False)
                    if not refreshing:
                        on_done(0)

                def populate(found):
                    nonlocal refreshing
                    refreshing = False
                    if not dialog.winfo_exists():
                        on_done(0)
                        return
                    index = select_printer.current()
                    previous = devices[index] if 0 <= index < len(devices) else None
                    self.show_devices(found)
                    devices[:] = [device for device in self.devices if device.queue or device.uri]
                    names = [f'{device.name} · {"USB" if device.usb else "Сеть"}'
                             + (f' · {device.queue}' if device.queue else '') for device in devices]
                    select_printer.configure(values=names, state='readonly' if names else 'disabled')
                    if devices:
                        index = next((i for i, device in enumerate(devices) if previous and
                                      ((device.uri and device.uri == previous.uri) or
                                       (device.queue and device.queue == previous.queue))), 0)
                        select_printer.current(index)
                    else:
                        select_printer.set('')
                    hint.set('Выберите принтер для настройки.' if devices else
                             'Принтеры не найдены. Подключите принтер и обновите список.')
                    apply_button.configure(state='normal' if devices else 'disabled')
                    refresh_button.configure(state='normal')

                def refresh():
                    nonlocal refreshing
                    if self.busy or refreshing:
                        return
                    refreshing = True
                    hint.set('Идёт поиск принтеров…')
                    for widget in (select_printer, apply_button, refresh_button):
                        widget.configure(state='disabled')
                    self.execute('Поиск принтеров для ГИА…', scan, populate)

                def configure():
                    device = devices[select_printer.current()]
                    send_test = test.get()
                    self.save_full_answers(printer=True)
                    payload = json.dumps({'device': asdict(device), 'default': make_default.get(), 'test_page': send_test})
                    dialog.destroy()

                    def done(code):
                        if code:
                            messagebox.showwarning('Настройка принтера', 'Настройка или пробная печать завершилась ошибкой. '
                                                   'Подробности в журнале.', parent=self.root)
                        elif send_test:
                            messagebox.showinfo('Пробная страница', 'Задание отправлено в очередь CUPS. Проверьте печать, '
                                                'затем нажмите «ОК», чтобы продолжить подготовку.', parent=self.root)
                        on_done(2 if code else 0)

                    self.execute('Настройка выбранного принтера…', lambda: self.stream('app', 'install', payload), done, True)

                ttk.Button(controls, text='Пропустить', command=skip).pack(side='right')
                apply_button = ttk.Button(controls, text='Настроить', command=configure, style='Action.TButton')
                apply_button.pack(side='right', padx=6)
                refresh_button = ttk.Button(controls, text='Обновить список принтеров', command=refresh)
                refresh_button.pack(side='left')
                populate(result)
                dialog.protocol('WM_DELETE_WINDOW', skip)
                dialog.bind('<Escape>', lambda _event: skip())
                dialog.wait_visibility()
                dialog.grab_set()

            self.execute('Поиск принтеров для ГИА…', scan, show)

        def offer_peripherals(self, on_close=None, choose_printer=None, show_scanner=True):
            dialog = self.peripherals_dialog = tk.Toplevel(self.root)
            dialog.title('Настройка оборудования для ГИА' if choose_printer or show_scanner else 'Завершение подготовки')
            dialog.transient(self.root)
            panel = ttk.Frame(dialog, padding=14)
            panel.pack(fill='both', expand=True)
            equipment = [name for show, name in ((choose_printer, 'принтер'), (show_scanner, 'сканер')) if show]
            if equipment:
                ttk.Label(panel, text=f'Подключите {" и ".join(equipment)} для экзамена.',
                          wraplength=420).pack(anchor='w', pady=(0, 9))

            if choose_printer:
                ttk.Button(panel, text='Повторить поиск принтеров', command=choose_printer).pack(fill='x', pady=3)
            if show_scanner:
                ttk.Button(panel, text='Подготовить сканер для ГИА', command=self.open_scanner).pack(fill='x', pady=3)
            if self.pending_network:
                ttk.Label(panel, text='Завершение подготовки запустит проверку готовности, затем отключит сеть, включая Ethernet.',
                          wraplength=420, style='Muted.TLabel').pack(anchor='w', pady=(7, 0))
                ttk.Button(panel, text='Завершить подготовку', command=self.finish_preparation_network,
                           style='Action.TButton').pack(fill='x', pady=(7, 0))
                if self.preparation_answers.get('network') is True:
                    dialog.protocol('WM_DELETE_WINDOW', self.finish_preparation_network)
                else:
                    ttk.Button(panel, text='Пропустить отключение', command=self.skip_final_network).pack(fill='x', pady=(5, 0))
                    dialog.protocol('WM_DELETE_WINDOW', self.skip_final_network)
            else:
                def close():
                    dialog.destroy()
                    if on_close:
                        on_close()

                ttk.Button(panel, text='Закрыть', command=close).pack(anchor='e', pady=(7, 0))
                dialog.protocol('WM_DELETE_WINDOW', close)

        def cancel_final_network(self):
            self.finish_preparation_timer()
            self.pending_network = None
            self.save_full_answers(network=False)
            self.finalizing_network = False
            self.current_task.set('')
            if self.peripherals_dialog and self.peripherals_dialog.winfo_exists():
                self.peripherals_dialog.destroy()
            note = 'Отключение сети пропущено по запросу пользователя.'
            self.status.set(note)
            self.append(note)
            self.update_buttons()

        def skip_final_network(self):
            if not self.pending_network:
                return
            if self.busy or self.testing_environments or self.scanner_process:
                messagebox.showinfo('Завершение подготовки', 'Дождитесь завершения настройки оборудования.',
                                    parent=self.peripherals_dialog)
                return
            title, code, _, _ = self.pending_network
            self.cancel_final_network()
            self.show_preparation_complete()
            self.action_done(title, code, refresh_checks=False, completed=True)
            self.status.set(self.status.get() + ' Отключение сети пропущено.')
            self.offer_restart(code)

        def show_preparation_complete(self):
            self.completed_percent = 100
            self.progress.configure(mode='determinate', value=100)
            self.progress_percent.set('100 %')

        def finish_preparation_network(self):
            if self.busy or self.testing_environments or self.scanner_process:
                messagebox.showinfo('Завершение подготовки', 'Дождитесь завершения настройки оборудования.',
                                    parent=self.peripherals_dialog or self.root)
                return
            if self.peripherals_dialog and self.peripherals_dialog.winfo_exists():
                self.peripherals_dialog.destroy()
            self.save_full_answers(network=True)
            self.network_deadline = None
            self.finalizing_network = True
            self.status.set('Проверка готовности перед отключением сети…')
            self.show_pending_network_progress()
            self.update_buttons()
            self.check_readiness()

        def show_pending_network_progress(self):
            percent = self.pending_network[2]
            self.progress.configure(mode='determinate', value=percent)
            self.progress_percent.set(f'{percent} %')
            task = 'Проверка готовности' if self.finalizing_network else 'Ожидается заключительный шаг'
            self.current_task.set(task)

        def watch_timer(self):
            if self.closing.is_set():
                return
            if (self.host_flags.get('network_until') and not self.busy and not self.checking
                    and not self.waiting_for_internet and not self.finalizing_network
                    and not setup_actions.NETWORK_TIMER.exists()):
                self.host_flags.update(network=False, network_until=None)
                self.waiting_for_internet = True
                self.update_readiness_labels()
                self.update_buttons()
                self.probe_restored_internet()
            self.root.after(5000, self.watch_timer)

        def request_timed_network(self):
            fmt = setup_actions.TIMER_FORMAT
            value = simpledialog.askstring('Автоматическое включение сети',
                'Когда включить интернет? ДД.ММ.ГГГГ ЧЧ:ММ (время этого ПК)',
                initialvalue=(datetime.now() + timedelta(hours=1)).strftime(fmt), parent=self.root)
            if value is None:
                return
            try:
                target = datetime.strptime(value.strip(), fmt)
                if target < datetime.now() + timedelta(minutes=1):
                    raise ValueError
            except ValueError:
                messagebox.showerror('Таймер', 'Укажите дату и время минимум на минуту вперёд.', parent=self.root)
                return
            self.request_network_disable(target.strftime(fmt))

        def request_network_disable(self, until=None):
            if not self.disable_internet.instate(['!disabled']):
                return
            question = 'Будут отключены Wi-Fi и проводная сеть.'
            if until:
                question += f' Сеть включится {until}. Команда МОС включит все радиомодули.'
            if not messagebox.askokcancel('Отключить интернет', question + ' Продолжить?',
                                          parent=self.root):
                return
            self.network_deadline = until
            self.finalizing_network = True
            self.status.set('Проверка готовности перед отключением сети…')
            self.update_buttons()
            self.check_readiness()

        def apply_final_network(self):
            preparation = self.pending_network
            self.pending_network = None
            self.finalizing_network = False
            self.applying_network = True
            until = None if preparation else self.network_deadline
            self.network_deadline = None
            payload = json.dumps({'user': preparation[3] if preparation else target_user, 'until': until})

            def done(network_code):
                self.applying_network = False
                if network_code == 0:
                    self.host_flags.update(network=True, network_until=until)
                    self.check_results['internet'] = None, 'После ограничения сети доступ не проверялся.'
                    self.update_readiness_labels()
                if preparation:
                    title, code, _, _ = preparation
                    self.show_preparation_complete()
                    result = code if network_code == 0 else 1
                    if network_code != 0:
                        self.append(f'Заключительный шаг отключения сети завершился с кодом {network_code}.')
                    elif code == 1:
                        self.append('Отключение сети выполнено. Ошибки предыдущих действий перечислены выше '
                                    'в строке «Требуют повторного запуска».')
                    self.action_done(title, result, refresh_checks=False, completed=True)
                    self.offer_restart(result)
                elif network_code == 0:
                    self.status.set('Интернет отключён.')
                else:
                    self.action_done('Отключение интернета', network_code, refresh_checks=False)

            label = 'Заключительный шаг — отключение сети…' if preparation else 'Отключение интернета…'
            self.execute(label,
                         lambda: self.stream('app', 'network-final', payload), done, show_log=bool(preparation),
                         determinate=bool(preparation), initial_percent=preparation[2] if preparation else 0)
            if preparation:
                self.current_task.set(PREPARATION_ACTIONS['network-disable'])

        def check_scanners(self):
            def done(result):
                self.update_diagnostics('check-result', 'scanner', result)
                self.status.set('Поиск сканеров завершён.')

            self.execute('Поиск сканеров…', scanner.status, done)

        def open_scanner(self):
            if self.busy or self.testing_environments or self.scanner_process:
                return
            try:
                process = self.scanner_process = subprocess.Popen([scanner.LAUNCHER], stdin=subprocess.DEVNULL)
            except OSError as error:
                messagebox.showerror('Подготовка сканера', str(error), parent=self.root)
                return
            self.append('Открыта утилита mos-scanner-prepare.')
            self.audit_external('scanner-settings')
            if self.peripherals_dialog and self.peripherals_dialog.winfo_exists():
                self.save_full_answers(scanner=True)
            self.update_buttons()

            def watch():
                process.wait()
                self.post_event(('scanner-done',))

            threading.Thread(target=watch, daemon=True).start()

        def action_done(self, label, code, refresh_checks=True, *, completed=False):
            if code == 0:
                self.status.set(f'{label} — готово.')
            elif code == 2:
                self.status.set(f'{label} — есть предупреждения. Подробности в журнале.')
            elif code == 130:
                self.status.set(f'{label} — остановлено.')
            elif code == 1 and completed:
                self.status.set(f'{label} — завершено с ошибками. Подробности в журнале.')
            else:
                self.status.set(f'{label} — ошибка или отмена, код {code}. Подробности в журнале.')
            if refresh_checks and code in (0, 1, 2, 130):
                self.check_readiness()

        def restore_network(self):
            if self.busy or self.checking or self.waiting_for_internet or self.finalizing_network or self.testing_environments:
                return
            question = ('Отменить таймер и включить сеть сейчас?' if self.host_flags.get('network_until')
                        else 'Восстановить настройки сети, сохранённые перед её отключением?')
            if not messagebox.askokcancel('Включить интернет', question,
                                          parent=self.root):
                return
            self.waiting_for_internet = True
            self.update_readiness_labels()

            def restore():
                try:
                    return self.stream('app', 'network-restore')
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    self.post_event(('log', str(error)))
                    return 1

            def done(code):
                if code:
                    self.waiting_for_internet = False
                    self.update_readiness_labels()
                    self.action_done('Восстановление сети', code, refresh_checks=False)
                    return
                self.host_flags.update(network=False, network_until=None)
                self.check_results['internet'] = None, 'Ожидание интернета…'
                self.status.set('Настройки сети восстановлены. Ожидание интернета…')
                self.update_readiness_labels()
                self.probe_restored_internet()

            self.execute('Восстановление сети…', restore, done, True)

        def probe_restored_internet(self):
            if not self.waiting_for_internet or self.closing.is_set():
                return

            def work():
                access = diagnostics.attempt(diagnostics.internet)
                self.post_event(('internet-after-restore', access))

            threading.Thread(target=work, daemon=True).start()

        def finish_internet_probe(self, access):
            if not self.waiting_for_internet or self.closing.is_set():
                return
            if access[0] is not True:
                self.root.after(2000, self.probe_restored_internet)
                return
            self.waiting_for_internet = False
            message = 'Доступ к интернету восстановлен.'
            self.status.set(message)
            self.append(message)
            self.check_readiness(online=access)
            messagebox.showinfo('Восстановление интернета', message, parent=self.root)

        def clock_offline(self):
            return bool(self.host_flags.get('network')) or self.check_results.get('internet', (None,))[0] is False

        def choose_clock_action(self):
            if self.clock_offline():
                self.show_manual_clock()
            else:
                self.synchronize_now()

        def show_manual_clock(self):
            if self.busy or self.finalizing_network:
                return
            now = datetime.now().astimezone()
            dialog = tk.Toplevel(self.root)
            dialog.title('Настроить время')
            dialog.transient(self.root)
            dialog.resizable(False, False)
            panel = ttk.Frame(dialog, padding=14)
            panel.pack(fill='both', expand=True)
            ttk.Label(panel, text=f'Местная дата и время · {now:%Z}').grid(
                row=0, column=0, columnspan=6, sticky='w', pady=(0, 8))
            fields = {}
            items = (('day', 'День', 1, 31, 2), ('month', 'Месяц', 1, 12, 2), ('year', 'Год', 1970, 9999, 4),
                     ('hour', 'Часы', 0, 23, 2), ('minute', 'Минуты', 0, 59, 2),
                     ('second', 'Секунды', 0, 59, 2))
            for column, (field, label, low, high, width) in enumerate(items):
                ttk.Label(panel, text=label).grid(row=1, column=column, sticky='w', padx=(0, 5))
                value = fields[field] = tk.StringVar(dialog, f'{getattr(now, field):0{width}d}')
                ttk.Spinbox(panel, from_=low, to=high, textvariable=value, width=max(width + 1, 4),
                            format=f'%0{width}.0f').grid(row=2, column=column, padx=(0, 5))

            def apply():
                try:
                    chosen = datetime(**{key: int(value.get()) for key, value in fields.items()})
                except ValueError:
                    messagebox.showerror('Настроить время', 'Проверьте дату и время.', parent=dialog)
                    return
                if self.busy or self.finalizing_network:
                    return
                dialog.destroy()
                self.execute('Установка даты и времени…',
                             lambda: self.stream('app', 'set-clock', chosen.strftime('%Y-%m-%d %H:%M:%S')),
                             lambda code: self.action_done('Настройка времени', code), True)

            ttk.Button(panel, text='Применить', command=apply, style='Action.TButton').grid(
                row=3, column=0, columnspan=6, sticky='e', pady=(12, 0))

        def synchronize_now(self):
            def done(code):
                if code == setup_actions.TIME_OFFLINE:
                    message = setup_actions.TIME_OFFLINE_MESSAGE
                    self.check_results['internet'] = False, message
                    self.update_readiness_labels()
                    self.status.set(message)
                    self.show_manual_clock()
                else:
                    self.action_done('Синхронизация времени', code)

            self.execute('Синхронизация времени…', lambda: self.stream('app', 'sync-clock'),
                         done, True)

        def choose_kernel(self):
            def query():
                return (backup_session.request({'action': 'kernel-versions'}) if backup_session
                        else setup_actions.kernel_versions())

            self.execute('Получение версий ядра из репозиториев…', query, self.show_kernel_versions)

        def show_kernel_versions(self, versions):
            if not versions:
                self.status.set('Доступные версии ядра не найдены.')
                messagebox.showinfo('Обновление ядра', self.status.get(), parent=self.root)
                return
            self.status.set('Выберите версию ядра.')
            dialog = tk.Toplevel(self.root)
            dialog.title('Обновление ядра Linux')
            dialog.transient(self.root)
            dialog.resizable(False, False)
            panel = ttk.Frame(dialog, padding=14)
            panel.pack(fill='both', expand=True)
            ttk.Label(panel, text=f'Работающее ядро — {os.uname().release}').pack(anchor='w')
            ttk.Label(panel, text='Версия для установки').pack(anchor='w', pady=(10, 3))
            labels = [f'{version} · ветка {branch}' for branch, version in (item.split('/') for item in versions)]
            selector = ttk.Combobox(panel, values=labels, state='readonly', width=34)
            selector.current(0)
            selector.pack(fill='x')
            ttk.Label(panel, text='Для загрузки нового ядра потребуется перезагрузка.',
                      style='Muted.TLabel').pack(anchor='w', pady=(8, 10))

            def install():
                selection = versions[selector.current()]
                _, version = selection.split('/')
                if messagebox.askokcancel('Установка ядра', f'Установить ядро {version}?', parent=dialog):
                    dialog.destroy()

                    def done(code):
                        if code == 0:
                            self.status.set(f'Ядро {version} установлено. Для загрузки нужна перезагрузка.')
                        else:
                            self.action_done('Установка ядра', code, refresh_checks=False)

                    self.execute(f'Установка ядра {version}…', lambda: self.stream('app', 'kernel-install', selection),
                                 done, show_log=True)

            buttons = ttk.Frame(panel)
            buttons.pack(fill='x')
            ttk.Button(buttons, text='Установить', command=install, style='Action.TButton').pack(side='right')
            ttk.Button(buttons, text='Закрыть', command=dialog.destroy).pack(side='right', padx=(0, 7))
            dialog.bind('<Escape>', lambda _event: dialog.destroy())

            def focus_picker(event):
                if event.widget == dialog:
                    dialog.grab_set()
                    selector.focus_set()

            dialog.bind('<Map>', focus_picker)

        def add_printer(self):
            device = self.selected()
            if not device or device.queue:
                return
            make_default = self.default.get()
            prompt = f'Создать постоянную очередь для {device.name}?'
            packages = printers.recipe(device).packages if printers.scheme(device.uri) not in printers.IPP else ()
            if packages:
                prompt += '\n\nПри необходимости будут установлены пакеты: ' + ', '.join(packages) + '.'
            if make_default:
                prompt += '\n\nПринтер будет назначен системным по умолчанию.'
            if not messagebox.askokcancel('Настройка принтера', prompt, parent=self.root):
                return
            send_test = messagebox.askyesno('Пробная страница', 'Отправить пробную страницу после настройки?',
                                             parent=self.root)
            payload = json.dumps({'device': asdict(device), 'default': make_default, 'test_page': send_test},
                                 ensure_ascii=False)
            previous_devices = list(self.devices)

            def install():
                code = self.stream('app', 'install', payload)
                if code:
                    raise RuntimeError('Не удалось завершить настройку принтера. Причина указана в журнале.')
                detected, warnings = printers.discover()
                devices = printers.merge_devices(detected + previous_devices)
                printers.mark_configured(devices)
                return devices, warnings

            def done(result):
                self.default.set(False)
                self.show_devices(result)
                self.status.set('Пробная страница отправлена в очередь CUPS.' if send_test else
                                'Настройка принтера завершена. Подробности в журнале.')
                self.tabs.select(self.printers_tab)
                self.check_readiness()

            self.execute('Настройка принтера…', install, done, True)

        def print_selected_test_page(self):
            device = self.selected()
            if not device or not device.queue:
                return

            def done(code):
                if code == 0:
                    self.status.set('Пробная страница отправлена в очередь CUPS.')
                else:
                    self.action_done('Пробная печать', code, refresh_checks=False)

            self.execute('Отправка пробной страницы…', lambda: self.stream('app', 'test-print', device.queue),
                         done)

        def open_recipe(self):
            device = self.selected()
            webbrowser.open(printers.recipe(device).url if device else printers.CATEGORY)

        def open_print_settings(self, parent=None):
            try:
                subprocess.Popen(['/usr/bin/kcmshell5', 'kcm_printer_manager'],
                                 stdin=subprocess.DEVNULL, start_new_session=True)
            except OSError as error:
                messagebox.showerror('Ручная настройка принтера',
                                     f'Не удалось открыть настройки принтеров KDE.\n{error}',
                                     parent=parent or self.root)
            else:
                self.audit_external('printer-settings')

        def audit_external(self, operation):
            def work():
                try:
                    self.read_recovery('recovery-external', operation=operation)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    self.post_event(('log', f'Не удалось записать действие в историю: {error}'))

            threading.Thread(target=work, daemon=True).start()

        def offer_restart(self, code):
            self.finish_preparation_timer()
            status = {0: 'Настройка завершена.', 2: 'Настройка завершена с предупреждениями.',
                      1: 'Настройка завершена с ошибками. Подробности в журнале.'}[code]
            answer = self.preparation_answers.get('reboot')
            if answer is None:
                answer = messagebox.askyesno(
                    'Настройка завершена', f'{status}\n{self.preparation_elapsed.get()}.\n\nПерезагрузить компьютер сейчас?',
                    parent=self.root)
            self.save_full_answers(reboot=answer, printer=self.preparation_answers.get('printer', False),
                                   scanner=self.preparation_answers.get('scanner', False),
                                   network=self.preparation_answers.get('network', False))
            self.full_run_profile = None
            if answer:
                self.reboot_now()

        def reboot_now(self):
            def done(code):
                self.status.set('Запрошена перезагрузка.' if code == 0 else 'Перезагрузка не запущена. Подробности в журнале.')

            self.execute('Запрос на перезагрузку…', lambda: self.stream('app', 'reboot'), done, True)

        def restart(self):
            if messagebox.askokcancel('Перезагрузка', 'Перезагрузить этот компьютер сейчас?', parent=self.root):
                self.reboot_now()

        def close(self):
            if self.busy:
                messagebox.showinfo('Операция выполняется', 'Дождитесь завершения текущей операции.', parent=self.root)
            elif self.checking or self.testing_environments:
                if self.pending_network:
                    self.cancel_final_network()
                self.closing.set()
                self.root.withdraw()
            else:
                self.root.destroy()

    root = tk.Tk(className='GIAPrepare')
    App(root)
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description='Графическая и консольная подготовка ГИА на МОС12')
    parser.add_argument('--user', help='обычная учётная запись для настроек рабочего стола при запуске от root')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('-full', '-f', nargs='?', const='', metavar='ПРОФИЛЬ', help='полная подготовка, необязательный JSON или HTTPS')
    modes.add_argument('-manual', '-m', metavar='ПРОФИЛЬ', help='выполнить действия из JSON')
    modes.add_argument('--build-bundle', choices=tuple(exam_software.PROFILES),
                       help='собрать комплект RPM для koge, kege или all')
    parser.add_argument('--offline-bundle', metavar='АРХИВ', help='локальный комплект RPM для -full или -manual')
    parser.add_argument('--output', metavar='АРХИВ', help='куда сохранить комплект с --build-bundle')
    parser.add_argument('--include-stations', action='store_true', help='добавить станции в создаваемый комплект')
    modes.add_argument('--undo-profile', metavar='ПРОФИЛЬ', help='отменить действия из JSON по локальной истории')
    modes.add_argument('--check-readiness', action='store_true', help='проверить готовность к экзаменам')
    modes.add_argument('--check-ides', action='store_true', help='выполнить тесты установленных сред программирования')
    modes.add_argument('--status', action='store_true', help='система, время, ядро, репозитории и готовность к экзаменам')
    modes.add_argument('--discover', action='store_true', help='вывести результат поиска принтеров в JSON')
    modes.add_argument('--admin', choices=('launch-check', 'discover', 'install', 'auto-printer', 'test-print', 'reboot', 'software-plan', 'software-install',
                                            'backups', 'backup-session', 'network-restore', 'network-final',
                                            'sync-clock', 'set-clock', 'kernel-install', 'prepare', 'prepare-piped',
                                            'app-update', 'station-install', 'cryptopro-install', 'recovery', 'participants'),
                        help=argparse.SUPPRESS)
    exam_modes = parser.add_mutually_exclusive_group()
    exam_modes.add_argument('-print', dest='exam_mode', action='store_const', const='written',
                            help='с -full подготовить письменные экзамены')
    exam_modes.add_argument('-comp', dest='exam_mode', action='store_const', const='computer',
                            help='с -full подготовить компьютерные экзамены')
    levels = parser.add_mutually_exclusive_group()
    levels.add_argument('-9', dest='exam_level', action='store_const', const='9',
                        help='подготовить только ГИА-9')
    levels.add_argument('-11', dest='exam_level', action='store_const', const='11',
                        help='подготовить только ГИА-11')
    parser.add_argument('payload', nargs='?', default='', help=argparse.SUPPRESS)
    arguments = sys.argv[1:]
    aliases = {'status': '--status', 'статус': '--status', 'readiness': '--check-readiness', 'check-ides': '--check-ides'}
    if arguments and arguments[0] in aliases:
        arguments = [aliases[arguments[0]], *arguments[1:]]
    args = parser.parse_args(arguments)
    if args.full == '' and args.payload:
        args.full, args.payload = args.payload, ''
    if args.exam_mode and args.full is None:
        parser.error('-print и -comp используются с -full или -f.')
    if args.exam_level and not args.exam_mode:
        parser.error('-9 и -11 используются с -print или -comp.')
    if args.offline_bundle and args.full is None and not args.manual:
        parser.error('--offline-bundle используется с -full или -manual.')
    if (args.output or args.include_stations) and not args.build_bundle:
        parser.error('--output и --include-stations используются с --build-bundle.')
    try:
        if args.build_bundle:
            install_bundle.create(args.output or install_bundle.FILENAME, args.build_bundle, args.include_stations)
            return 0
        if args.admin:
            return administrative(args.admin, args.payload)
        if args.payload:
            parser.error('Получен лишний аргумент.')
        if args.undo_profile:
            if os.geteuid() != 0:
                raise RuntimeError('Запустите отмену по профилю через sudo.')
            actions = recovery.read_profile(args.undo_profile, RECOVERY_LABELS)
            user = preparation_user(args.user) if args.user else None
            report = recovery.undo(actions=actions, user=user)
            for item in report:
                marker = {True: '✓', False: '✗', None: '—'}[item['ok']]
                detail = item['detail'] or 'Восстановлено исходное состояние.'
                print(f'{marker} {RECOVERY_LABELS[item["action"]]} · {detail}', flush=True)
            return 2 if any(item['ok'] is not True for item in report) else 0
        if args.full is not None or args.manual:
            scope = None
            if args.exam_mode:
                level = args.exam_level or 'both'
                scope = (f'{args.exam_mode}-{level}', targeted_preparation_actions(args.exam_mode, level))
            return console.prepare(args, run_preparation, PREPARATION_ACTIONS, CONDITIONAL_ACTIONS, preparation_user,
                                   scope=scope, scope_actions=targeted_preparation_actions)
        if args.check_ides:
            return console.check_environments()
        if args.status or args.check_readiness:
            user = preparation_user(args.user) if os.geteuid() == 0 else None
            return console.show_readiness(user, system=args.status)
        elif args.discover:
            print(printers.discovery_json(privileged=os.geteuid() == 0))
        else:
            session = BackupSession()
            try:
                if session.authorize():
                    gui(args.user, session)
            finally:
                session.close()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, ImportError) as exc:
        print(f'Ошибка: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == '__main__':
    sys.exit(main())
