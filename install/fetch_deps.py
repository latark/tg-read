"""Ставит зависимости процесса tg-read из lock-файла: скачивает каждый файл по URL из lock, сверяет sha256 из lock и
только потом распаковывает. Без pip, без uv и без пользовательского кэша; запускается установкой от root внутри её папки.

    python3 -I fetch_deps.py tg_readd.py.lock SITE_PACKAGES

Берётся колесо py3-none-any, а если его нет — sdist (только каталог пакета из таблицы IMPORT_DIRS). Пакет, которого нет в
таблице, или файл с чужим хешем — ошибка: состав зависимостей меняется только вместе с ревизией этого файла.
"""
import hashlib
import io
import os
import sys
import tarfile
import tomllib
import urllib.request
import zipfile

IMPORT_DIRS = {"telethon": "telethon", "pyaes": "pyaes", "pyasn1": "pyasn1", "rsa": "rsa"}


def fetch(url, sha256):
    if not url.startswith("https://"):
        raise SystemExit(f"только https: {url}")
    with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 — схема проверена выше
        data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise SystemExit(f"хеш {url} не совпал: lock {sha256}, скачано {got}")
    return data


def safe_member(name):
    return not (name.startswith("/") or ".." in name.split("/"))


def main(lock_path, target):
    with open(lock_path, "rb") as f:
        packages = tomllib.load(f)["package"]
    os.makedirs(target, exist_ok=True)
    for pkg in packages:
        name = pkg["name"]
        if name not in IMPORT_DIRS:
            raise SystemExit(f"зависимость {name} не в таблице IMPORT_DIRS: проверьте и добавьте в ревизии")
        wheels = [w for w in pkg.get("wheels", []) if w["url"].endswith("-py3-none-any.whl")]
        if wheels:
            data = fetch(wheels[0]["url"], wheels[0]["hash"].removeprefix("sha256:"))
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for m in z.namelist():
                    if not safe_member(m):
                        raise SystemExit(f"опасное имя в колесе {name}: {m}")
                z.extractall(target)
            print(f"   {name} {pkg['version']}: колесо, хеш сошёлся")
        else:
            sd = pkg["sdist"]
            data = fetch(sd["url"], sd["hash"].removeprefix("sha256:"))
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
                want = IMPORT_DIRS[name] + "/"
                members = []
                for m in t.getmembers():
                    parts = m.name.split("/", 1)
                    if len(parts) == 2 and parts[1].startswith(want) and safe_member(m.name) and (m.isfile() or m.isdir()):
                        m.name = parts[1]
                        members.append(m)
                if not members:
                    raise SystemExit(f"в sdist {name} нет каталога {want}")
                t.extractall(target, members=members, filter="data")
            print(f"   {name} {pkg['version']}: sdist, хеш сошёлся")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
