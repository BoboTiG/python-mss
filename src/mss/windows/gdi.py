"""GDI-based backend for MSS on Microsoft Windows.

Uses user32/gdi32 APIs to capture the desktop and enumerate monitors.
This implementation uses CreateDIBSection for direct memory access to pixel data.
"""

from __future__ import annotations

import ctypes
import sys
from contextlib import contextmanager
from ctypes import POINTER, WINFUNCTYPE, Structure, WinError, _Pointer
from ctypes.wintypes import (
    BOOL,
    BYTE,
    DWORD,
    HANDLE,
    HBITMAP,
    HDC,
    HGDIOBJ,
    HMONITOR,
    HWND,
    INT,
    LONG,
    LPARAM,
    LPRECT,
    LPVOID,
    RECT,
    UINT,
    WORD,
)
from typing import TYPE_CHECKING

from mss.base import MSSImplementation
from mss.exception import ScreenShotError
from mss.models import Monitor

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from mss.models import CFunctionsErrChecked, Monitors, Region

__all__ = ()


LPCRECT = POINTER(RECT)  # Actually a const pointer, but ctypes has no const.
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020
CCHDEVICENAME = 32
MONITORINFOF_PRIMARY = 0x01
EDD_GET_DEVICE_INTERFACE_NAME = 0x00000001
# DPI_AWARENESS_CONTEXT pseudo-handles (Windows 10 1607+; V2 needs 1703+).
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = -3
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
PROCESS_PER_MONITOR_DPI_AWARE = 2


class BITMAPINFOHEADER(Structure):
    """Information about the dimensions and color format of a DIB."""

    _fields_ = (
        ("biSize", DWORD),
        ("biWidth", LONG),
        ("biHeight", LONG),
        ("biPlanes", WORD),
        ("biBitCount", WORD),
        ("biCompression", DWORD),
        ("biSizeImage", DWORD),
        ("biXPelsPerMeter", LONG),
        ("biYPelsPerMeter", LONG),
        ("biClrUsed", DWORD),
        ("biClrImportant", DWORD),
    )


class BITMAPINFO(Structure):
    """Structure that defines the dimensions and color information for a DIB."""

    # The bmiColors entry is variable length, but it's unused the way we do things.  We declare it to be four bytes,
    # which is how it's declared in C.
    _fields_ = (("bmiHeader", BITMAPINFOHEADER), ("bmiColors", BYTE * 4))


class MONITORINFOEXW(Structure):
    """Extended monitor information structure.
    https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-monitorinfoexw
    """

    _fields_ = (
        ("cbSize", DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", DWORD),
        ("szDevice", WORD * CCHDEVICENAME),
    )


class DISPLAY_DEVICEW(Structure):  # noqa: N801
    """Display device information structure.
    https://learn.microsoft.com/en-us/windows/win32/api/wingdi/ns-wingdi-display_devicew
    """

    _fields_ = (
        ("cb", DWORD),
        ("DeviceName", WORD * 32),
        ("DeviceString", WORD * 128),
        ("StateFlags", DWORD),
        ("DeviceID", WORD * 128),
        ("DeviceKey", WORD * 128),
    )


MONITORNUMPROC = WINFUNCTYPE(BOOL, HMONITOR, HDC, POINTER(RECT), LPARAM)


def _check_result(result: int | _Pointer, func: Callable, arguments: tuple) -> tuple:
    """Raise if ``result`` is 0/NULL for functions that do not document GetLastError."""
    if not result:
        details = {
            "func": func.__name__,
            "args": arguments,
            "error_msg": "The function returned a failure value.",
        }
        msg = f"Windows graphics function returned failure: {func.__name__}"
        raise ScreenShotError(msg, details=details)
    return arguments


def _check_result_with_last_error(result: int | _Pointer, func: Callable, arguments: tuple) -> tuple:
    """Raise if ``result`` is 0/NULL for functions that document GetLastError."""
    if not result:
        error_code = ctypes.get_last_error()
        details = {
            "func": func.__name__,
            "args": arguments,
            "error_code": error_code,
        }
        if error_code == 0:
            # Do not use WinError(0) here: its message is "The operation completed successfully", which makes the
            # failure look like a success.
            details["error_msg"] = (
                "The function returned a failure value, but no Windows last-error code was available."
            )
            msg = f"Windows graphics function returned failure but no last-error code was available: {func.__name__}"
            raise ScreenShotError(msg, details=details)
        # Notably, the errno that is in winerror may not be relevant.  Use the winerror and strerror attributes instead.
        winerror = WinError(error_code)
        details["error_msg"] = winerror.strerror
        msg = f"Windows graphics function failed: {func.__name__}: {winerror.strerror}"
        raise ScreenShotError(msg, details=details) from winerror
    return arguments


# C functions that will be initialised later.
#
# Available attr: gdi32, user32.
#
# Note: keep it sorted by cfunction.
CFUNCTIONS: CFunctionsErrChecked = {
    # Syntax: cfunction: (attr, argtypes, restype, errcheck)
    "BitBlt": ("gdi32", [HDC, INT, INT, INT, INT, HDC, INT, INT, DWORD], BOOL, _check_result_with_last_error),
    "CreateCompatibleDC": ("gdi32", [HDC], HDC, _check_result),
    # CreateDIBSection: ppvBits (4th param) receives a pointer to the DIB pixel data.
    # hSection is NULL and offset is 0 to have the system allocate the memory.
    "CreateDIBSection": (
        "gdi32",
        [HDC, POINTER(BITMAPINFO), UINT, POINTER(LPVOID), HANDLE, DWORD],
        HBITMAP,
        _check_result_with_last_error,
    ),
    "DeleteDC": ("gdi32", [HDC], BOOL, _check_result),
    "DeleteObject": ("gdi32", [HGDIOBJ], BOOL, _check_result),
    "EnumDisplayDevicesW": ("user32", [POINTER(WORD), DWORD, POINTER(DISPLAY_DEVICEW), DWORD], BOOL, None),
    "EnumDisplayMonitors": ("user32", [HDC, LPCRECT, MONITORNUMPROC, LPARAM], BOOL, _check_result),
    # GdiFlush flushes the calling thread's current batch of GDI operations.
    # This ensures DIB memory is fully updated before reading.
    "GdiFlush": ("gdi32", [], BOOL, None),
    # While GetSystemMetrics will return 0 if the parameter is invalid, it will also sometimes return 0 if the
    # parameter is valid but the value is actually 0 (e.g., SM_CLEANBOOT on a normal boot).  Thus, we do not attach an
    # errcheck function here.
    "GetSystemMetrics": ("user32", [INT], INT, None),
    "GetMonitorInfoW": ("user32", [HMONITOR, POINTER(MONITORINFOEXW)], BOOL, _check_result),
    "GetWindowDC": ("user32", [HWND], HDC, _check_result),
    "ReleaseDC": ("user32", [HWND, HDC], INT, _check_result),
    # SelectObject returns NULL on error the way we call it.  If it's called to select a region, it returns HGDI_ERROR
    # on error.
    "SelectObject": ("gdi32", [HDC, HGDIOBJ], HGDIOBJ, _check_result),
}


class MSSImplGdi(MSSImplementation):
    """Multiple ScreenShots implementation for Microsoft Windows (GDI backend).

    This implementation uses CreateDIBSection for direct memory access to pixel data,
    which eliminates the need for GetDIBits. The DIB pixel data is written directly
    to system-managed memory that we can read from.

    This backend is selected by ``backend="default"`` and has no Windows-specific
    constructor parameters.

    .. seealso::

        :py:class:`mss.MSS`
            Lists constructor parameters.
    """

    __slots__ = {
        "_bmi",
        "_dib",
        "_dib_array",
        "_dib_bits",
        "_region_width_height",
        "_set_thread_dpi_context",
        "_thread_dpi_context",
        "gdi32",
        "user32",
    }

    def __init__(self) -> None:
        super().__init__()

        # user32 and gdi32 should not be changed after initialization.
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._set_cfunctions()
        self._set_dpi_awareness()
        self._set_thread_dpi_context = self._get_set_thread_dpi_context()
        self._thread_dpi_context = self._select_thread_dpi_context()
        self._check_dpi_awareness()

        # Available instance-specific variables
        self._region_width_height: tuple[int, int] | None = None
        self._dib: HBITMAP | None = None
        self._dib_bits: LPVOID = LPVOID()  # Pointer to DIB pixel data
        self._dib_array: ctypes.Array[ctypes.c_char] | None = None  # Cached array view of DIB memory

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        # biWidth and biHeight are set in grab().
        bmi.bmiHeader.biPlanes = 1  # Always 1
        bmi.bmiHeader.biBitCount = 32  # 32-bit RGBX
        bmi.bmiHeader.biCompression = 0  # 0 = BI_RGB (no compression)
        bmi.bmiHeader.biSizeImage = 0  # Windows infers the size
        bmi.bmiHeader.biXPelsPerMeter = 0  # Unspecified
        bmi.bmiHeader.biYPelsPerMeter = 0  # Unspecified
        bmi.bmiHeader.biClrUsed = 0
        bmi.bmiHeader.biClrImportant = 0
        self._bmi = bmi

    def close(self) -> None:
        if self._dib:
            self.gdi32.DeleteObject(self._dib)
            self._dib = None

    def _set_cfunctions(self) -> None:
        """Set all ctypes functions and attach them to attributes."""
        cfactory = self._cfactory
        attrs = {
            "gdi32": self.gdi32,
            "user32": self.user32,
        }
        for func, (attr, argtypes, restype, errcheck) in CFUNCTIONS.items():
            cfactory(attrs[attr], func, argtypes, restype, errcheck)

    def _set_dpi_awareness(self) -> None:
        """Set DPI awareness to capture full screen on Hi-DPI monitors."""
        version = sys.getwindowsversion()[:2]
        if version >= (6, 3):
            # Windows 8.1+
            # Here 2 = PROCESS_PER_MONITOR_DPI_AWARE, which means:
            #     per monitor DPI aware. This app checks for the DPI when it is
            #     created and adjusts the scale factor whenever the DPI changes.
            #     These applications are not automatically scaled by the system.
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        elif (6, 0) <= version < (6, 3):
            # Windows Vista, 7, 8, and Server 2012
            self.user32.SetProcessDPIAware()

    def _get_set_thread_dpi_context(self) -> Callable | None:
        """Return ``SetThreadDpiAwarenessContext`` when available (Windows 10 1607+), else ``None``."""
        func = getattr(self.user32, "SetThreadDpiAwarenessContext", None)
        if func is None:
            return None
        func.argtypes = [HANDLE]
        func.restype = HANDLE
        return func

    def _select_thread_dpi_context(self) -> int | None:
        """Return the per-monitor DPI awareness context supported by this Windows version, or ``None``.

        ``IsValidDpiAwarenessContext`` (Windows 10 1607+) is probed once here, so that ``grab()`` does not have to try
        the V2 context and fall back to V1 on every call on systems older than Windows 10 1703.
        """
        if self._set_thread_dpi_context is None:
            return None
        is_valid = getattr(self.user32, "IsValidDpiAwarenessContext", None)
        if is_valid is None:
            return None
        is_valid.argtypes = [HANDLE]
        is_valid.restype = BOOL
        for context in (DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE):
            if is_valid(context):
                return context
        return None

    def _process_is_per_monitor_dpi_aware(self) -> bool:
        """Tell whether the process itself is per-monitor DPI aware (Windows 8.1+)."""
        awareness = ctypes.c_int()
        result = ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(awareness))
        return result == 0 and awareness.value == PROCESS_PER_MONITOR_DPI_AWARE

    def _check_dpi_awareness(self) -> None:
        """Fail loudly if per-monitor DPI coordinates cannot be guaranteed.

        The GDI backend works in physical desktop coordinates.  If the process is not per-monitor DPI aware (because
        its DPI mode was already locked by the host) and no thread-level context is available either, Windows would
        silently return scaled coordinates.
        """
        if self._thread_dpi_context is not None:
            return
        if sys.getwindowsversion()[:2] < (6, 3):
            # Windows Vista, 7, 8 and Server 2012 only know "system DPI aware", which is what is requested above.
            return
        if not self._process_is_per_monitor_dpi_aware():
            msg = "Unable to make the process per-monitor DPI aware; monitor coordinates would be scaled."
            raise ScreenShotError(msg)

    @contextmanager
    def _per_monitor_dpi(self) -> Iterator[None]:
        """Make the calling thread per-monitor DPI aware for the duration of the block.

        ``SetProcessDpiAwareness()`` fails with ``E_ACCESSDENIED`` when the process DPI mode was already set
        (by the host executable's manifest, a GUI toolkit, or an earlier call).  The process then stays
        system-DPI aware and Windows reports monitor sizes scaled by the primary monitor's DPI (issue #219).
        A thread-level DPI context still works in that case, and the previous thread context is restored
        afterwards.  Note that the process-level setting made in ``__init__()`` is not undone: if the host did not
        lock its DPI mode before ``MSS()`` was created, the process becomes per-monitor DPI aware.
        """
        set_context = self._set_thread_dpi_context
        context = self._thread_dpi_context
        if set_context is None or context is None:
            # Nothing to do: ``_check_dpi_awareness()`` already ensured that the process is per-monitor aware.
            yield
            return
        previous = set_context(context)
        if not previous:
            msg = "SetThreadDpiAwarenessContext() failed; monitor coordinates would be scaled."
            raise ScreenShotError(msg)
        try:
            yield
        finally:
            set_context(previous)

    def monitors(self) -> Monitors:
        with self._per_monitor_dpi():
            return self._monitors()

    def _monitors(self) -> Monitors:
        int_ = int
        user32 = self.user32
        get_system_metrics = user32.GetSystemMetrics

        monitors = []

        # All monitors
        monitors.append(
            Monitor(
                left=int_(get_system_metrics(76)),  # SM_XVIRTUALSCREEN
                top=int_(get_system_metrics(77)),  # SM_YVIRTUALSCREEN
                width=int_(get_system_metrics(78)),  # SM_CXVIRTUALSCREEN
                height=int_(get_system_metrics(79)),  # SM_CYVIRTUALSCREEN
            ),
        )

        # Each monitor
        @MONITORNUMPROC
        def callback(hmonitor: HMONITOR, _data: HDC, rect: LPRECT, _dc: LPARAM) -> bool:
            """Callback for monitorenumproc() function, it will return
            a RECT with appropriate values.
            """
            # Get monitor info to check if it's the primary monitor and get device name
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            user32.GetMonitorInfoW(hmonitor, ctypes.byref(info))

            rct = rect.contents
            left = int_(rct.left)
            top = int_(rct.top)
            # Check the dwFlags field for MONITORINFOF_PRIMARY
            is_primary = bool(info.dwFlags & MONITORINFOF_PRIMARY)
            display_device = DISPLAY_DEVICEW()
            display_device.cb = ctypes.sizeof(DISPLAY_DEVICEW)

            # EnumDisplayDevicesW can get friendly name (e.g. "Generic PnP Monitor")
            device_string: str | None = None
            if user32.EnumDisplayDevicesW(
                ctypes.cast(ctypes.addressof(info.szDevice), POINTER(WORD)),
                0,
                ctypes.byref(display_device),
                0,
            ):
                device_string = ctypes.wstring_at(ctypes.addressof(display_device.DeviceString))

            # Get device interface name (stable per-physical-monitor ID) when supported
            unique_id: str | None = None
            if user32.EnumDisplayDevicesW(
                ctypes.cast(ctypes.addressof(info.szDevice), POINTER(WORD)),
                0,
                ctypes.byref(display_device),
                EDD_GET_DEVICE_INTERFACE_NAME,
            ):
                unique_id = ctypes.wstring_at(ctypes.addressof(display_device.DeviceID))

            monitors.append(
                Monitor(
                    left=left,
                    top=top,
                    width=int_(rct.right) - left,
                    height=int_(rct.bottom) - top,
                    is_primary=is_primary,
                    name=device_string,
                    unique_id=unique_id,
                ),
            )
            return True

        user32.EnumDisplayMonitors(0, None, callback, 0)

        return monitors

    def grab(self, region: Region, /) -> bytearray:
        """Retrieve all pixels from a capture region, with per-monitor DPI coordinates."""
        with self._per_monitor_dpi():
            return self._grab(region)

    def _grab(self, region: Region, /) -> bytearray:
        """Retrieve all pixels from a capture region using CreateDIBSection.

        Device contexts (srcdc / memdc) are acquired and released within each
        call.  This avoids holding GDI resources across threads and allows
        ``MSS()`` construction to succeed even when ``GetWindowDC(0)`` would
        fail (locked screen, UAC, RDP).  See issue #509.

        Note on biHeight: A bottom-up DIB is specified by setting the height to a
        positive number, while a top-down DIB is specified by setting the height
        to a negative number. We use negative height for top-down orientation.
        https://learn.microsoft.com/en-us/windows/win32/api/wingdi/ns-wingdi-bitmapinfoheader
        https://learn.microsoft.com/en-us/windows/win32/api/wingdi/nf-wingdi-createdibsection
        """
        gdi = self.gdi32
        srcdc = self.user32.GetWindowDC(0)
        try:
            memdc = gdi.CreateCompatibleDC(srcdc)
            try:
                width, height = region.width, region.height

                if self._region_width_height != (width, height):
                    self._region_width_height = (width, height)
                    self._bmi.bmiHeader.biWidth = width
                    self._bmi.bmiHeader.biHeight = -height  # Negative for top-down DIB

                    if self._dib:
                        gdi.DeleteObject(self._dib)
                        self._dib = None

                    # CreateDIBSection creates the DIB and returns a pointer to the pixel data
                    self._dib_bits = LPVOID()
                    self._dib = gdi.CreateDIBSection(
                        memdc,
                        self._bmi,
                        DIB_RGB_COLORS,
                        ctypes.byref(self._dib_bits),
                        None,  # hSection = NULL (system allocates memory)
                        0,  # offset = 0
                    )

                    # Create a ctypes array type that maps directly to the DIB memory.
                    # This avoids the overhead of ctypes.string_at() creating an intermediate bytes object.
                    size = width * height * 4
                    array_type = ctypes.c_char * size
                    self._dib_array = ctypes.cast(self._dib_bits, POINTER(array_type)).contents

                # Select the cached DIB into the per-call memdc so BitBlt writes into it.
                gdi.SelectObject(memdc, self._dib)

                # BitBlt copies screen content directly into the DIB's memory
                gdi.BitBlt(
                    memdc,
                    0,
                    0,
                    width,
                    height,
                    srcdc,
                    region.left,
                    region.top,
                    SRCCOPY | CAPTUREBLT,
                )

                # Flush GDI operations to ensure DIB memory is fully updated before reading.
                gdi.GdiFlush()

                # Read directly from DIB memory via the cached array view
                assert self._dib_array is not None  # noqa: S101  for type checker
                return bytearray(self._dib_array)
            finally:
                gdi.DeleteDC(memdc)
        finally:
            self.user32.ReleaseDC(0, srcdc)

    def cursor(self) -> None:
        """Retrieve all cursor data. Pixels have to be RGB."""
        return
