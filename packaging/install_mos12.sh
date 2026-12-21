#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

if [[ ${1:-} == --help ]]; then
    echo 'Использование: sudo bash install_mos12.sh [--user ИМЯ]'
    exit 0
fi
if (( EUID != 0 )); then
    echo 'Для установки приложения нужны права root.' >&2
    exit 1
fi

target=${SUDO_USER:-}
update=false
if [[ $# -eq 1 && $1 == --update ]]; then
    target=''
    update=true
elif (( $# > 0 )); then
    [[ $# -eq 2 && $1 == --user && -n $2 ]] || exit 64
    target=$2
fi
if [[ -n $target ]]; then
    uid=$(id -u -- "$target")
    (( uid != 0 )) || { echo 'Для ярлыка укажите обычного пользователя.' >&2; exit 64; }
fi

source_dir=$(dirname -- "$(readlink -f -- "$0")")
app_dir=/opt/dno-gia
if rpm -q --quiet dno-gia; then
    echo 'Установлена RPM-версия. Обновите пакет dno-gia через DNF или из приложения.' >&2
    exit 1
fi
for required in gia_gui.py bug_report.py console.py preparation_profile.py release_updates.py cryptopro_license.py ext4_backups.py license_dialog.py exam_software.py btrfs_backups.py user_backups.py usb_automount.py printers.py scanner.py startup_diagnostics.py station_versions.py station-versions.json ide_checks.py setup_actions.py DNO_Prepare_GIA_2026_9.sh gia_askpass.sh \
        gia-admin dno-gia dno-gia.desktop dno-gia.png dno-gia-header.png ru.dno.gia.policy; do
    [[ -f $source_dir/$required ]] || { echo "Отсутствует файл $required" >&2; exit 1; }
done
if ! /usr/bin/python3 -Es -c 'import tkinter, rpm' >/dev/null 2>&1; then
    echo 'Установите пакеты tkinter3 и python3-rpm и повторите установку приложения.' >&2
    exit 1
fi
if ! command -v pkexec >/dev/null 2>&1; then
    echo 'Для административных действий установленного приложения требуется pkexec.' >&2
    exit 1
fi
setup_package=setup-gia
if ! rpm -q --quiet setup-gia && { rpm -q --quiet setup-gia-9 || ! dnf -q list --available setup-gia >/dev/null 2>&1; }; then
    setup_package=setup-gia-9
fi
required_packages=("$setup_package" mos-scanner-prepare)
missing_packages=()
for package in "${required_packages[@]}"; do
    if ! rpm -q --quiet "$package"; then
        missing_packages+=("$package")
    fi
done
if (( ${#missing_packages[@]} > 0 )); then
    echo "Устанавливаем обязательные пакеты: ${missing_packages[*]}"
    if ! dnf -y install "${missing_packages[@]}" || ! rpm -q --quiet "${required_packages[@]}"; then
        echo 'Не удалось установить обязательные пакеты. Проверьте вывод DNF и повторите установку.' >&2
        exit 1
    fi
fi
if ! command -v Xvfb >/dev/null 2>&1 || ! command -v xwininfo >/dev/null 2>&1 || ! command -v xauth >/dev/null 2>&1; then
    dnf -y install x11-server-xvfb xwininfo xauth || echo 'Пакеты для проверки графических сред можно доустановить позже.' >&2
fi
if ! command -v bwrap >/dev/null 2>&1; then
    dnf -y install bubblewrap || echo 'Пакет bubblewrap для проверки Wing 101 можно доустановить позже.' >&2
fi

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$source_dir/dno-gia.desktop"
fi
menu_file=/usr/local/share/applications/dno-gia.desktop
policy_file=/usr/share/polkit-1/actions/ru.dno.gia.policy
install -d -m 755 -o root -g root -- "$app_dir" "${menu_file%/*}"
stage=$(mktemp -d "$app_dir/.install.XXXXXXXX")
destinations=()
changed=0
committed=false
cleanup() {
    local status=$? index destination
    if [[ $update == true && $committed == false ]]; then
        for (( index = changed - 1; index >= 0; index-- )); do
            destination=${destinations[index]}
            if [[ -e $stage/rollback/$index ]]; then
                cp -aT -- "$stage/rollback/$index" "$destination" || echo "Не удалось вернуть $destination." >&2
            else
                rm -f -- "$destination" || echo "Не удалось удалить $destination." >&2
            fi
        done
    fi
    rm -rf -- "$stage"
    return "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
install -m 644 -o root -g root -- "$source_dir"/{gia_gui.py,bug_report.py,console.py,preparation_profile.py,release_updates.py,cryptopro_license.py,ext4_backups.py,license_dialog.py,exam_software.py,btrfs_backups.py,user_backups.py,usb_automount.py,printers.py,scanner.py,startup_diagnostics.py,station_versions.py,station-versions.json,ide_checks.py,setup_actions.py} "$stage/"
install -m 644 -o root -g root -- "$source_dir"/{dno-gia.png,dno-gia-header.png} "$stage/"
install -m 644 -o root -g root -- "$source_dir"/{pkgIndex.tcl,tkdnd*.tcl,libtkdnd2.9.4.so,TKDND-LICENSE} "$stage/"
install -m 755 -o root -g root -- "$source_dir"/{DNO_Prepare_GIA_2026_9.sh,gia_askpass.sh,gia-admin,dno-gia} "$stage/"
app_files=("$stage"/*)
for file in "${app_files[@]}"; do
    if [[ ${file##*/} == dno-gia ]]; then
        destinations+=(/usr/bin/dno-gia)
    else
        destinations+=("$app_dir/${file##*/}")
    fi
done
destinations+=("$policy_file" "$menu_file")
if [[ $update == true ]]; then
    mkdir -- "$stage/rollback"
    for index in "${!destinations[@]}"; do
        destination=${destinations[index]}
        if [[ -e $destination || -L $destination ]]; then
            [[ -f $destination && ! -L $destination ]] || { echo "Проверьте файл $destination." >&2; exit 1; }
            cp -a -- "$destination" "$stage/rollback/$index"
        fi
    done
fi
for index in "${!app_files[@]}"; do
    changed=$((changed + 1))
    mv -fT -- "${app_files[index]}" "${destinations[index]}"
done
changed=$((changed + 1))
install -m 644 -o root -g root -- "$source_dir/ru.dno.gia.policy" "$policy_file"
changed=$((changed + 1))
install -m 644 -o root -g root -- "$source_dir/dno-gia.desktop" "$menu_file"
committed=true
echo 'Подготовка к ГИА добавлена в меню «Утилиты».'

if [[ -n $target ]]; then
    runuser -u "$target" -- /bin/bash -s -- "$menu_file" <<'DESKTOP'
set -euo pipefail
desktop=$(xdg-user-dir DESKTOP)
home=$(realpath -m -- "$HOME")
if [[ $(realpath -m -- "$desktop") != "$home/"* ]]; then
    echo 'Безопасный путь рабочего стола в домашнем каталоге не найден.' >&2
    exit 1
fi
mkdir -p -- "$desktop"
target=$desktop/dno-gia.desktop
if [[ -e $target || -L $target ]]; then
    if [[ -f $target && ! -L $target ]] && cmp -s -- "$1" "$target"; then
        chmod 755 -- "$target"
    elif [[ -f $target && ! -L $target ]] && {
        cmp -s -- "$target" <(sed 's|^Name=Подготовка ПК к ГИА 2027$|Name=Подготовка к ГИА|' "$1") ||
        cmp -s -- "$target" <(sed -e 's|^Name=Подготовка ПК к ГИА 2027$|Name=Подготовка к ГИА|' \
                                  -e 's|^Icon=/opt/dno-gia/dno-gia\.png$|Icon=applications-education|' "$1")
    }; then
        install -m 755 -- "$1" "$target"
    else
        echo "Существующий файл $target отличается от ярлыка приложения. Проверьте его вручную." >&2
        exit 1
    fi
else
    install -m 755 -- "$1" "$target"
fi
echo "Ярлык на рабочем столе: $target"
DESKTOP
fi
