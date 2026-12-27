import ctypes.util
import os
import sys


_LINUX_FFMPEG_HARDWARE_BACKENDS = (
    "cuda,drm,dxva2,d3d11va,d3d12va,opencl,qsv,vaapi,"
    "videotoolbox,mediacodec,vulkan"
)


def configure_qt_multimedia_backends() -> None:
    if (
        sys.platform != "linux"
        or ctypes.util.find_library("vdpau_nvidia") is not None
    ):
        return
    os.environ.setdefault(
        "QT_FFMPEG_DECODING_HW_DEVICE_TYPES",
        _LINUX_FFMPEG_HARDWARE_BACKENDS,
    )
    os.environ.setdefault(
        "QT_FFMPEG_ENCODING_HW_DEVICE_TYPES",
        _LINUX_FFMPEG_HARDWARE_BACKENDS,
    )
