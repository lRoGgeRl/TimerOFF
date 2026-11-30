**English** | [Русский](README.ru.md)

# TimerOFF

A shutdown, sleep, and restart timer for Windows 11. It lives in the system tray and opens with the global Alt+S hotkey. The window has a big HH:MM field, and you drive everything from the keyboard, no mouse needed.

The ready-to-run `TimerOFF.exe` is in [Releases](../../releases).

On first launch, Windows SmartScreen may show an "Unknown publisher" dialog (the app isn't signed with a paid certificate) — click "More info" → "Run anyway".

## Screenshots

![Main window](docs/screenshots/main.png)
![Settings](docs/screenshots/settings.png)
![Phone remote](docs/screenshots/mobile.png)

## What it does

- Sets a timer for shutdown, sleep, or restart. Switch modes with the Off / Sleep / Reboot pill.
- Two ways to set the time: In (how long to wait) and At (a specific clock time). Toggle with the M key.
- The global Alt+S hotkey shows and hides the window, and you can rebind it in settings.
- Russian and English interface with a switch in settings that applies on the fly, no restart needed.
- A warning toast pops up on top of other windows without stealing focus from the active program. The window and the toast appear on the monitor you are currently using.
- Fades the PC volume down over the last 15 seconds, then brings it back within 5 seconds on cancel, pause, or +15 minutes.
- Three synthesized tones plus support for your own `.wav` alarm. Sounds are generated on the fly, no third-party files needed.
- AFK mode: if there's no mouse or keyboard input for a set time, the chosen action fires. An audio detector built on COM Core Audio keeps the PC from shutting down while a movie or music is playing. The games guard (on by default) treats gamepad input or a fullscreen app in focus as activity, so gaming and fullscreen video don't trigger AFK.
- "Finish downloads and shut down": watches network traffic and disk activity and waits for quiet (threshold 0.05–50 MB/s, settling window 10/15/30 s, 5 minutes by default), then runs the usual warning and action. Download ↓ and Upload ↑ profiles, a wait limit (Off / 2 / 4 / 6 h), and speeds shown in both MB/s and Mbit/s. A dropped connection also counts as finished; diagnostics go to `%APPDATA%\TimerOFF\download.log`.
- A local Wi-Fi remote: the app spins up a tiny server and shows a QR code, your phone opens a page with big start, pause, and stop buttons plus a mode picker. Everything runs on your home network, no cloud.
- Single instance: launching it again doesn't spawn copies, it just shows the window that's already open.
- Settings: launch at startup, hide on focus loss, theme, warning threshold, colored icon while idle.

## What's new in v1.2.0

- Russian and English interface, switchable in settings on the fly with no restart.
- The window and the warning toast open on the monitor you are currently using.
- Games guard (on by default): gamepad input or a fullscreen app in focus keeps AFK from sleeping the PC.

## Hotkeys

| Key | Action |
|-----|--------|
| Alt+S | Show or hide the window (global) |
| Left / Right | Switch between hours and minutes |
| Up / Down | +1 / -1, hold Shift to step minutes by 5 |
| 0-9 | Type digits straight into the active field |
| M | Toggle In / At |
| Enter | Start the timer |
| Space | Pause or resume |
| Delete / Backspace | Cancel the timer |
| Escape | Hide the window, the timer keeps running |

## Building

You need Python 3.13 on Windows.

```
pip install -r requirements.txt -r requirements-dev.txt
python build.py
```

The finished file lands in `dist/TimerOFF.exe`. The script draws the icon, sets the right PyInstaller flags, and prints the path to the result.

## License

MIT, see [LICENSE](LICENSE).