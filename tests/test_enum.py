from enum import Enum, IntEnum, IntFlag, StrEnum
from typing import Annotated

import msgspec
import pytest

from fmtspec import (
    DecodeError,
    EncodeError,
    TypeConversionError,
    decode,
    decode_inspect,
    derive_fmt,
    encode,
    encode_inspect,
    sizeof,
    types,
)


class FixKind(IntEnum):
    NONE = 0
    GPS = 1
    DIFFERENTIAL = 2


class Mode(StrEnum):
    OFF = "off"
    GPS = "gps"


class Permission(IntFlag):
    READ = 1
    WRITE = 2


class Report(msgspec.Struct):
    fix: Annotated[FixKind, types.u8]
    sequence: Annotated[int, types.u16le]


class TextReport(msgspec.Struct):
    mode: Annotated[Mode, types.Str(size=3, encoding="ascii")]


class PlainFixKind(Enum):
    NONE = 0
    GPS = 1


class PlainMode(Enum):
    OFF = "off"
    GPS = "gps"


class PlainEnumReport(msgspec.Struct):
    fix: Annotated[PlainFixKind, types.u8]


def test_enum_format_roundtrip_and_validation() -> None:
    fmt = types.Enum(FixKind, fmt=types.u8, strict=True)

    assert sizeof(fmt) == 1
    assert encode(FixKind.GPS, fmt) == b"\x01"
    assert decode(b"\x01", fmt) is FixKind.GPS
    assert encode(2, fmt) == b"\x02"

    with pytest.raises(EncodeError, match="Invalid enum value 3"):
        encode(3, fmt)

    with pytest.raises(DecodeError, match="Invalid enum value 3"):
        decode(b"\x03", fmt)


def test_non_strict_enum_preserves_unknown_values() -> None:
    int_fmt = types.Enum(FixKind, fmt=types.u8)
    str_fmt = types.Enum(Mode, fmt=types.Str(size=3, encoding="ascii"))

    assert decode(b"\x03", int_fmt) == 3
    assert encode(3, int_fmt) == b"\x03"
    assert decode(encode(3, int_fmt), int_fmt) == 3
    assert decode(b"new", str_fmt) == "new"
    assert encode("new", str_fmt) == b"new"


def test_intflag_preserves_unnamed_bits() -> None:
    fmt = types.Enum(Permission, fmt=types.u8)

    decoded = decode(b"\x08", fmt)

    assert isinstance(decoded, Permission)
    assert decoded.name is None
    assert encode(decoded, fmt) == b"\x08"


def test_enum_supports_intenum_and_strenum_formats() -> None:
    int_fmt = types.Enum(FixKind, fmt=types.u16le, strict=True)
    str_fmt = types.Enum(Mode, fmt=types.Str(size=3, encoding="ascii"), strict=True)

    assert encode(FixKind.GPS, int_fmt) == b"\x01\x00"
    assert decode(b"\x01\x00", int_fmt) is FixKind.GPS
    assert decode(b"\x01\x00", int_fmt, type=FixKind) is FixKind.GPS
    assert sizeof(str_fmt) == 3
    assert encode(Mode.GPS, str_fmt) == b"gps"
    assert decode(b"gps", str_fmt) is Mode.GPS
    assert encode("off", str_fmt) == b"off"
    assert sizeof(types.Enum(Mode, fmt=types.Str())) is None

    with pytest.raises(EncodeError, match="Invalid enum value 'bad'"):
        encode("bad", str_fmt)
    with pytest.raises(DecodeError, match="Invalid enum value 'bad'"):
        decode(b"bad", str_fmt)


def test_annotated_enum_uses_native_conversion_and_class_sizeof() -> None:
    report = Report(fix=FixKind.DIFFERENTIAL, sequence=0x1234)

    fmt = derive_fmt(Report)
    assert isinstance(fmt, dict)
    assert next(iter(fmt.values())) is types.u8
    assert sizeof(Report) == 3

    data = encode(report)
    assert data == b"\x02\x34\x12"
    assert decode(data, fmt) == {"fix": 2, "sequence": 0x1234}
    assert decode(data, type=Report) == report


def test_annotated_strenum_is_inferred() -> None:
    report = TextReport(mode=Mode.GPS)

    fmt = derive_fmt(TextReport)
    assert isinstance(fmt, dict)
    assert isinstance(next(iter(fmt.values())), types.Str)
    assert sizeof(TextReport) == 3
    assert encode(report) == b"gps"
    assert decode(b"gps", fmt) == {"mode": "gps"}
    assert decode(b"gps", type=TextReport) == report


def test_plain_enum_uses_msgspec_native_conversion() -> None:
    report = PlainEnumReport(fix=PlainFixKind.GPS)

    fmt = derive_fmt(PlainEnumReport)
    assert isinstance(fmt, dict)
    assert next(iter(fmt.values())) is types.u8
    data = encode(report)
    assert data == b"\x01"
    assert decode(data, type=PlainEnumReport) == report

    with pytest.raises(TypeConversionError):
        decode(b"\x02", type=PlainEnumReport)


def test_enum_format_composes_with_array_and_inspection() -> None:
    fmt = types.Enum(FixKind, fmt=types.u8)
    array_fmt = types.array(fmt, dims=2)
    values = [FixKind.NONE, FixKind.GPS]

    assert sizeof(array_fmt) == 2
    assert decode(encode(values, array_fmt), array_fmt) == values

    data, tree = encode_inspect(FixKind.GPS, fmt)
    assert data == b"\x01"
    assert tree.size == 1
    decoded, decode_tree = decode_inspect(data, fmt)
    assert decoded is FixKind.GPS
    assert decode_tree.value is FixKind.GPS


def test_plain_enum_supports_scalar_values() -> None:
    int_fmt = types.Enum(PlainFixKind, fmt=types.u8)
    str_fmt = types.Enum(PlainMode, fmt=types.Str(size=3, encoding="ascii"))

    assert encode(PlainFixKind.GPS, int_fmt) == b"\x01"
    assert decode(b"\x01", int_fmt) is PlainFixKind.GPS
    assert decode(b"\x02", int_fmt) == 2
    assert encode(PlainMode.GPS, str_fmt) == b"gps"
    assert decode(b"gps", str_fmt) is PlainMode.GPS
    assert decode(b"new", str_fmt) == "new"

    strict_fmt = types.Enum(PlainFixKind, fmt=types.u8, strict=True)
    with pytest.raises(EncodeError, match="Invalid enum value 3"):
        encode(3, strict_fmt)
    with pytest.raises(DecodeError, match="Invalid enum value 3"):
        decode(b"\x03", strict_fmt)


def test_enum_rejects_values_incompatible_with_underlying_format() -> None:
    with pytest.raises(TypeError, match="string values"):
        types.Enum(FixKind, fmt=types.Str(size=1))
