"""This is part of the MSS Python's module.
Source: https://github.com/BoboTiG/python-mss.
"""

import ctypes.util
import platform
import threading
import time
from typing import Any
from unittest.mock import patch

import pytest

import mss
from mss.exception import ScreenShotError

if platform.system().lower() != "darwin":
    pytestmark = pytest.mark.skip

import mss.darwin


def test_repr() -> None:
    # CGPoint
    point = mss.darwin.CGPoint(2.0, 1.0)
    ref1 = mss.darwin.CGPoint()
    ref1.x = 2.0
    ref1.y = 1.0
    assert repr(point) == repr(ref1)

    # CGSize
    size = mss.darwin.CGSize(2.0, 1.0)
    ref2 = mss.darwin.CGSize()
    ref2.width = 2.0
    ref2.height = 1.0
    assert repr(size) == repr(ref2)

    # CGRect
    rect = mss.darwin.CGRect(point, size)
    ref3 = mss.darwin.CGRect()
    ref3.origin.x = 2.0
    ref3.origin.y = 1.0
    ref3.size.width = 2.0
    ref3.size.height = 1.0
    assert repr(rect) == repr(ref3)


def test_implementation(monkeypatch: pytest.MonkeyPatch) -> None:
    # No `CoreGraphics` library
    version = float(".".join(platform.mac_ver()[0].split(".")[:2]))

    if version < 10.16:
        monkeypatch.setattr(ctypes.util, "find_library", lambda _: None)
        with pytest.raises(ScreenShotError):
            mss.MSS()
        monkeypatch.undo()

    with mss.MSS() as sct:
        assert isinstance(sct._impl, mss.darwin.MSSImplDarwin)  # For Mypy

        # Test monitor's rotation
        original = sct.monitors[1]
        monkeypatch.setattr(sct._impl.core, "CGDisplayRotation", lambda _: -90.0)
        sct._monitors = None
        modified = sct.monitors[1]
        assert original.width == modified.height
        assert original.height == modified.width
        monkeypatch.undo()

        # Test bad data retrieval
        monkeypatch.setattr(sct._impl.core, "CGWindowListCreateImage", lambda *_: None)
        with pytest.raises(ScreenShotError):
            sct.grab(sct.monitors[1])


def test_scaling_on() -> None:
    """Screnshots are taken at the nominal resolution by default, but scaling can be turned on manually."""
    # Grab a 1x1 screenshot
    region = {"top": 0, "left": 0, "width": 1, "height": 1}

    with mss.MSS() as sct:
        # Nominal resolution, i.e.: scaling is off
        assert sct.grab(region).size[0] == 1

        # Retina resolution, i.e.: scaling is on
        with patch.object(mss.darwin, "IMAGE_OPTIONS", 0):
            assert sct.grab(region).size[0] in {1, 2}  # 1 on the CI, 2 for all other the world


def test_grab_timeout_raises_and_releases_late_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stalled CoreGraphics capture must fail fast at grab_timeout and release any late image."""
    region = {"top": 0, "left": 0, "width": 1, "height": 1}
    unblock_capture = threading.Event()
    released = threading.Event()
    released_handles: list[Any] = []
    fake_image_ref = 0x1234

    def slow_create_image(*_args: Any) -> int:
        unblock_capture.wait(timeout=5.0)
        return fake_image_ref

    def fake_cfrelease(handle: Any) -> None:
        released_handles.append(handle)
        released.set()

    with mss.MSS(grab_timeout=0.05) as sct:
        assert isinstance(sct._impl, mss.darwin.MSSImplDarwin)  # For Mypy
        monkeypatch.setattr(sct._impl.core, "CGWindowListCreateImage", slow_create_image)
        monkeypatch.setattr(sct._impl.core, "CFRelease", fake_cfrelease)

        start = time.monotonic()
        with pytest.raises(ScreenShotError, match=r"timed out"):
            sct.grab(region)
        elapsed = time.monotonic() - start

        assert elapsed < 1.0

        # Allow the stalled CoreGraphics call to finish and verify the late CGImageRef is released.
        unblock_capture.set()
        assert released.wait(timeout=2.0)
        assert released_handles == [fake_image_ref]


def test_grab_timeout_succeeds_before_deadline() -> None:
    """Real CoreGraphics capture succeeds normally when grab_timeout is configured."""
    region = {"top": 0, "left": 0, "width": 1, "height": 1}

    with mss.MSS(grab_timeout=5.0) as sct:
        shot = sct.grab(region)
        assert shot.size == (1, 1)


@pytest.mark.parametrize(
    "bad_timeout",
    [0, -1, -0.01, float("nan"), float("inf"), float("-inf"), threading.TIMEOUT_MAX * 2, 1e300, True, False],
)
def test_grab_timeout_validation(bad_timeout: Any) -> None:
    """Invalid grab_timeout values must be rejected with ValueError."""
    with pytest.raises(ValueError, match=r"grab_timeout"):
        mss.MSS(grab_timeout=bad_timeout)


def test_grab_timeout_null_image_raises_screenshot_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Null CGImageRef returned within timeout still raises ScreenShotError."""
    region = {"top": 0, "left": 0, "width": 1, "height": 1}

    with mss.MSS(grab_timeout=1.0) as sct:
        assert isinstance(sct._impl, mss.darwin.MSSImplDarwin)  # For Mypy
        monkeypatch.setattr(sct._impl.core, "CGWindowListCreateImage", lambda *_: None)
        with pytest.raises(ScreenShotError, match=r"failed"):
            sct.grab(region)


def test_grab_timeout_propagates_capture_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exceptions raised by CGWindowListCreateImage propagate when grab_timeout is set."""
    region = {"top": 0, "left": 0, "width": 1, "height": 1}

    def boom(*_args: Any) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    with mss.MSS(grab_timeout=1.0) as sct:
        assert isinstance(sct._impl, mss.darwin.MSSImplDarwin)  # For Mypy
        monkeypatch.setattr(sct._impl.core, "CGWindowListCreateImage", boom)
        with pytest.raises(RuntimeError, match="boom"):
            sct.grab(region)
