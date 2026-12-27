import faulthandler
import sys

from .bootstrap import ensure_dependencies, ensure_project_venv
from .webengine_config import configure_qt_webengine

ensure_project_venv()
faulthandler.enable()
ensure_dependencies()
configure_qt_webengine()

from .icons import labmanager_icon
from PySide6.QtWidgets import QApplication, QMessageBox

from .client import OnlineClientLauncher
from .theme import ThemeManager


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("LabManager")
    app.setOrganizationName("Laboratory")
    app.setWindowIcon(labmanager_icon())

    themes = ThemeManager(app)
    try:
        themes.apply_saved_theme()
    except (OSError, ValueError) as error:
        QMessageBox.warning(
            None,
            "Theme settings could not be loaded",
            f"{error}\nThe built-in Light theme will be used.",
        )
        themes.recover_to_light_theme()

    window = OnlineClientLauncher(themes)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

