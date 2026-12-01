Vex plugins
===========

Drop a Python file into this folder. Vex loads each *.py (except names
starting with _) at start. A crashing plugin is disabled; Vex keeps running.

Your file must define:

    def register(api):
        ...

The api has four methods:

    api.add_command("my command", handler, help="one line")
        handler(arg: str) -> str
        Said as: Vex, my command
        The returned string is shown as Vex's reply.

    api.add_tick(handler, interval_s=60)
        handler() is called on the desktop tick about every interval_s
        seconds (minimum 5). If it raises, the plugin is disabled.

    api.add_menu_item("LABEL", handler)
        Adds a small CRT-menu button. handler() may return a string to
        show as a bubble.

    api.log("message")
        Keeps a short in-memory note. Do not log secrets.

Do not read keystroke data, credentials, or other apps' private files.
Plugins run in Vex's process with the same rights as Vex, so keep them
small and local.

See example_hello.py for a working starter. Say "Vex, plugins" to list
what is loaded.
