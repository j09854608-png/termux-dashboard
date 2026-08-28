#!/data/data/com.termux/files/usr/bin/bash
# Установщик Termux Dashboard — один раз запустить, дальше просто "python dashboard.py"

set -e

echo "⚡ Установка Termux Dashboard..."

# Python, если ещё не стоит
if ! command -v python &> /dev/null; then
    echo "-> Ставлю Python..."
    pkg install python -y
fi

# Зависимости
echo "-> Ставлю зависимости (rich, psutil, requests)..."
pip install -r requirements.txt --break-system-packages

# Termux:API — опционально, для более точной инфы о батарее.
# Скрипт работает и без него (просто покажет "недоступно" в батарее).
echo ""
echo "ℹ️  Совет: установи приложение Termux:API из F-Droid/Play Store"
echo "   и выполни 'pkg install termux-api' для точных данных о батарее."
echo ""

chmod +x dashboard.py

echo "✅ Готово! Запуск: python dashboard.py"
echo "   Настройки — в файле config.json"
echo "   Выход из дашборда — Ctrl+C"
