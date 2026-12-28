"""Пересчитывает install/SHA256SUMS — список sha256 файлов коммита, которые использует root-установщик (install.py:
PYTHON_MODULE_FILES). Запускает разработчик перед коммитом, который пойдёт в выпуск; sha256 самого SHA256SUMS называет ревьюер
пользователю отдельным каналом. Файл заканчивается ровно одним переводом строки (на этом держится проверка в команде установки).

    python3 install/make_sums.py            # пересчитать SHA256SUMS
    python3 install/make_sums.py --command  # напечатать готовую команду установки для текущего HEAD (после коммита!)
    python3 install/make_sums.py --command --update  # то же для обновления уже установленного (tg-readd-update)

Команду даёт пользователю ревьюер (человек или отдельный агент, проверивший коммит) или он сам печатает её на проверенном коммите;
из README команду копировать нельзя. Строки с «#» печатаются в stderr — это пояснения, их не вставлять.
"""
import hashlib
import importlib.util
import os
import sys

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
installed_py = os.environ.get("TG_READ_INSTALLED_PY", "/usr/local/opt/tg-readd/lib/install.py")   # переменная — только для тестов
spec = importlib.util.spec_from_file_location("tg_install", os.path.join(root, "install", "install.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
lines = []
for rel in sorted(mod.PYTHON_MODULE_FILES):
    with open(os.path.join(root, rel), "rb") as f:
        lines.append(f"{hashlib.sha256(f.read()).hexdigest()}  {rel}\n")
if "--command" in sys.argv:
    import re
    import subprocess

    def git(*a):
        return subprocess.run(["/usr/bin/git", "-C", root, *a], capture_output=True, text=True, check=True).stdout

    if git("status", "--porcelain", "--untracked-files=no").strip():
        sys.exit("есть незакоммиченные правки: команда печатается только для чистого коммита")
    sha = git("rev-parse", "HEAD").strip()
    committed = git("show", f"{sha}:{mod.MANIFEST}")
    if committed != "".join(lines):
        sys.exit("install/SHA256SUMS в коммите не соответствует файлам: python3 install/make_sums.py, закоммитьте и повторите")
    sums = hashlib.sha256(committed.encode()).hexdigest()
    if "--update" in sys.argv:
        # тоже в чистом окружении и с /usr/bin/sudo по абсолютному пути: алиас или функция sudo из dotfiles не увидят пароль
        print(f"# SHA {sha}\n# SUMS {sums}\n# Выполнять в Терминале: Оболочка → Новая команда… → /bin/zsh -f", file=sys.stderr)
        # установленный install.py (корневая копия) ставит новую версию себя, а обёртку tg-readd-update и проверки пишет старым кодом:
        # если он отличается от коммита — нужен второй прогон той же команды
        try:
            with open(installed_py, "rb") as f:
                same = f.read() == git("show", f"{sha}:install/install.py").encode()
            if not same:
                print("# Установщик в этом коммите новее установленного: выполнить команду ДВАЖДЫ (второй прогон делает новый установщик)",
                      file=sys.stderr)
        except FileNotFoundError:
            print("# tg-read на этом Mac не установлен: нужна первая установка (make_sums.py --command без --update)", file=sys.stderr)
        # короткими строками с «\\»: длинную строку чат или терминал переносят при вставке, и SUMS уходил отдельной командой
        print(f'builtin exec /usr/bin/env -i HOME="$HOME" TERM="$TERM" PATH=/usr/bin:/bin \\\n'
              f'/usr/bin/sudo /usr/local/opt/tg-readd/bin/tg-readd-update \\\n{sha} \\\n{sums}')
        sys.exit(0)
    with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
        block = re.search(r"<!-- bootstrap:begin -->\s*```bash\n(.*?)```", f.read(), re.S).group(1)
    block = "\n".join(ln[3:] if ln.startswith("   ") else ln for ln in block.splitlines())
    print(f"# SHA {sha}\n# SUMS {sums}\n# Выполнять в Терминале: Оболочка → Новая команда… → /bin/zsh -f; "
          "в конце блока — tg-readd setup (привязка записи или вход)", file=sys.stderr)
    print(block.replace("<SHA>", sha).replace("<SUMS>", sums))
    sys.exit(0)
out = os.path.join(root, mod.MANIFEST)
with open(out, "w", encoding="utf-8") as f:
    f.write("".join(lines))
print(out, hashlib.sha256("".join(lines).encode()).hexdigest(), file=sys.stderr)
