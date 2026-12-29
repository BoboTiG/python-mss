"""This is part of the MSS Python's module.
Source: https://github.com/BoboTiG/python-mss.
"""

import ctypes
import itertools
from collections.abc import Callable

import pytest

from mss import MSS, ScreenShot
from mss.exception import ScreenShotError


def test_grab_monitor(mss_impl: Callable[..., MSS]) -> None:
    with mss_impl() as sct:
        for mon in sct.monitors:
            image = sct.grab(mon)
            assert isinstance(image, ScreenShot)
            assert isinstance(image.bgra, memoryview)


def test_grab_part_of_screen(mss_impl: Callable[..., MSS]) -> None:
    with mss_impl() as sct:
        for width, height in itertools.product(range(1, 42), range(1, 42)):
            monitor = {"top": 160, "left": 160, "width": width, "height": height}
            image = sct.grab(monitor)

            assert image.top == 160
            assert image.left == 160
            assert image.width == width
            assert image.height == height


def test_get_pixel(raw: bytes) -> None:
    image = ScreenShot.from_size(bytearray(raw), 1024, 768)
    assert image.width == 1024
    assert image.height == 768
    assert len(image.pixels) == 768
    assert len(image.pixels[0]) == 1024

    assert image.pixel(0, 0) == (135, 152, 192)
    assert image.pixel(image.width // 2, image.height // 2) == (0, 0, 0)
    assert image.pixel(image.width - 1, image.height - 1) == (135, 152, 192)

    with pytest.raises(ScreenShotError):
        image.pixel(image.width + 1, 12)

    # Negative coordinates are out of range too; they must not wrap around
    # to the opposite edge via Python's negative indexing.
    with pytest.raises(ScreenShotError):
        image.pixel(-1, 0)
    with pytest.raises(ScreenShotError):
        image.pixel(0, -1)


def test_ctypes_pointers_from_bgra(raw: bytes) -> None:
    image = ScreenShot.from_size(bytearray(raw), 1024, 768)
    assert image.bgra.readonly is False

    bgra_array = (ctypes.c_uint8 * len(image.bgra)).from_buffer(image.bgra)
    void_ptr = ctypes.c_void_p(ctypes.addressof(bgra_array))
    uint8_ptr = ctypes.cast(void_ptr, ctypes.POINTER(ctypes.c_uint8))

    assert void_ptr.value is not None
    assert uint8_ptr[0] == raw[0]
    assert uint8_ptr[1] == raw[1]
    assert uint8_ptr[2] == raw[2]
    assert uint8_ptr[3] == raw[3]
