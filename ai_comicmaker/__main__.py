import os
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .settings import Settings


def main():
    if getattr(sys, "frozen", False) and "LD_LIBRARY_PATH" in os.environ:
        # packaged app (PyInstaller): the engines we launch must use the system libraries, not the bundled ones.
        # Only children see this: the running process has read its library path already.
        orig = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH")
        if orig is not None:
            os.environ["LD_LIBRARY_PATH"] = orig
    settings = Settings.load()
    from .ui import MainWindow, apply_language
    app = QApplication(sys.argv)
    apply_language(settings.language)  # before any widget is built
    app.setApplicationName("AI Comic Maker")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("logo.svg"))))
    win = MainWindow(settings)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
