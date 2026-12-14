"""אלבום לכל ילד — תוכנה נפרדת לסידור תמונות לפי ילדים. משתמשת במנוע של זיהוי פנים (core/), בלי מצלמה ובלי ענן.

  sorter_main.py                     הפעלה רגילה
  sorter_main.py --source <תיקייה>   פותח עם תיקייה שכבר נבחרה (לבדיקות)
  sorter_main.py --dev               פורט ואסימון קבועים (8765 / dev) כדי לבדוק את הדף מדפדפן חיצוני; מדפיס את הכתובת
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
if sys.stderr is None:      # pythonw — אין קונסולה
    sys.stdout = sys.stderr = open(os.devnull, "w")

from PyQt6.QtCore import Qt, QUrl  # noqa: E402
from PyQt6.QtGui import QColor, QIcon  # noqa: E402
from PyQt6.QtWebEngineWidgets import QWebEngineView  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMainWindow  # noqa: E402

from sorter.backend import Sorter, start_server  # noqa: E402


class Window(QMainWindow):
    def __init__(self, app, url):
        super().__init__()
        self.app = app
        self.setWindowTitle("אלבום לכל ילד")
        icon = os.path.join(ROOT, "sorter", "icon.ico")
        if os.path.exists(icon):
            self.setWindowIcon(QIcon(icon))
        self.resize(1180, 820)
        self.view = QWebEngineView()
        self.view.page().setBackgroundColor(QColor("#F4ECDD"))
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.view.setAcceptDrops(False)          # גרירת תיקייה מגיעה לחלון עצמו (ולא לדף), כדי לקבל נתיב אמיתי
        self.setAcceptDrops(True)
        self.setCentralWidget(self.view)
        self.view.load(QUrl(url))

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p:
                self.app.set_source(p if os.path.isdir(p) else os.path.dirname(p))
                break

    def closeEvent(self, e):
        self.app.shutdown()
        e.accept()


def main():
    qt = QApplication(sys.argv)
    qt.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    app = Sorter()
    dev = "--dev" in sys.argv
    server, url = start_server(app, 8765 if dev else 0, "dev" if dev else None)
    if "--source" in sys.argv[:-1]:
        app.set_source(sys.argv[sys.argv.index("--source") + 1])
    if dev:
        print(url, flush=True)
    win = Window(app, url)
    app.window = win
    win.show()
    code = qt.exec()
    server.shutdown()
    sys.exit(code)


if __name__ == "__main__":
    main()
