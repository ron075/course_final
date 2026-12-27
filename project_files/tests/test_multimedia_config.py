import ctypes.util
import os

from lab_manager.multimedia_config import configure_qt_multimedia_backends


_HW_BACKENDS = (
    "cuda,drm,dxva2,d3d11va,d3d12va,opencl,qsv,vaapi,"
    "videotoolbox,mediacodec,vulkan"
)


def test_missing_nvidia_vdpau_backend_is_excluded_on_linux(monkeypatch):
    monkeypatch.setattr("lab_manager.multimedia_config.sys.platform", "linux")
    monkeypatch.setattr(ctypes.util, "find_library", lambda _name: None)
    monkeypatch.delenv("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", raising=False)
    monkeypatch.delenv("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", raising=False)

    configure_qt_multimedia_backends()

    assert os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"] == _HW_BACKENDS
    assert os.environ["QT_FFMPEG_ENCODING_HW_DEVICE_TYPES"] == _HW_BACKENDS


def test_existing_hardware_backend_settings_are_preserved(monkeypatch):
    monkeypatch.setattr("lab_manager.multimedia_config.sys.platform", "linux")
    monkeypatch.setattr(ctypes.util, "find_library", lambda _name: None)
    monkeypatch.setenv("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "my-custom-list")
    monkeypatch.delenv("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", raising=False)

    configure_qt_multimedia_backends()

    assert os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"] == "my-custom-list"
    assert os.environ["QT_FFMPEG_ENCODING_HW_DEVICE_TYPES"] == _HW_BACKENDS


def test_other_platforms_keep_qt_default_hardware_backend_settings(monkeypatch):
    monkeypatch.setattr("lab_manager.multimedia_config.sys.platform", "darwin")
    monkeypatch.setattr(ctypes.util, "find_library", lambda _name: None)
    monkeypatch.delenv("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", raising=False)
    monkeypatch.delenv("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", raising=False)

    configure_qt_multimedia_backends()

    assert "QT_FFMPEG_DECODING_HW_DEVICE_TYPES" not in os.environ
    assert "QT_FFMPEG_ENCODING_HW_DEVICE_TYPES" not in os.environ
