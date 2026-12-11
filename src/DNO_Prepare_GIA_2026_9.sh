#!/bin/bash

# ==========================================
# ⚙️ НАСТРОЙКИ СКРИПТА
# ==========================================

# Выполнять скрипт change_refind? (true - ДА, false - НЕТ)
EXECUTE_REFIND=true

# Очищать рабочий стол перед созданием ярлыков (с бэкапом)? (true - ДА, false - НЕТ)
CLEAR_DESKTOP=true

# Создавать ярлыки на рабочем столе? (true - ДА, false - НЕТ)
CREATE_SHORTCUTS=true

# Включить автомонтирование флешек в KDE? (true - ДА, false - НЕТ)
ENABLE_AUTOMOUNT=true

# Резервное копирование и очистка старых конфигов GIA? (true - ДА, false - НЕТ)
BACKUP_GIA_CONFIGS=true

# Выполнять настройку системы через утилиту setup-gia-9? (true - ДА, false - НЕТ)
RUN_SETUP_GIA_9=true

# Настроить режимы питания для экзамена (true - ДА, false - НЕТ).
DISABLE_BATTERY_PM=true

# Изменить имя ПК на случайное (mos-XXXXXX) и сбросить machine-id? (true - ДА, false - НЕТ)
RANDOMIZE_HOSTNAME=true

# Перезагрузка выполняется только по явной команде.
REBOOT_AFTER=false

# 📦🖥️ СПИСОК ПРИЛОЖЕНИЙ (для установки пакетов и вывода ярлыков на рабочий стол)
GIA_APPS=("GIA11_PPE" "GIA09_PPE_MSK" "koge" "setup-gia-9" "mos-scanner-prepare" "mos-usb-repair")
STATION_SHORTCUTS=(GIA09_PPE_MSK GIA11_PPE 'koge|Koge')
IDE_SHORTCUTS=(codeblocks 'PascalABCNETLinux|pascalabcnet' 'idle3.11|idle3' wing-101
               'pycharm-community|jetbrains-pycharm-ce' 'vscode|code|com.visualstudio.code'
               'dno-exam-eclipse|eclipse|org.eclipse.Java' kumir2-classic basic256)
EXAM_DESKTOP_SHORTCUTS=(libreoffice-writer libreoffice-calc libreoffice-impress 'mc|midnight-commander'
                        'chromium-browser|chromium|org.chromium.Chromium'
                        'firefox|mozilla-firefox|org.mozilla.firefox|firefox-esr'
                        'ru.yandex.desktop.browser|yandex-browser|yandex-browser-stable' 'org.kde.ark|ark|ark5')
EXTRA_SHORTCUTS=("${EXAM_DESKTOP_SHORTCUTS[@]}" dno-gia 'arc-browser|company.thebrowser.Arc|net.arc.Arc|arc'
                 mos-usb-repair 'org.kde.kamoso|kamoso')

# Ссылки на файлы
URL_REFIND="https://cloud-edu.mos.ru/s/Fc5cToSTjyzpbed/download/change_refind.sh"

# Зеркала файлов
URL_REFIND_MIRROR="https://wiki.dno-it.ru/other_uploads/change_refind.sh"

# ==========================================


desktop_command_exists() {
    local directory=$1 command=$2 entry
    [[ -n $command ]] || return 1
    for entry in "$directory"/*.desktop; do
        [[ -f $entry && -r $entry ]] || continue
        if [[ $(sed -n 's/^Exec=//p; /^Exec=/q' "$entry") == "$command" ]]; then
            return 0
        fi
    done
    return 1
}

copy_desktop_shortcut() {
    local source=$1 directory=$2 target
    target="$directory/${source##*/}"
    if [[ ! -e $target && ! -L $target ]]; then
        desktop_command_exists "$directory" "$(sed -n 's/^Exec=//p; /^Exec=/q' "$source")" && return 0
        install -m 755 -- "$source" "$target" || return
        echo "Создан ярлык: ${target##*/}"
    fi
}

terminal_shortcut() {
    local directory=$1 id=$2 name=$3 executable=$4 icon=$5 target
    [[ -x $executable && $executable =~ ^/[a-zA-Z0-9_.+/-]+$ ]] || return 0
    target="$directory/$id.desktop"
    if [[ ! -e $target && ! -L $target ]]; then
        desktop_command_exists "$directory" "$executable" && return 0
        ( set -o noclobber
          printf '[Desktop Entry]\nType=Application\nName=%s\nExec=%s\nTryExec=%s\nIcon=%s\nTerminal=true\n' \
              "$name" "$executable" "$executable" "$icon" > "$target"
        ) && chmod 755 -- "$target" || return
        echo "Создан ярлык: $name"
    fi
}

copy_office_shortcuts() {
    local desktop=$1 directory source name
    shift
    local -a packages sources=()
    for directory in "$@"; do
        [[ -d $directory ]] || continue
        for source in "$directory"/*.desktop; do
            [[ -f $source ]] && sources+=("$source")
        done
    done
    mapfile -t packages < <(rpm -qa --qf '%{NAME}\n' | grep -Ei '^(myoffice|r7[-.]?office|r7[-.]?desktop(editors)?)([-.]|$)' | sort -u)
    if (( ${#packages[@]} )); then
        while IFS= read -r source; do
            if [[ $source == /opt/*.desktop && -f $source ]]; then
                sources+=("$source")
            fi
        done < <(rpm -ql "${packages[@]}")
    fi
    for source in "${sources[@]}"; do
        name=${source##*/}
        case ${name,,} in
            r7-office-imageviewer.desktop|r7-office-videoplayer.desktop) continue ;;
        esac
        case ${name,,} in
            *myoffice*|*r7office*|*r7-office*|*r7desktop*|*r7-desktop*) ;;
            *) grep -Eqi '^Name(\[[^]]+\])?=.*(Мой[ -]?Офис|My[ -]?Office|[RР][ -]?7[ -]?(Office|Офис))' "$source" || continue ;;
        esac
        grep -qx 'Type=Application' "$source" || continue
        grep -q '^Exec=.' "$source" || continue
        grep -Eq '^(NoDisplay|Hidden)=true$' "$source" && continue
        copy_desktop_shortcut "$source" "$desktop" || return
    done
    return 0
}

apply_user_config() {
    if (( EUID == 0 )); then
        echo "Пользовательские настройки нужно применять без прав root."
        return 1
    fi
    local phase=$1
    shift
    local shortcuts=$1 clear=$2 automount=$3 backup=$4
    local exam_scope=${5:-}
    local -a station_apps=("${STATION_SHORTCUTS[@]}") config_folders=(EGKR_MSK GIA09_PPE_MSK GIA11_PPE koge Koge)
    case $exam_scope in
        '') ;;
        written-9) station_apps=(GIA09_PPE_MSK); config_folders=(GIA09_PPE_MSK) ;;
        written-11|computer-11) station_apps=(GIA11_PPE); config_folders=(GIA11_PPE) ;;
        written-both) station_apps=(GIA09_PPE_MSK GIA11_PPE); config_folders=(GIA09_PPE_MSK GIA11_PPE) ;;
        computer-9) station_apps=('koge|Koge'); config_folders=(koge Koge) ;;
        computer-both) station_apps=('koge|Koge' GIA11_PPE); config_folders=(koge Koge GIA11_PPE) ;;
        *) return 64 ;;
    esac
    local desktop stamp config_dir folder app target backup_dir desktop_config
    if [[ $shortcuts == true || $clear == true || $backup == true ]]; then
        local backup_lock
        exec {backup_lock}< "$HOME" || return
        flock -n "$backup_lock" || { echo 'Рабочий стол или конфигурации уже изменяются другой операцией.'; return 1; }
    fi
    stamp=$(date +%Y%m%d_%H%M%S_%N)
    config_dir=${XDG_CONFIG_HOME:-$HOME/.config}
    mkdir -p -- "$config_dir" || return

    if [[ $phase == battery || $phase == power-saving ]]; then
        echo '🔋 Настройка режимов питания в KDE…'
        local writer profile idle_time profiles_config="$config_dir/powermanagementprofilesrc"
        writer=$(command -v kwriteconfig5 || command -v kwriteconfig6) || return
        if [[ $phase == power-saving ]]; then
            "$writer" --file "$profiles_config" --group AC --group DimDisplay --key idleTime --delete || return
            "$writer" --file "$profiles_config" --group AC --group DPMSControl --key idleTime -- -1 || return
            "$writer" --file "$profiles_config" --group AC --group SuspendSession --key idleTime 0 || return
            "$writer" --file "$profiles_config" --group AC --group HandleButtonEvents --key lidAction 0 || return
        fi
        for profile in Battery LowBattery; do
            idle_time=3600000
            [[ $profile != LowBattery ]] || idle_time=300000
            "$writer" --file "$profiles_config" --group "$profile" --group SuspendSession --key idleTime "$idle_time" || return
            "$writer" --file "$profiles_config" --group "$profile" --group SuspendSession --key suspendType 1 || return
            "$writer" --file "$profiles_config" --group "$profile" --group SuspendSession --key suspendThenHibernate false || return
            "$writer" --file "$profiles_config" --group "$profile" --group HandleButtonEvents --key lidAction 1 || return
        done
        echo 'От батареи: сон после 60 минут простоя (5 минут при низком заряде) или при закрытии крышки.'
        local power_bus="/run/user/$(id -u)/bus" power_service=org.kde.Solid.PowerManagement
        if [[ -S $power_bus ]] && busctl --address="unix:path=$power_bus" --timeout=5s call "$power_service" \
            /org/kde/Solid/PowerManagement "$power_service" refreshStatus >/dev/null 2>&1; then
            echo 'Профили питания применены в текущем сеансе KDE.'
        else
            echo 'Профили питания вступят в силу при следующем входе в KDE.'
        fi
        return 0
    fi

    if [[ $shortcuts == true || $clear == true ]]; then
        echo '🖥️ Настройка рабочего стола…'
        desktop_config=$(xdg-user-dir DESKTOP 2>/dev/null) || desktop_config=''
        if [[ $desktop_config == "$HOME/"* && -d $desktop_config ]]; then
            desktop=$desktop_config
        elif [[ -d $HOME/Рабочий\ стол ]]; then
            desktop="$HOME/Рабочий стол"
        else
            desktop="$HOME/Desktop"
        fi
        if [[ $(realpath -m -- "$desktop") != "$(realpath -m -- "$HOME")/"* ]]; then
            echo 'Рабочий стол должен находиться внутри домашнего каталога. Проверьте путь.'
            return 1
        fi
        if [[ $clear == true && -d $desktop ]] && [[ -n $(ls -A -- "$desktop") ]]; then
            backup_dir="$HOME/.desktop_backup_$stamp"
            mv -T -- "$desktop" "$backup_dir" || return
            echo "Резервная копия рабочего стола: $backup_dir"
        fi
        mkdir -p -- "$desktop" || return
        if [[ $shortcuts == true ]]; then
            local entry directory executable candidate found=false
            local -a apps variants application_dirs=(
                "${XDG_DATA_HOME:-$HOME/.local/share}/applications"
                "$HOME/.local/share/flatpak/exports/share/applications"
                /usr/local/share/applications /usr/share/applications
                /var/lib/flatpak/exports/share/applications
            )
            case $phase in
                stations) apps=("${station_apps[@]}") ;;
                ides) apps=("${IDE_SHORTCUTS[@]}" "${EXAM_DESKTOP_SHORTCUTS[@]}") ;;
                extra) apps=("${EXTRA_SHORTCUTS[@]}") ;;
                *) apps=("${GIA_APPS[@]}") ;;
            esac
            for entry in "${apps[@]}"; do
                case $entry in
                    setup-gia-9|mos-scanner-prepare) continue ;;
                esac
                if [[ $phase == ides ]]; then
                    case "$exam_scope:$entry" in
                        computer-9:vscode\|*|computer-9:dno-exam-eclipse\|*|computer-11:basic256) continue ;;
                    esac
                fi
                IFS='|' read -ra variants <<< "$entry"
                for app in "${variants[@]}"; do
                    for directory in "${application_dirs[@]}"; do
                        target="$directory/$app.desktop"
                        [[ -f $target ]] || continue
                        found=true
                        copy_desktop_shortcut "$target" "$desktop" || return
                        break 2
                    done
                done
            done
            if [[ $phase == ides && $exam_scope != computer-9 ]]; then
                executable=''
                while IFS= read -r candidate; do
                    if [[ $candidate == /usr/lib/jvm/*/bin/jshell && -x $candidate ]]; then
                        executable=$candidate
                        break
                    fi
                done < <(rpm -ql java-11-openjdk-devel 2>/dev/null)
                if [[ -z $executable ]] && command -v javac >/dev/null; then
                    executable=$(command -v jshell || true)
                fi
                if [[ -n $executable ]]; then
                    terminal_shortcut "$desktop" dno-gia-java-jdk 'Java JDK (JShell)' "$executable" java || return
                    found=true
                fi
            fi
            if [[ $phase == ides || $phase == extra ]]; then
                copy_office_shortcuts "$desktop" "${application_dirs[@]}" || return
                if [[ ! -e $desktop/mc.desktop && ! -e $desktop/midnight-commander.desktop ]]; then
                    executable=$(command -v mc || true)
                    if [[ -n $executable ]]; then
                        terminal_shortcut "$desktop" mc 'Midnight Commander' "$executable" utilities-terminal || return
                        found=true
                    fi
                fi
            fi
            [[ $found == true || $phase == ides || $phase == extra ]] || echo 'Установленные приложения с ярлыками для этой группы не найдены.'
        fi
        target=/usr/local/share/applications/dno-gia.desktop
        if [[ $phase == desktop && -f $target && ! -e $desktop/dno-gia.desktop && ! -L $desktop/dno-gia.desktop ]]; then
            install -m 755 -- "$target" "$desktop/dno-gia.desktop" || return
        fi
    fi

    if [[ $automount == true ]]; then
        echo "💾 Настройка автомонтирования известных устройств в KDE для $(id -un)…"
        local writer reader key kded_config=kded5rc helper volumes udi mounted windows_mounted=false
        local automount_config="$config_dir/kded_device_automounterrc"
        writer=$(command -v kwriteconfig5 || command -v kwriteconfig6) || return
        reader=$(command -v "kreadconfig${writer: -1}") || return
        [[ $writer != */kwriteconfig6 ]] || kded_config=kded6rc
        helper=$(realpath -- "$(dirname -- "${BASH_SOURCE[0]}")/usb_automount.py") || return
        volumes=$(/usr/bin/python3 "$helper") || return

        local user_bus="/run/user/$(id -u)/bus" service="org.kde.${kded_config%rc}"
        local -a kded_call=(busctl --address="unix:path=$user_bus" --timeout=5s call "$service" /kded "$service")
        if [[ -S $user_bus ]]; then
            "${kded_call[@]}" unloadModule s device_automounter >/dev/null 2>&1 || true
        fi

        local autostart_entry="$config_dir/autostart/dno-gia-usb.desktop"
        if [[ -f $autostart_entry ]] && grep -Fxq 'Name=DNO GIA USB automount' "$autostart_entry"; then
            pkill -TERM -u "$(id -u)" -fx "/usr/bin/python3 $helper" || true
        fi
        while read -r udi mounted; do
            [[ -n $udi ]] || continue
            for key in EverMounted LastSeenMounted ForceAttachAutomount ForceLoginAutomount ForceAutomount; do
                "$writer" --file "$automount_config" --group Devices --group "$udi" --key "$key" --delete || return
            done
            [[ $mounted != 1 ]] || windows_mounted=true
        done <<< "$volumes"
        "$writer" --file "$automount_config" --group General --key AutomountUnknownDevices false || return
        for key in AutomountOnLogin AutomountOnPlugin AutomountEnabled; do
            "$writer" --file "$automount_config" --group General --key "$key" true || return
            if [[ $("$reader" --file "$automount_config" --group General --key "$key") != true ]]; then
                echo "Не удалось подтвердить настройку KDE $key в $automount_config."
                return 1
            fi
        done
        "$writer" --file "$config_dir/$kded_config" --group Module-device_automounter --key autoload true || return
        mkdir -p -- "${autostart_entry%/*}" || return
        printf '[Desktop Entry]\nType=Application\nName=DNO GIA Known USB automount\nExec=/usr/bin/python3 "%s" --watch\nOnlyShowIn=KDE;\nNoDisplay=true\n' \
            "$helper" > "$autostart_entry" || return
        if [[ -S $user_bus ]]; then
            # KDED keeps the autoload settings in memory for the active session.
            "${kded_call[@]}" setModuleAutoloading sb device_automounter true >/dev/null 2>&1 || true
            local -a desktop_env=(env "XDG_RUNTIME_DIR=${user_bus%/*}" "DBUS_SESSION_BUS_ADDRESS=unix:path=$user_bus" "XDG_CONFIG_HOME=$config_dir")
            if ! "${desktop_env[@]}" timeout 5s systemctl --user is-active --quiet dno-gia-usb-automount.service &&
                ! "${desktop_env[@]}" timeout 5s systemd-run --user --unit=dno-gia-usb-automount --collect --quiet \
                    --setenv="XDG_CONFIG_HOME=$config_dir" /usr/bin/python3 "$helper" --watch; then
                echo 'Помощник автомонтирования запустится при следующем входе в KDE.'
            fi
        fi
        if [[ $windows_mounted == true ]]; then
            echo 'Внутренний раздел Windows уже смонтирован. Настройки вступят в силу после выхода и повторного входа в KDE.'
        elif [[ -S $user_bus ]]; then
            if [[ $("${kded_call[@]}" loadModule s device_automounter 2>/dev/null) == 'b true' ]] &&
                [[ $("${kded_call[@]}" isModuleAutoloaded s device_automounter 2>/dev/null) == 'b true' ]] &&
                [[ $("${kded_call[@]}" loadedModules 2>/dev/null) == *'"device_automounter"'* ]]; then
                echo 'Автомонтирование известных устройств применено. Модуль KDE запущен.'
            else
                echo 'Настройки записаны, но KDE не подтвердил запуск модуля автомонтирования. Выйдите из сеанса KDE и войдите снова.'
                return 1
            fi
        else
            echo 'Автомонтирование известных устройств включится при следующем входе в KDE.'
        fi
    fi

    if [[ $backup == true ]]; then
        echo '🧹 Резервное копирование старых конфигураций ГИА…'
        backup_dir="$config_dir/DNO_GIA_BACKUP/$stamp"
        for folder in "${config_folders[@]}"; do
            if [[ -d $config_dir/$folder ]]; then
                mkdir -p -- "$backup_dir" || return
                mv -- "$config_dir/$folder" "$backup_dir/" || return
                echo "Перенесено: $backup_dir/$folder"
            fi
        done
    fi
}

if [[ ${1:-} == --user-config ]]; then
    shift
    apply_user_config "$@"
    exit $?
fi

TARGET_USER=${SUDO_USER:-}
if [[ -z $TARGET_USER && ${PKEXEC_UID:-} =~ ^[0-9]+$ && $PKEXEC_UID != 0 ]]; then
    TARGET_USER=$(getent passwd "$PKEXEC_UID" | cut -d: -f1)
fi
STEP=''
EXAM_SCOPE=''
declare -A STEP_FUNCTIONS=(
    [sync-time]=sync_time
    [refind]=configure_refind
    [google-key]=refresh_google_key
    [system-update]=run_system_update
    [usb-repair]=install_usb_repair
    [webcam-recorder]=install_webcam_recorder
    [cryptopro]=install_cryptopro
    [gia-packages]=install_gia_packages
    [station-gia9]=install_station_gia9
    [station-written-gia9]=install_station_written_gia9
    [station-koge]=install_station_koge
    [station-gia11]=install_station_gia11
    [desktop-backup]=backup_desktop
    [shortcuts]=create_shortcuts
    [shortcuts-stations]=create_station_shortcuts
    [shortcuts-ides]=create_ide_shortcuts
    [shortcuts-extra]=create_extra_shortcuts
    [automount]=enable_automount
    [gia-configs]=backup_gia_configs
    [setup-gia-9]=configure_gia
    [battery]=configure_battery
    [power-saving]=configure_power_saving
    [machine-id]=reset_machine_identity
    [report]=report_packages
)

while (( $# )); do
    case $1 in
        --reboot) REBOOT_AFTER=true ;;
        --step)
            [[ $# -ge 2 && $2 =~ ^[a-z0-9-]+$ && -n ${STEP_FUNCTIONS[$2]:-} ]] || {
                echo 'Неизвестное действие. Доступные действия выводит --list-steps.' >&2
                exit 64
            }
            STEP=$2
            shift ;;
        --list-steps)
            printf '%s\n' "${!STEP_FUNCTIONS[@]}" | LC_ALL=C sort
            exit 0 ;;
        --user)
            [[ $# -ge 2 && $2 =~ ^[[:alnum:]_.@][[:alnum:]_.@-]*$ ]] || exit 64
            TARGET_USER=$2
            shift ;;
        --exam-scope)
            [[ $# -ge 2 && $2 =~ ^(written|computer)-(9|11|both)$ ]] || exit 64
            EXAM_SCOPE=$2
            shift ;;
        --option)
            [[ $# -ge 2 && $2 =~ ^(EXECUTE_REFIND|CLEAR_DESKTOP|CREATE_SHORTCUTS|ENABLE_AUTOMOUNT|BACKUP_GIA_CONFIGS|RUN_SETUP_GIA_9|DISABLE_BATTERY_PM|RANDOMIZE_HOSTNAME)=(true|false)$ ]] || exit 64
            printf -v "${BASH_REMATCH[1]}" '%s' "${BASH_REMATCH[2]}"
            shift ;;
        --help)
            echo 'Использование: sudo bash DNO_Prepare_GIA_2026_9.sh [--step ДЕЙСТВИЕ | --reboot] [--option ИМЯ=true|false] [--user ИМЯ]'
            exit 0 ;;
        *) echo "Неизвестный аргумент: $1" >&2; exit 64 ;;
    esac
    shift
done

if [[ -n $STEP && $REBOOT_AFTER == true ]]; then
    echo 'Для отдельного действия перезагрузку запустите отдельно.' >&2
    exit 64
fi

set -e
if (( EUID != 0 )); then
    echo 'Для подготовки системы нужны права root (sudo).' >&2
    exit 1
fi
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
SCRIPT_PATH=$(readlink -f -- "$0")
exec 9>/run/dno-prepare-gia.lock
flock -n 9 || { echo 'Подготовка или настройка принтера уже выполняется.'; exit 1; }
# Родитель удерживает блокировку, а дочерние процессы подготовки не наследуют её.
(
if [[ -n $TARGET_USER ]]; then
    uid=$(id -u -- "$TARGET_USER")
    if [[ $uid == 0 ]]; then
        echo 'Выберите обычного пользователя для настройки рабочего стола.' >&2
        exit 1
    fi
fi
LOG_FILE=$(mktemp /var/log/DNO_Prepare_GIA.XXXXXXXX.log)
exec > >(tee -a "$LOG_FILE" 9>&-) 2>&1
echo "🚀 $(hostname) | $(date +'%d.%m.%Y %H:%M:%S')"
echo "Журнал: $LOG_FILE"
TEMP_DIR=$(mktemp -d)
COMPLETED_WITH_WARNINGS=false
cleanup() {
    local status=$?
    rm -rf -- "$TEMP_DIR"
    if (( status != 0 )) && [[ $COMPLETED_WITH_WARNINGS == false ]]; then
        echo "Подготовка прервана (код $status). Проверьте журнал: $LOG_FILE"
        if (( status == 2 )); then
            exit 1
        fi
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
WARNINGS=0
warn() { echo "⚠️ $*"; WARNINGS=$((WARNINGS + 1)); }

run_user_config() {
    if [[ -z $TARGET_USER ]]; then
        warn 'Выберите обычного пользователя через sudo или параметр --user.'
        return
    fi
    sudo -H -u "$TARGET_USER" -- /bin/bash -- "$SCRIPT_PATH" --user-config "$@" 9>&- || \
        warn "Пользовательское действие $1 завершилось с ошибкой."
}

backup_desktop()     { run_user_config desktop false true  false false; }
create_shortcuts()   { run_user_config desktop true  false false false; }
create_station_shortcuts() { run_user_config stations true false false false "$EXAM_SCOPE"; }
create_ide_shortcuts()     { run_user_config ides     true false false false "$EXAM_SCOPE"; }
create_extra_shortcuts()   { run_user_config extra    true false false false; }
enable_automount()   { run_user_config desktop false false true  false; }
backup_gia_configs() { run_user_config desktop false false false true "$EXAM_SCOPE"; }
configure_battery()  { configure_power_saving battery; }

configure_power_saving() {
    local config_dir=/etc/systemd/sleep.conf.d staged
    install -d -m 755 -- "$config_dir"
    staged=$(mktemp "$config_dir/.dno-gia.XXXXXXXX")
    cat > "$staged" <<'EOF'
[Sleep]
AllowSuspend=yes
AllowHibernation=no
AllowHybridSleep=no
AllowSuspendThenHibernate=no
EOF
    if ! chmod 644 -- "$staged" || ! mv -fT -- "$staged" "$config_dir/99-dno-gia.conf"; then
        rm -f -- "$staged"
        return 1
    fi
    echo 'Обычный сон разрешён в systemd. Гибернация и смешанные режимы отключены.'
    run_user_config "${1:-power-saving}" false false false false
}

ensure_wget() {
    if ! command -v wget >/dev/null 2>&1; then
        dnf -y install wget
    fi
}

download_with_fallback() {
    local primary_url="$1"
    local mirror_url="$2"
    local output_file="$3"
    local desc="$4"

    echo "   🌐 Пробуем основной сервер..."
    if wget -q --timeout=10 --tries=3 -O "$output_file" "$primary_url" && [[ -s $output_file ]]; then
        echo "   ✅ Успешно (основной сервер)."
        return 0
    fi

    echo "   ⚠️ Основной сервер недоступен. Пробуем зеркало..."
    if [ -n "$mirror_url" ]; then
        if wget -q --timeout=10 --tries=3 -O "$output_file" "$mirror_url" && [[ -s $output_file ]]; then
            echo "   ✅ Успешно (зеркало)."
            return 0
        else
            echo "   ❌ Ошибка: зеркало также недоступно."
        fi
    else
        echo "   ℹ️ Зеркало не задано."
    fi

    echo "❌ КРИТИЧЕСКАЯ ОШИБКА: Не удалось скачать файл $desc!"
    exit 1
}

FILE_REFIND="$TEMP_DIR/change_refind.sh"
FILE_UPD="/root/upd.sh"
FILE_NTP_SYNC="$TEMP_DIR/sync_time.py"

sync_time() {
    echo "⏱️ Синхронизация даты и времени..."

    cat << 'EOF' > "$FILE_NTP_SYNC"
import socket, struct, subprocess, sys, time
from datetime import datetime

NTP_SERVERS = [
    "0.ru.pool.ntp.org",
    "1.ru.pool.ntp.org",
    "ntp0.NL.net",
    "ntp2.vniiftri.ru",
    "ntp.ix.ru",
    "ntps1-1.cs.tu-berlin.de"
]

def get_ntp_time():
    epoch_offset = 2208988800
    for server in NTP_SERVERS:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
                client.settimeout(2.0)
                client.connect((server, 123))
                now = time.time() + epoch_offset
                sent = struct.pack('!II', int(now) % 2**32, int(now % 1 * 2**32))
                client.send(b'\x23' + 39 * b'\0' + sent)
                data = client.recv(1024)
            if len(data) < 48 or data[24:32] != sent or data[0] & 7 != 4:
                continue
            if data[0] >> 6 == 3 or not 1 <= data[1] <= 15:
                continue
            seconds, fraction = struct.unpack_from('!II', data, 40)
            if seconds:
                era = round((now - seconds) / 2**32)
                return datetime.fromtimestamp(seconds + era * 2**32 - epoch_offset + fraction / 2**32), server
        except (OSError, ValueError, OverflowError):
            continue
    return None, None

def apply_system_time(dt, server_name):
    new_dt_str = dt.strftime('%Y-%m-%d %H:%M:%S')
    state = subprocess.check_output(['timedatectl', 'show', '-p', 'NTP', '--value'], text=True).strip()
    if state == 'yes':
        subprocess.run(['timedatectl', 'set-ntp', 'false'], check=True)
    try:
        subprocess.run(['timedatectl', 'set-time', new_dt_str], check=True)
        print(f"   ✅ Время успешно синхронизировано с {server_name} ({new_dt_str})")
    except subprocess.CalledProcessError:
        sys.exit("   ⚠️ Не удалось применить время через timedatectl.")
    finally:
        if state == 'yes':
            subprocess.run(['timedatectl', 'set-ntp', 'true'], check=True)

dt, server_name = get_ntp_time()
if dt:
    apply_system_time(dt, server_name)
else:
    sys.exit("   ⚠️ Не удалось получить время ни с одного NTP-сервера.")
EOF

    if command -v python3 &> /dev/null; then
        python3 "$FILE_NTP_SYNC" || warn "Синхронизация времени не завершена."
    else
        warn "Python 3 не найден. Синхронизация времени пропущена."
    fi
}

configure_refind() {
    ensure_wget
    echo "⬇️ Скачивание change_refind.sh..."
    download_with_fallback "$URL_REFIND" "$URL_REFIND_MIRROR" "$FILE_REFIND" "change_refind.sh"
    chmod +x "$FILE_REFIND"
    echo "⚙️ Запуск change_refind..."
    sh "$FILE_REFIND" 9>&- || warn "change_refind завершился с ошибкой."
}

refresh_google_key() {
    echo "🔑 Проверка и обновление GPG ключей Google..."
    if rpm -q google-chrome-stable >/dev/null 2>&1 || rpm -q google-chrome-beta >/dev/null 2>&1 || rpm -q google-chrome-unstable >/dev/null 2>&1; then
        echo "   🌐 Google Chrome найден. Приступаем к обновлению ключей..."
        ensure_wget
        KEY_URL="https://dl.google.com/linux/linux_signing_key.pub"
        TMP_KEY_FILE="$TEMP_DIR/linux_signing_key.pub"

        echo "   ⬇️ Скачивание нового ключа Google..."
        if wget -q --timeout=10 --tries=3 "$KEY_URL" -O "$TMP_KEY_FILE"; then

            echo "   📥 Импорт нового ключа в систему..."
            rpm --import "$TMP_KEY_FILE"
            echo "   ✅ Ключи Google успешно обновлены."
        else
            warn "Не удалось скачать ключ Google."
        fi
    else
        echo "   ℹ️ Google Chrome не установлен. Обновление ключей не требуется. Пропускаем."
    fi
}

run_system_update() {
    echo "🔄 Проверка системного обновления..."
    if [ -f "$FILE_UPD" ]; then
        bash "$FILE_UPD" 9>&- || warn "Сценарий обновления $FILE_UPD завершился с ошибкой."
    elif [[ $STEP == system-update ]]; then
        dnf --refresh -y upgrade
    else
        echo "⚠️ Файл $FILE_UPD не найден, пропускаем."
    fi
}

install_usb_repair() {
    dnf -y install mos-usb-repair
}

install_webcam_recorder() {
    dnf -y install kamoso
}

cryptopro_installed() {
    [[ -x /opt/cprocsp/bin/amd64/csptest ]] &&
        { rpm -q --quiet lsb-cprocsp-base || rpm -q --quiet cprocsp-base; } >/dev/null 2>&1
}

install_cryptopro() {
    if cryptopro_installed; then
        echo 'КриптоПРО CSP уже установлен.'
        apply_cryptopro_license
        return $?
    fi
    local package
    local -a vendor_rpms=(/root/dno-gia-cryptopro/*.rpm)
    if [[ -f ${vendor_rpms[0]:-} ]]; then
        dnf -y install "${vendor_rpms[@]}" || return 1
    else
        for package in lsb-cprocsp-base cprocsp-base; do
            if dnf -q list --available "$package" >/dev/null 2>&1; then
                dnf -y install "$package" || return 1
                break
            fi
        done
    fi
    if ! cryptopro_installed; then
        echo 'КриптоПРО CSP недоступен в подключённых репозиториях или установлен не полностью. Установите официальный RPM-комплект КриптоПРО CSP для МОС.' >&2
        return 1
    fi
    echo 'КриптоПРО CSP установлен, пакет и утилиты проверены.'
    apply_cryptopro_license
}

apply_cryptopro_license() {
    local helper
    helper="$(dirname -- "${BASH_SOURCE[0]}")/cryptopro_license.py"
    if [[ -f $helper ]]; then
        /usr/bin/python3 -Es "$helper" --apply-pending
    fi
}

install_gia_packages() {
    local package
    local -a packages=("$@")
    if (( $# == 0 )); then
        packages=("${GIA_APPS[@]}")
        dnf makecache || warn 'Не удалось обновить кэш основных репозиториев.'
    fi
    echo "📦 Установка пакетов ГИА…"
    for package in "${packages[@]}"; do
        if ! dnf -y --exclude=EGKR_MSK install "$package"; then
            echo "Повторная попытка через резервный репозиторий МОС: $package"
            dnf -y --exclude=EGKR_MSK --repofrompath=gia-mos-fallback,https://os.mos.ru/repo/mos2021.1/x86_64/non-free/release/ \
                --setopt=gia-mos-fallback.gpgcheck=1 install "$package"
        fi
    done
}

install_station_gia9()  { install_gia_packages GIA09_PPE_MSK koge; }
install_station_written_gia9() { install_gia_packages GIA09_PPE_MSK; }
install_station_koge() { install_gia_packages koge; }
install_station_gia11() { install_gia_packages GIA11_PPE; }

configure_gia() {
    echo "⚙️ Настройка системы через утилиту setup-gia-9..."
    if command -v setup-gia-9 &> /dev/null; then
        echo "   ✅ Утилита найдена. Запуск команд..."

        install_gia_packages GIA09_PPE_MSK koge GIA11_PPE || return
        create_station_shortcuts || return
        SETUP_CMDS=(
            "disable-updates"
            "restrict-network-change"
            "disable-wifi"
            "disable-sounds"
            "disable-mos-identify"
            "disable-mos-appstore"
            "disable-power-management"
        )

        for CMD in "${SETUP_CMDS[@]}"; do
            echo "   ▶️ Выполнение: setup-gia-9 $CMD -y"
            setup-gia-9 "$CMD" -y 9>&- || warn "Ошибка при выполнении setup-gia-9 $CMD."
        done
        echo "   ✅ Настройка через setup-gia-9 завершена."
    else
        warn "Утилита setup-gia-9 не найдена."
    fi
}

reset_machine_identity() {
    echo "🔄 Изменение имени ПК и сброс Machine ID..."
    local RANDOM_SUFFIX NEW_HOSTNAME MACHINE_ID
    RANDOM_SUFFIX=$(od -An -N3 -tx1 /dev/urandom | tr -d '[:space:]')
    [[ $RANDOM_SUFFIX =~ ^[0-9a-f]{6}$ ]] || return 1
    NEW_HOSTNAME="mos-$RANDOM_SUFFIX"
    MACHINE_ID=$(dbus-uuidgen)
    [[ $MACHINE_ID =~ ^[0-9a-f]{32}$ && $MACHINE_ID != 00000000000000000000000000000000 ]] || return 1
    printf '%s\n' "$MACHINE_ID" > "$TEMP_DIR/machine-id"

    write_machine_id() {
        local destination=$1 staged
        staged=$(mktemp "$(dirname -- "$destination")/.dno-machine-id.XXXXXXXX") || return
        if ! install -m 0444 -- "$TEMP_DIR/machine-id" "$staged" || ! mv -T -- "$staged" "$destination"; then
            rm -f -- "$staged"
            return 1
        fi
        if command -v restorecon >/dev/null 2>&1; then
            restorecon "$destination" || warn "Не удалось восстановить контекст $destination."
        fi
    }

    write_machine_id /etc/machine-id || return
    if [[ -d /var/lib/dbus && $(readlink -f -- /var/lib/dbus/machine-id) != /etc/machine-id ]]; then
        write_machine_id /var/lib/dbus/machine-id || return
    fi
    hostnamectl set-hostname "$NEW_HOSTNAME" || return
    echo "   ✅ Новое имя ПК: $NEW_HOSTNAME. Для применения machine-id нужна перезагрузка."
}

report_packages() {
    echo "📋 Проверка установленных версий пакетов..."
    CHECK_PACKAGES=("${GIA_APPS[@]}")

    echo "--------------------------------------------------"
    for PKG in "${CHECK_PACKAGES[@]}"; do
        if rpm -q "$PKG" &> /dev/null; then
            echo " ✔️  $(rpm -q "$PKG")"
        else
            warn "$PKG не установлен."
        fi
    done

    if rpm -qa | grep -q "cprocsp"; then
        echo " ✔️  КриптоПРО (УСТАНОВЛЕН)"
    else
        warn "КриптоПРО не найден в списке пакетов RPM."
    fi
    echo "--------------------------------------------------"
}

if [[ -n $STEP ]]; then
    "${STEP_FUNCTIONS[$STEP]}"
else
    sync_time
    if [[ $EXECUTE_REFIND == true ]]; then configure_refind; fi
    refresh_google_key
    run_system_update
    install_cryptopro
    install_gia_packages
    if [[ $CREATE_SHORTCUTS == true ]]; then
        run_user_config desktop true "$CLEAR_DESKTOP" false false
    fi
    if [[ $ENABLE_AUTOMOUNT == true ]]; then enable_automount; fi
    if [[ $BACKUP_GIA_CONFIGS == true ]]; then backup_gia_configs; fi
    if [[ $RUN_SETUP_GIA_9 == true ]]; then configure_gia; fi
    if [[ $DISABLE_BATTERY_PM == true ]]; then configure_battery; fi
    if [[ $RANDOMIZE_HOSTNAME == true ]]; then reset_machine_identity; fi
    report_packages
fi

if (( WARNINGS > 0 )); then
    COMPLETED_WITH_WARNINGS=true
    echo "Выполнение завершено с предупреждениями: $WARNINGS. Журнал: $LOG_FILE"
    exit 2
fi
echo '✅ Выполнение завершено.'
if [[ $REBOOT_AFTER == true ]]; then
    systemctl reboot
fi
) 9>&-
