# Тестовые программы для проверки сред

Программа генерирует эти исходники в отдельном временном каталоге. В примерах `/tmp/gia-check/result.txt` обозначает путь, который приложение подставляет при запуске. Консольные тесты проверяют маркер `GIA_OK` в выводе. Графические тесты, которые запускают программу через IDE, ждут тот же маркер в контрольном файле. [Реализация проверок](../src/ide_checks.py)

## GNU C и C++

Один исходник записывается как `check.c` и `check.cpp`. `gcc` и `g++` собирают свои версии, затем приложение запускает обе.

```c
#include <stdio.h>
int main(void) { puts("GIA_OK"); return 0; }
```

## Code::Blocks и VS Code, C и C++

Code::Blocks открывает проект с этим исходником на C и запускает сборку и выполнение по F9. VS Code выполняет две задачи для этого же исходника в режиме C++. Ожидается, что программа создаст файл с текстом `GIA_OK`.

```cpp
#include <stdio.h>
int main(void) {
  FILE *result = fopen("/tmp/gia-check/result.txt", "w");
  if (!result) return 1;
  fputs("GIA_OK", result);
  return fclose(result);
}
```

## Python 3.11

Консольный тест проверяет, что интерпретатор может импортировать модуль IDLE и выполнить код.

```python
from idlelib import pyshell
print("GIA_OK")
```

## Python IDLE, PyCharm и Wing IDE

Во всех трёх средах исполняется один и тот же Python-сценарий. Успех подтверждает содержимое созданного файла.

```python
from pathlib import Path
Path('/tmp/gia-check/result.txt').write_text("GIA_OK", encoding="utf-8")
```

## КуМир

`kumir2-bc` компилирует исходник, `kumir2-run --pipe` запускает его. Для КуМир IDE приложение также открывает исходник в редакторе.

```text
алг
нач
вывод "GIA_OK", нс
кон
```

## PascalABC.NET

`pabcnetc` компилирует программу, `mono` запускает результат. Для графической среды отдельно проверяется открытие этого исходника.

```pascal
begin
  writeln('GIA_OK');
end.
```

## BASIC-256

Файл `gia_check.kbs` открывается на выполнение в BASIC-256 и записывает контрольную строку.

```basic
open 0, "/tmp/gia-check/result.txt"
writeline 0, "GIA_OK"
close 0
```

## OpenJDK 11 и Eclipse

Один файл `GiaCheck.java` используется для двух тестов. Первый собирает его через `javac`, второй через компилятор Eclipse JDT. В обоих случаях класс запускает `java`.

```java
class GiaCheck { public static void main(String[] args) { System.out.println("GIA_OK"); } }
```

## .NET 10

Консольный тест создаёт проект `net10.0` и заменяет в нём `Program.cs`.

```csharp
System.Console.WriteLine("GIA_OK");
```

## VS Code, C#

Для C# генерируется отдельный проект `net10.0`. Задача VS Code запускает `dotnet restore` с локальным пустым источником, затем `dotnet run --no-restore`. Код записывает результат в отдельный от теста C++ файл.

```csharp
System.IO.File.WriteAllText("/tmp/gia-check/C#.txt", "GIA_OK");
```

Проверка пакета `vscode-exam-extensions` сверяет манифесты расширений C# и C/C++. Она не запускает отдельный исходник.
