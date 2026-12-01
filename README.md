# Vex for Windows

Vex is a small, always-on-top desktop pet for 64-bit Windows 10 or 11. He lives just above the taskbar. This is a clean Batch 37 starter from the VexPet brand: no one else's memories, keys, chat, or settings are included.

## Easy install

1. Download [Vex-Setup.exe](https://github.com/VexPet/vex-windows/releases/latest/download/Vex-Setup.exe) from the [latest release](https://github.com/VexPet/vex-windows/releases/latest).
2. Double-click it. If Windows says **Windows protected your PC**, click **More info**, then **Run anyway**. That warning is normal because this setup is not code-signed.
3. Click **Next**, then **Install**. You do not need an administrator password. Vex installs just for you, then starts, and adds Desktop and Start Menu shortcuts.

Python is included. Data he creates stays under `%LOCALAPPDATA%\Vex\`. Uninstall from Settings or the Start Menu; your memories are kept.

Cloud features stay off until you add your own keys. PC control (opening apps, sites, folders, volume, and power actions) stays off until you turn it on. Sleep, restart and shut down always ask for YES, then a 10-second cancel countdown. Chat cannot run arbitrary commands.

A picture guide is at [vexpet.github.io](https://vexpet.github.io).

## Zip (advanced)

If you prefer the zip, download `Vex-windows.zip` from the same release, install [Python 3.11](https://www.python.org/downloads/) (tick **Add python.exe to PATH**), unzip to a lasting folder, and run `setup.bat`. See `README.txt` in the zip for commands, phone pairing, keys, and uninstall.
