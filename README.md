# ⚡ Termux Dashboard

A live terminal dashboard for Termux — system monitor, weather, and news, all in one screen with colorful bars and real-time updates.



![screenshot](screenshot.png)



## ✨ Features

- **System monitor** — CPU (with a live sparkline graph), RAM, disk, and battery, all with color-coded bars (green → yellow → red)
- **Weather** — auto-detected by your location, no API key required
- **News** — top headlines from Hacker News, no API key required
- **Never freezes** — weather and news load in background threads, so the interface stays smooth even on a slow connection
- **Fails gracefully** — if a request fails or Android blocks a permission, the dashboard shows the last known data instead of crashing
- **Fully configurable** — through a simple `config.json` file or command-line flags

## 🚀 Installation

```bash
git clone https://github.com/your-username/termux-dashboard.git
cd termux-dashboard
chmod +x install.sh
./install.sh
