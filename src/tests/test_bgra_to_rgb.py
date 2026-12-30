"""This is part of the MSS Python's module.
Source: https://github.com/BoboTiG/python-mss.
"""

import ctypes

import pytest

from mss.base import ScreenShot


def test_good_types(raw: bytes) -> None:
    image = ScreenShot.from_size(bytearray(raw), 1024, 768)
    assert isinstance(image.rgb, memoryview)


def test_contents() -> None:
    image = ScreenShot.from_size(b"BGRA" * 1024 * 768, 1024, 768)
    assert bytes(image.rgb) == b"RGB" * 1024 * 768


def test_ctypes_pointers_from_rgb() -> None:
    image = ScreenShot.from_size(b"BGRA" * 4, 2, 2)
    assert image.rgb.readonly is False

    rgb_array = (ctypes.c_uint8 * len(image.rgb)).from_buffer(image.rgb)
    void_ptr = ctypes.c_void_p(ctypes.addressof(rgb_array))
    uint8_ptr = ctypes.cast(void_ptr, ctypes.POINTER(ctypes.c_uint8))

    assert void_ptr.value is not None
    assert uint8_ptr[0] == ord("R")
    assert uint8_ptr[1] == ord("G")
    assert uint8_ptr[2] == ord("B")


@pytest.mark.parametrize("buffer_type", [bytes, bytearray])
@pytest.mark.parametrize("shape", [(4, 4), (2, 2, 4)])
def test_contiguous_shaped_bgra_buffer(buffer_type: type[bytes] | type[bytearray], shape: tuple[int, ...]) -> None:
    data = buffer_type(b"BGRAbgra12345678")
    shaped = memoryview(data).cast("B", shape=shape)

    image = ScreenShot.from_size(shaped, 2, 2)

    assert bytes(image.rgb) == b"RGBrgb321765"
    assert image.bgra.ndim == 1
    assert image.bgra.obj is data
    assert image.bgra.readonly == shaped.readonly
    assert image.pixel(0, 0) == (ord("R"), ord("G"), ord("B"))
    assert image.pixel(1, 1) == (ord("7"), ord("6"), ord("5"))


def test_contiguous_shaped_bgra_buffer_pixels() -> None:
    shaped = memoryview(b"BGRAbgra12345678").cast("B", shape=(2, 2, 4))

    image = ScreenShot.from_size(shaped, 2, 2)

    assert image.pixels == [
        ((ord("R"), ord("G"), ord("B")), (ord("r"), ord("g"), ord("b"))),
        ((ord("3"), ord("2"), ord("1")), (ord("7"), ord("6"), ord("5"))),
    ]
