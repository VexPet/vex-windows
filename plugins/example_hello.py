"""Example Vex plugin: a hello command and a menu button.

Copy this file to start your own plugin. It is safe to leave in place.
"""


def register(api):
    def hello(arg=""):
        extra = (" " + arg.strip()) if arg else ""
        return "Hello from the example plugin" + extra + ". Copy plugins/example_hello.py to make your own."

    api.add_command("hello plugin", hello, help="A sample plugin command")
    api.add_menu_item("HELLO", hello)
