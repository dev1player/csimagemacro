import sys
import os
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon
from image_macro.ui import MainWindow

def main():
    app = QApplication(sys.argv)
    
    # 윈도우 작업 표시줄 아이콘 설정
    icon_path = os.path.join(os.path.dirname(__file__), "assets", "cs_image_macro.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    window = MainWindow()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
