#!/bin/bash
# Проверки приложения: формат, сборка без предупреждений, тесты.
set -euo pipefail
cd "$(dirname "$0")/.."
swift format lint --strict --recursive Package.swift Sources Tests scripts
bash -n scripts/build-app.sh
swift build -Xswiftc -warnings-as-errors
swift test -Xswiftc -warnings-as-errors
