Vex — a fresh desktop pet you can make your own
================================================

Vex is a small, always-on-top desktop pet for Windows. He lives just above
the taskbar, can be dragged, fed, talked to, and (if you want) spoken to
offline. This zip is a clean starter: no one else's memories, keys, phone
link, or settings are included. Data he creates will live under your own
Windows profile.

This build is the Batch 37 feature set.


1. Install Python 3.11
----------------------
Download Python 3.11 from https://www.python.org/downloads/

During setup, tick:
  - "Add python.exe to PATH"
  - "Install for all users" is not required; a per-user install is fine

The usual per-user location is:
  %LOCALAPPDATA%\Programs\Python\Python311\python.exe


2. Unzip and run setup.bat
--------------------------
Unzip this folder into your user profile, for example:

  %USERPROFILE%\Vex

Do not put it in a temporary Downloads folder you might delete later.
Then double-click setup.bat (or right-click it and "Run"). Setup will:

  - install the Python packages in requirements.txt (vosk and sounddevice)
  - optionally download the small offline voice model (about 40 MB) into
    %LOCALAPPDATA%\Vex\models\
  - create a Startup shortcut so Vex can come back after you sign in
  - start the watchdog, which launches Vex

You can also start him later with launch.bat or VexLaunch.vbs in this folder.

The watchdog watches for an unexpected exit and relaunches Vex. A normal
Quit from his menu does not auto-restart him.


3. First run
------------
Vex appears as a borderless sprite on the desktop, just above the taskbar.
Click him for the care menu (Feed, Play, Pet, Sleep, Say, Phone, and more).
Right-click also opens the menu, including Rename, Startup, Folder, and Quit.

His save files and encrypted memory go here, not in the unzip folder:

  %LOCALAPPDATA%\Vex\

The cloud brain, money pulse, and sales desk stay off until you add your
own keys (see section 7). He still talks with a local offline voice.

PC control (opening apps, sites, folders, volume, and power actions) is
off until you turn it on in the PC ROUTINES window or by saying
“Vex, pc control on”. Sleep, restart and shut down always ask for YES,
then a 10-second cancel countdown. Chat cannot run arbitrary commands.


4. Rename the pet
-----------------
Open the care menu and click RENAME, then type a new name.
Default name: Vex.


5. Pair a phone
---------------
The care menu has a Phone button. It shows a QR code and a local URL with a
one-time pairing token (stored only on this PC).

On your phone, stay on the same Wi-Fi as the laptop, open that URL in
Chrome, then Chrome menu > Add to Home screen. Every request needs the
token. Actions that change state also need a one-time nonce.

If the phone cannot reach the laptop on the LAN, Vex can open a temporary
Cloudflare tunnel (the https address changes each restart). If you use
Tailscale, Vex prefers a Tailscale link when it is online.

The first time, Windows may ask to allow TCP port 8787 on Private networks.
Public/domain profiles are not opened.


6. Useful commands
------------------
Type these in the Say box, or say them if voice is on. You can prefix with
"Vex," or use the short form.

  Care and chat
    remember <fact>          forget last / forget <topic>
    what do you remember     what do you know about <topic>
    mood                     health
    remind me in 20 minutes to stretch
    dream now                show dreams

  Desk
    note: <text>             notes
    find note <text>         done note <n>
    resume                   where was I

  Movement and play
    mesh monkeys             calm core
    slower / faster          trail longer / trail shorter
    reset movement           laser

  Focus, clipboard, daily card
    focus guard on / off
    what did I copy about <text>
    clipboard off / on / clear
    daily card

  Voice (needs the optional Vosk model)
    voice on / off           voice
    wake phrase on / off     (or: hey vex on / off)
    Push-to-talk: hold Ctrl+Alt+V, or Ctrl+click-and-hold on Vex,
    or tap TALK on the menu.

  Watchman (quiet laptop alerts)
    watchman                 dismiss watchman
    approve close

  Digest and folders
    pin topic <topic>        unpin topic <topic>        topics
    refresh digest
    pin folder <path>        search folder <query>      unpin folder

  Keys and sales (only after you add your own keys)
    set stripe key
    set stripe sales key
    money pulse
    sales idea               draft post about <topic>
    sales                    approve sale <id> / deny sale <id>

  Memory and local tools (Batch 36)
    remember that <fact>     open memory     (or the MEMORY button)
    core                     (or the CORE button: real stats only)
    todo <text> / todos / done <text>
    Maths, unit conversions, timers and reminders run on this PC first.

  PC control (Batch 37) — off until you turn it on
    pc control on / off      (or the toggle in the PC ROUTINES window)
    open chrome / vs code    apps from the Start Menu (aliases welcome)
    open youtube             default browser; also search google for …
    open downloads           also documents, desktop, the Vex folder
    volume up / mute / set volume 30
    lock the pc              locks immediately
    sleep the pc / restart the pc / shut down the pc
                             asks YES, then a 10-second cancel countdown
    add pc routine work mode: open chrome, open vs code, set volume 30
    pc routines              (or the PC button)

  Other
    quiet hours              thresholds
    proposals                diagnostics
    export json / csv / archive


7. Add keys (optional)
----------------------
None of these are required to run Vex as a local pet.

  Cloud brain (Groq)
    Vex only calls the cloud if a GROQ_API_KEY is set as a Windows *user*
    environment variable. Run set_groq_key.ps1 (right-click, Run with
    PowerShell), paste your own key (it is hidden), then Quit Vex and
    start him again. The key is not stored in this folder. Without a key,
    he stays offline.

  Money pulse (read-only Stripe)
    Disabled until you add your own restricted *read* key.
    Say:  Vex, set stripe key
    (or use the Money card on the phone page) and paste a restricted key
    that can only read charges and checkout sessions. He encrypts it on
    this PC with Windows DPAPI and never prints it. This kit ships two
    example products (Starter A$19 and Pack A$29) in vex_money.py — change
    those names and prices to your own before you rely on the totals.

  Sales desk (optional write key, separate from the read key)
    Disabled until you add a *second* restricted key, used only to list
    products/prices and create payment links after you approve each item.
    Suggested Dashboard permissions: Payment Links Write, Products Read,
    Prices Read, everything else None.
    Say:  Vex, set stripe sales key
    There is no Approve All. Approving a post only copies text — Vex never
    sends, posts, or emails. Approving a payment link POSTs only
    /v1/payment_links.

If you want Vex to keep your name out of sales drafts and forage queries,
edit %LOCALAPPDATA%\Vex\vex_config.json after the first run (or the defaults
in vex_config.py) and fill in owner.name / owner.aliases.


Uninstall
---------
Quit Vex from the menu, delete the Startup entry
  %APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\VexPet.bat
then delete this unzip folder and %LOCALAPPDATA%\Vex\ if you also want
his local memory gone.


Tests (optional)
----------------
From this folder, with Python 3.11:

  python test_core.py --fast
  python -m vex_selftest
