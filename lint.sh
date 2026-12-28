#!/bin/bash
# Проверки без запуска программы: Python, оболочка, GitHub Actions. Версии закреплены, обновлять — осознанно.
set -euo pipefail
cd "$(dirname "$0")"
uvx ruff@0.17.8 check .
# SC2329: функции зовёт trap
uvx --from shellcheck-py==0.11.0.1 shellcheck --exclude=SC2329 lint.sh install/*.sh app/mac/scripts/*.sh
uvx zizmor@1.33.1 --offline --quiet .github
