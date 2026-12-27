import os

import pytest
from PySide6.QtCore import QCoreApplication, Qt

from lab_manager.webengine_config import configure_qt_webengine


_GPU_FALLBACK_FLAGS = (
    "--disable-accelerated-video-decode --disable-gpu"
)


def test_linux_uses_existing_qt_and_chromium_gpu_fallbacks(monkeypatch):
    monkeypatch.setattr("lab_manager.webengine_config.sys.platform", "linux")
    monkeypatch.delenv("QT_QUICK_BACKEND", raising=False)
    monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--custom-flag")

    configure_qt_webengine()

    assert os.environ["QT_QUICK_BACKEND"] == "software"
    assert os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] == (
        f"--custom-flag {_GPU_FALLBACK_FLAGS}"
    )


def test_windows_enables_shared_contexts_without_changing_gpu_flags(
    monkeypatch,
):
    monkeypatch.setattr("lab_manager.webengine_config.sys.platform", "win32")
    monkeypatch.delenv("QT_QUICK_BACKEND", raising=False)
    monkeypatch.setenv(
        "QTWEBENGINE_CHROMIUM_FLAGS",
        "--custom-flag",
    )
    if QCoreApplication.instance() is not None:
        pytest.skip("OpenGL sharing must be configured before the app exists")

    configure_qt_webengine()

    assert "QT_QUICK_BACKEND" not in os.environ
    assert os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] == (
        "--custom-flag"
    )
    assert QCoreApplication.testAttribute(
        Qt.ApplicationAttribute.AA_ShareOpenGLContexts
    )


def test_other_platforms_keep_qt_defaults(monkeypatch):
    monkeypatch.setattr("lab_manager.webengine_config.sys.platform", "darwin")
    monkeypatch.delenv("QT_QUICK_BACKEND", raising=False)
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)

    configure_qt_webengine()

    assert "QT_QUICK_BACKEND" not in os.environ
    assert "QTWEBENGINE_CHROMIUM_FLAGS" not in os.environ
