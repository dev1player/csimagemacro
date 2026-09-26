import sys
from pathlib import Path
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from image_macro.ui import MainWindow


def resource_path(*parts: str) -> Path:
    return Path(__file__).resolve().parent.joinpath(*parts)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("CS Image Macro")
    app.setApplicationDisplayName("CS Image Macro")
    icon_path = resource_path("assets", "cs_image_macro.png")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
    window = MainWindow()
    if icon_path.exists():
        window.setWindowIcon(QIcon(str(icon_path)))
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
