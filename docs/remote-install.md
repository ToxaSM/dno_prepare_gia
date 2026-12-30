# Удалённая установка на МОС12

Подключитесь к нужному ПК через SSH под учётной записью с доступом к `sudo`. Подставьте адрес и имя пользователя своего компьютера.

```bash
ssh -t admin@mos12-host
```

В открывшемся сеансе укажите версию релиза, скачайте пакет, проверьте его SHA‑256 из метаданных GitHub и установите через DNF.

```bash
(
  set -eu
  version=1.5.0
  repo=ToxaSM/dno_prepare_gia
  package="dno-gia-${version}-1.x86_64.rpm"
  tmp=$(mktemp -d)
  trap 'rm -f -- "$tmp/$package" "$tmp/release.json"; rmdir -- "$tmp"' EXIT
  wget --https-only -O "$tmp/$package" \
    "https://github.com/$repo/releases/download/v$version/$package"
  wget --https-only -O "$tmp/release.json" \
    "https://api.github.com/repos/$repo/releases/tags/v$version"
  cd "$tmp"
  expected=$(python3 -c '
import json, re, sys
with open("release.json", encoding="utf-8") as source:
    release = json.load(source)
asset = next((item for item in release["assets"] if item["name"] == sys.argv[1]), {})
digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
if not digest:
    sys.exit("Контрольная сумма RPM недоступна.")
print(digest[1])
' "$package")
  printf '%s  %s\n' "$expected" "$package" | sha256sum --check
  sudo dnf install "./$package"
)
```

После установки проверьте пакет через `rpm -q dno-gia`. Команда `dno-gia status` покажет состояние ПК. Для запуска подготовки с параметрами смотрите [руководство по консоли](console.md).

Проверить версию установленной программы можно также в окне **ⓘ**.

![Версия программы в окне «О программе»](screenshots/about.png)
