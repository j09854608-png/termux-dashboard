#!/usr/bin/env python3
"""
Termux TUI Dashboard v2
========================
Красивый терминальный дашборд: системный монитор + погода + новости,
всё в реальном времени, без подвисаний, с обработкой ошибок и логами.

Запуск:
    ./install.sh          (один раз)
    python dashboard.py

Аргументы командной строки (необязательно, переопределяют config.json):
    --city "Lviv"
    --interval 1
    --no-weather
    --no-news
    --config /path/to/config.json

Автор: ты :)
"""

import argparse
import json
import logging
import shutil
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import psutil
import requests
from rich.align import Align
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

# ---------------------------------------------------------------------------
# КОНФИГ И ЛОГИ
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "city": None,
    "update_interval": 1,
    "weather_refresh_seconds": 600,
    "news_refresh_seconds": 900,
    "news_count": 5,
    "news_source": "hackernews",
    "cpu_history_length": 40,
    "request_timeout": 6,
    "request_retries": 2,
    "show_weather": True,
    "show_news": True,
    "log_file": "dashboard.log",
}


def load_config(path: str) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    p = Path(path)
    if p.exists():
        try:
            with open(p, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            cfg.update(user_cfg)
        except Exception as e:
            print(f"[!] Не удалось прочитать {path}, использую значения по умолчанию: {e}")
    return cfg


def parse_args():
    parser = argparse.ArgumentParser(description="Termux TUI Dashboard")
    parser.add_argument("--city", type=str, default=None, help="Город (например 'Lviv'). По умолчанию — автоопределение по IP.")
    parser.add_argument("--interval", type=float, default=None, help="Интервал обновления экрана, сек.")
    parser.add_argument("--no-weather", action="store_true", help="Отключить панель погоды.")
    parser.add_argument("--no-news", action="store_true", help="Отключить панель новостей.")
    parser.add_argument("--config", type=str, default="config.json", help="Путь к файлу конфигурации.")
    return parser.parse_args()


def setup_logging(log_file: str) -> logging.Logger:
    logger = logging.getLogger("dashboard")
    logger.setLevel(logging.INFO)
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    return logger


# ---------------------------------------------------------------------------
# СЕТЕВЫЕ ЗАПРОСЫ С ПОВТОРАМИ
# ---------------------------------------------------------------------------

def safe_get_json(url: str, timeout: int, retries: int, logger: logging.Logger):
    """GET-запрос с повторными попытками. Возвращает (data, error_str)."""
    last_error = None
    for attempt in range(1, retries + 2):
        try:
            r = requests.get(url, timeout=timeout)
            r.raise_for_status()
            return r.json(), None
        except Exception as e:
            last_error = str(e)
            logger.warning(f"Попытка {attempt} не удалась для {url}: {e}")
            time.sleep(0.5)
    return None, last_error


# ---------------------------------------------------------------------------
# ФОНОВЫЙ СБОРЩИК ДАННЫХ (не блокирует основной рендер-цикл)
# ---------------------------------------------------------------------------

class DataStore:
    """Потокобезопасное хранилище данных, которые обновляются в фоне."""

    def __init__(self, cfg: dict, logger: logging.Logger):
        self.cfg = cfg
        self.logger = logger
        self.lock = threading.Lock()

        self.city = cfg["city"]
        self.city_resolved = False

        self.weather = {"ok": False, "error": "Загрузка...", "last_update": None}
        self.news = {"ok": False, "error": "Загрузка...", "items": [], "last_update": None}

        self.cpu_history = deque(maxlen=cfg["cpu_history_length"])

        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    # ---- Город ----
    def resolve_city(self):
        if self.city:
            self.city_resolved = True
            return
        data, err = safe_get_json(
            "https://ipapi.co/json/",
            self.cfg["request_timeout"],
            self.cfg["request_retries"],
            self.logger,
        )
        with self.lock:
            if data and data.get("city"):
                self.city = data["city"]
                self.logger.info(f"Город определён автоматически: {self.city}")
            else:
                self.city = "Kyiv"
                self.logger.warning(f"Не удалось определить город ({err}), использую Kyiv по умолчанию")
            self.city_resolved = True

    # ---- Погода ----
    def fetch_weather(self):
        if not self.city_resolved:
            return
        data, err = safe_get_json(
            f"https://wttr.in/{self.city}?format=j1",
            self.cfg["request_timeout"],
            self.cfg["request_retries"],
            self.logger,
        )
        with self.lock:
            if data:
                try:
                    current = data["current_condition"][0]
                    self.weather = {
                        "ok": True,
                        "temp": current["temp_C"],
                        "feels": current["FeelsLikeC"],
                        "desc": current["weatherDesc"][0]["value"],
                        "humidity": current["humidity"],
                        "wind": current["windspeedKmph"],
                        "last_update": datetime.now().strftime("%H:%M:%S"),
                    }
                except (KeyError, IndexError) as e:
                    self.logger.error(f"Неожиданный формат ответа погоды: {e}")
                    self.weather = {"ok": False, "error": "Странный ответ сервера погоды", "last_update": None}
            else:
                self.weather = {"ok": False, "error": f"Нет соединения ({err})", "last_update": self.weather.get("last_update")}

    # ---- Новости ----
    def fetch_news(self):
        try:
            ids_data, err = safe_get_json(
                "https://hacker-news.firebaseio.com/v0/topstories.json",
                self.cfg["request_timeout"],
                self.cfg["request_retries"],
                self.logger,
            )
            if not ids_data:
                with self.lock:
                    self.news = {"ok": False, "error": f"Нет соединения ({err})", "items": self.news.get("items", []), "last_update": self.news.get("last_update")}
                return

            titles = []
            for i in ids_data[: self.cfg["news_count"]]:
                item, item_err = safe_get_json(
                    f"https://hacker-news.firebaseio.com/v0/item/{i}.json",
                    self.cfg["request_timeout"],
                    1,
                    self.logger,
                )
                if item:
                    titles.append(item.get("title", "..."))

            with self.lock:
                if titles:
                    self.news = {"ok": True, "items": titles, "last_update": datetime.now().strftime("%H:%M:%S")}
                else:
                    self.news = {"ok": False, "error": "Не удалось загрузить заголовки", "items": [], "last_update": None}
        except Exception as e:
            self.logger.error(f"Ошибка загрузки новостей: {e}")
            with self.lock:
                self.news = {"ok": False, "error": str(e), "items": self.news.get("items", []), "last_update": self.news.get("last_update")}

    # ---- Системные метрики (лёгкие, можно каждый тик) ----
    def sample_cpu(self):
        cpu = psutil.cpu_percent(interval=None)
        with self.lock:
            self.cpu_history.append(cpu)
        return cpu

    # ---- Фоновые циклы ----
    def weather_loop(self):
        self.resolve_city()
        while not self._stop.is_set():
            self.fetch_weather()
            self._stop.wait(self.cfg["weather_refresh_seconds"])

    def news_loop(self):
        while not self._stop.is_set():
            self.fetch_news()
            self._stop.wait(self.cfg["news_refresh_seconds"])


# ---------------------------------------------------------------------------
# ОТРИСОВКА ПАНЕЛЕЙ
# ---------------------------------------------------------------------------

console = Console()


def bar_color(percent: float) -> str:
    if percent < 50:
        return "green"
    elif percent < 80:
        return "yellow"
    return "red"


def sparkline(values, width=None):
    """Простой спарклайн из блоков Unicode по списку значений 0-100."""
    blocks = " ▁▂▃▄▅▆▇█"
    if not values:
        return ""
    data = list(values)
    if width:
        data = data[-width:]
    out = ""
    for v in data:
        idx = min(int(v / 100 * (len(blocks) - 1)), len(blocks) - 1)
        out += blocks[idx]
    return out


def make_system_panel(store: DataStore):
    cpu = store.sample_cpu()
    mem = psutil.virtual_memory()
    disk = shutil.disk_usage("/")

    table = Table.grid(padding=(0, 1))
    table.add_column(justify="left", width=10)
    table.add_column(justify="left")

    def row(label, percent, extra=""):
        bar = ProgressBar(total=100, completed=percent, width=22, style="grey30", complete_style=bar_color(percent))
        table.add_row(f"[bold]{label}[/]", bar)
        table.add_row("", f"[dim]{extra}[/]")

    row("CPU", cpu, f"{cpu:.1f}%")
    with store.lock:
        spark = sparkline(store.cpu_history)
    table.add_row("", f"[cyan]{spark}[/]")

    row("RAM", mem.percent, f"{mem.used // (1024**2)}MB / {mem.total // (1024**2)}MB")
    disk_percent = disk.used / disk.total * 100
    row("Disk", disk_percent, f"{disk.used // (1024**3)}GB / {disk.total // (1024**3)}GB")

    battery_line = None
    try:
        battery = psutil.sensors_battery()
        if battery:
            row("Battery", battery.percent, f"{battery.percent}% {'⚡ charging' if battery.power_plugged else ''}")
            battery_line = True
    except Exception:
        pass

    if not battery_line:
        table.add_row("[bold]Battery[/]", "[dim]недоступно (нет termux-api?)[/]")

    return Panel(table, title="[bold cyan]🖥  СИСТЕМА[/]", border_style="cyan")


def make_weather_panel(store: DataStore):
    with store.lock:
        w = dict(store.weather)
        city = store.city or "..."

    content = Text()
    if not store.city_resolved:
        content.append("Определяю город...", style="dim")
    elif w.get("ok"):
        content.append(f"{city}\n\n", style="bold white")
        content.append(f"{w['temp']}°C ", style="bold yellow")
        content.append(f"(ощущается как {w['feels']}°C)\n", style="dim")
        content.append(f"{w['desc']}\n\n", style="italic cyan")
        content.append(f"💧 Влажность: {w['humidity']}%\n", style="blue")
        content.append(f"💨 Ветер: {w['wind']} км/ч\n\n", style="grey70")
        content.append(f"обновлено {w['last_update']}", style="dim")
    else:
        content.append(f"{city}\n\n", style="bold white")
        content.append(f"⚠ {w.get('error', 'ошибка')}\n", style="red")
        if w.get("last_update"):
            content.append(f"последние данные: {w['last_update']}", style="dim")

    return Panel(Align.left(content), title="[bold yellow]☀️  ПОГОДА[/]", border_style="yellow")


def make_news_panel(store: DataStore):
    with store.lock:
        n = dict(store.news)

    content = Text()
    if n.get("ok") and n.get("items"):
        for i, title in enumerate(n["items"], 1):
            content.append(f"{i}. ", style="bold magenta")
            content.append(f"{title}\n\n", style="white")
        content.append(f"обновлено {n['last_update']}", style="dim")
    elif n.get("items"):
        # есть старые данные, но текущее обновление не удалось
        for i, title in enumerate(n["items"], 1):
            content.append(f"{i}. ", style="bold magenta")
            content.append(f"{title}\n\n", style="white")
        content.append(f"⚠ не удалось обновить: {n.get('error')}", style="red")
    else:
        content.append(f"⚠ {n.get('error', 'Загрузка...')}", style="red" if n.get("error") != "Загрузка..." else "dim")

    return Panel(content, title="[bold magenta]📰 НОВОСТИ[/]", border_style="magenta")


def make_header(city_resolved: bool):
    now = datetime.now().strftime("%H:%M:%S | %d.%m.%Y")
    status = "" if city_resolved else " (определяю город...)"
    text = Text(f"⚡ TERMUX DASHBOARD  •  {now}{status}", justify="center", style="bold white on grey15")
    return Panel(text, border_style="bright_blue")


# ---------------------------------------------------------------------------
# ЛЕЙАУТ
# ---------------------------------------------------------------------------

def build_layout(cfg: dict):
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
    )

    if cfg["show_weather"] and cfg["show_news"]:
        layout["body"].split_row(Layout(name="left"), Layout(name="right"))
        layout["left"].split_column(Layout(name="system"), Layout(name="weather"))
        layout["right"].update(Layout(name="news"))
    elif cfg["show_weather"]:
        layout["body"].split_column(Layout(name="system"), Layout(name="weather"))
    elif cfg["show_news"]:
        layout["body"].split_row(Layout(name="system"), Layout(name="news"))
    else:
        layout["body"].update(Layout(name="system"))

    return layout


def refresh(layout, store: DataStore, cfg: dict):
    layout["header"].update(make_header(store.city_resolved))
    layout["system"].update(make_system_panel(store))
    if cfg["show_weather"]:
        layout["weather"].update(make_weather_panel(store))
    if cfg["show_news"]:
        layout["right"].update(make_news_panel(store)) if cfg["show_weather"] else layout["news"].update(make_news_panel(store))


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    args = parse_args()
    cfg = load_config(args.config)

    if args.city:
        cfg["city"] = args.city
    if args.interval:
        cfg["update_interval"] = args.interval
    if args.no_weather:
        cfg["show_weather"] = False
    if args.no_news:
        cfg["show_news"] = False

    logger = setup_logging(cfg["log_file"])
    logger.info("=== Запуск дашборда ===")

    store = DataStore(cfg, logger)

    threads = []
    if cfg["show_weather"]:
        t = threading.Thread(target=store.weather_loop, daemon=True)
        t.start()
        threads.append(t)
    else:
        store.city_resolved = True  # чтобы шапка не висела в "определяю город"

    if cfg["show_news"]:
        t = threading.Thread(target=store.news_loop, daemon=True)
        t.start()
        threads.append(t)

    console.clear()
    layout = build_layout(cfg)
    refresh(layout, store, cfg)

    try:
        with Live(layout, refresh_per_second=max(1, int(1 / cfg["update_interval"])), screen=True):
            while True:
                time.sleep(cfg["update_interval"])
                refresh(layout, store, cfg)
    except KeyboardInterrupt:
        pass
    finally:
        store.stop()
        logger.info("=== Дашборд остановлен ===")
        console.print("\n[bold green]Дашборд остановлен. До встречи![/]")


if __name__ == "__main__":
    main()
