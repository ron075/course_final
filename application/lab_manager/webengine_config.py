import os
import sys


_GPU_FALLBACK_PLATFORMS = {"linux"}
_QTWEBENGINE_GPU_FALLBACK_FLAGS = (
    "--disable-accelerated-video-decode",
    "--disable-gpu",
)


def configure_qt_webengine() -> None:
    if sys.platform == "linux":
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
    if sys.platform == "win32":
        from PySide6.QtCore import QCoreApplication, Qt

        if QCoreApplication.instance() is None:
            QCoreApplication.setAttribute(
                Qt.ApplicationAttribute.AA_ShareOpenGLContexts
            )
        return
    if sys.platform not in _GPU_FALLBACK_PLATFORMS:
        return

    chromium_flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "").strip()
    existing_flags = set(chromium_flags.split())
    for flag in _QTWEBENGINE_GPU_FALLBACK_FLAGS:
        if flag not in existing_flags:
            chromium_flags = f"{chromium_flags} {flag}".strip()
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = chromium_flags
