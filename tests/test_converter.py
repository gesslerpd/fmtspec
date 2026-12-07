from __future__ import annotations

from io import BytesIO
from math import ceil, floor

import pytest

from fmtspec import (
    DecodeError,
    EncodeError,
    decode,
    decode_inspect,
    decode_stream,
    encode,
    types,
)
from fmtspec.types import Converter, scale


def test_transform_roundtrip() -> None:
    fmt = Converter(types.u8, decode_fn=lambda raw: raw + 1, encode_fn=lambda value: value - 1)

    assert encode(6, fmt) == b"\x05"
    assert decode(b"\x05", fmt) == 6


def test_transform_preserves_inner_size() -> None:
    assert Converter(types.u16).size == 2


def test_transform_ref_fmt_has_dynamic_size() -> None:
    assert Converter(types.Ref("kind")).size is ...


def test_transform_composes_inside_mapping() -> None:
    fmt = {
        "count": Converter(
            types.u8, decode_fn=lambda raw: raw + 10, encode_fn=lambda value: value - 10
        )
    }

    assert encode({"count": 15}, fmt) == b"\x05"
    assert decode(b"\x05", fmt) == {"count": 15}


def test_transform_decode_inspect_keeps_semantic_and_wire_values() -> None:
    fmt = Converter(types.u8, decode_fn=lambda raw: raw + 1)

    value, tree = decode_inspect(b"\x05", fmt)

    assert value == 6
    assert tree.value == 6
    assert len(tree.children) == 1
    assert tree.children[0].value == 5


def test_transform_encode_errors_are_wrapped() -> None:
    fmt = Converter(types.u8, encode_fn=lambda value: value["missing"])

    with pytest.raises(EncodeError) as exc_info:
        encode({}, fmt)

    assert isinstance(exc_info.value.cause, KeyError)


def test_transform_decode_errors_are_wrapped() -> None:
    fmt = Converter(
        types.u8,
        decode_fn=lambda _raw: (_ for _ in ()).throw(ValueError("boom")),
    )

    with pytest.raises(DecodeError) as exc_info:
        decode(b"\x05", fmt)

    assert isinstance(exc_info.value.cause, ValueError)


def test_converter_supports_ref_based_fmt_encode_and_decode() -> None:
    fmt = {
        "wide": types.u8,
        "value": Converter(
            types.Switch(types.Ref("wide"), {0: types.u8, 1: types.u16}),
        ),
    }

    assert encode({"wide": 0, "value": 5}, fmt) == b"\x00\x05"
    assert decode(b"\x00\x05", fmt) == {"wide": 0, "value": 5}

    assert encode({"wide": 1, "value": 300}, fmt) == b"\x01\x01\x2c"
    assert decode(b"\x01\x01\x2c", fmt) == {"wide": 1, "value": 300}


def test_converter_ref_fmt_missing_key_is_wrapped_on_encode() -> None:
    fmt = {
        "value": Converter(types.Ref("bad")),
    }

    with pytest.raises(EncodeError) as exc_info:
        encode({"value": 8}, fmt)

    assert isinstance(exc_info.value.cause, KeyError)


def test_converter_ref_fmt_missing_key_is_wrapped_on_decode() -> None:
    fmt = {
        "value": Converter(types.Ref("bad")),
    }

    with pytest.raises(DecodeError) as exc_info:
        decode(b"\x05", fmt)

    assert isinstance(exc_info.value.cause, KeyError)


def test_scale_converter_roundtrip() -> None:
    fmt = scale(types.u8, 4)

    assert encode(12, fmt) == b"\x03"
    assert decode(b"\x03", fmt) == 12


@pytest.mark.parametrize(
    ("wire_fmt", "value"),
    [(types.u8, 42), (types.f32le, 1.25)],
)
def test_scale_factor_one_is_identity(wire_fmt, value) -> None:
    fmt = scale(wire_fmt, 1)

    encoded = encode(value, fmt)

    assert encoded == encode(value, wire_fmt)
    assert decode(encoded, fmt) == value


def test_scale_converter_rounds_integer_formats_by_default() -> None:
    fmt = scale(types.u8, 4)

    assert encode(6, fmt) == b"\x02"


@pytest.mark.parametrize(
    ("wide", "expected"),
    [(0, b"\x00\x04"), (1, b"\x01\x00\x04")],
)
def test_scale_with_switch_to_integer_fmt_rounds_by_default(wide, expected) -> None:
    fmt = {
        "wide": types.u8,
        "value": scale(
            types.Switch(types.Ref("wide"), {0: types.u8, 1: types.u16}),
            2,
        ),
    }
    value = {"wide": wide, "value": 7}

    encoded = encode(value, fmt)

    assert encoded == expected
    assert decode(encoded, fmt) == {"wide": wide, "value": 8}


def test_scale_converter_accepts_explicit_integer_conversion() -> None:
    fmt = scale(types.u8, 4, rounding=floor)

    assert encode(6, fmt) == b"\x01"


def test_scale_converter_rejects_non_positive_factors() -> None:
    with pytest.raises(ValueError, match="positive finite number"):
        scale(types.u8, 0)

    with pytest.raises(ValueError, match="positive finite number"):
        scale(types.u8, -1)

    with pytest.raises(ValueError, match="positive finite number"):
        scale(types.u8, float("inf"))


def test_scale_converter_supports_fractional_factor_with_round_function() -> None:
    factor = 180 / 2**31
    fmt = scale(types.i32le, factor, rounding=round)

    for raw in (1_000_000, -2_000_000):
        value = raw * factor
        encoded = encode(value, fmt)

        assert encoded == encode(raw, types.i32le)
        assert decode(encoded, fmt) == value


def test_scale_converter_rounds_fractional_values_for_integer_wire_types() -> None:
    fmt = scale(types.i32le, 0.1)

    assert encode(1.29, fmt) == encode(13, types.i32le)


def test_scale_converter_preserves_fractional_values_for_float_formats() -> None:
    factor = 0.1
    fmt = scale(types.f32le, factor)
    value = 1.25

    encoded = encode(value, fmt)

    assert decode(encoded, fmt) == pytest.approx(value)


def test_scale_converter_with_sized_length_field() -> None:
    fmt = types.Sized(length=scale(types.u8, 2), fmt=types.Bytes())

    assert encode(b"abcd", fmt) == b"\x02abcd"
    assert decode(b"\x02abcd", fmt) == b"abcd"


def test_converter_adapts_sized_length_units_and_padding() -> None:
    length_fmt = Converter(
        types.u8,
        decode_fn=lambda units: units * 4,
        encode_fn=lambda byte_length: ceil(byte_length / 4),
    )
    fmt = types.Sized(
        length=length_fmt,
        fmt=types.Bytes(size=3),
        align=4,
    )
    value = b"abc"

    encoded = encode(value, fmt)

    assert encoded == b"\x01abc\x00"
    assert decode(encoded, fmt) == value

    with pytest.raises(DecodeError):
        decode(encoded[:-1] + b"\xff", fmt)


def test_scaled_sized_bytes_round_up_and_validate_padding() -> None:
    fmt = types.Sized(
        length=scale(types.u8, 2, rounding=ceil),
        fmt=types.Bytes(size=3),
        align=2,
    )
    value = b"abc"

    encoded = encode(value, fmt)

    assert encoded == b"\x02abc\x00"
    assert decode(encoded, fmt) == value

    with pytest.raises(DecodeError):
        decode(encoded[:-1] + b"\xff", fmt)


@pytest.mark.parametrize("payload", [b"", b"ab", b"abcd", b"abcdef"])
def test_scale_converter_with_sized_length_field_roundtrips_even_lengths(payload: bytes) -> None:
    fmt = types.Sized(length=scale(types.u8, 2), fmt=types.Bytes())

    encoded = encode(payload, fmt)

    assert decode(encoded, fmt) == payload


@pytest.mark.parametrize("payload", [b"ab", b"abcd", b"abcdefgh"])
def test_scale_converter_with_sized_greedy_bytes_in_mapping_roundtrips(
    payload: bytes,
) -> None:
    fmt = {
        "payload": types.Sized(length=scale(types.u8, 2), fmt=types.Bytes()),
        "tail": types.u8,
    }
    obj = {"payload": payload, "tail": 7}

    encoded = encode(obj, fmt)

    assert encoded == bytes([len(payload) // 2]) + payload + b"\x07"
    assert decode(encoded, fmt) == obj


@pytest.mark.parametrize("payload", [b"a", b"abc", b"abcd"])
def test_word_counted_greedy_bytes_roundtrip_odd_lengths(payload: bytes) -> None:
    fmt = {
        "payload": types.Sized(
            length=scale(types.u8, 2, rounding=ceil),
            fmt={
                "byte_length": types.u16,
                "data": types.Sized(
                    length=types.Ref("byte_length"),
                    fmt=types.Bytes(),
                ),
            },
            align=2,
        ),
        "tail": types.u8,
    }
    obj = {
        "payload": {"byte_length": len(payload), "data": payload},
        "tail": 7,
    }

    encoded = encode(obj, fmt)

    block = len(payload).to_bytes(2, "big") + payload
    word_count = ceil(len(block) / 2)
    padding = b"\x00" * (len(block) % 2)
    assert encoded == bytes([word_count]) + block + padding + b"\x07"
    assert decode(encoded, fmt) == obj


def test_scaled_sized_bytes_with_padding_preserves_following_field() -> None:
    fmt = {
        "payload": types.Sized(
            length=scale(types.u8, 2, rounding=ceil),
            fmt=types.Bytes(size=3),
            align=2,
        ),
        "tail": types.u8,
    }
    obj = {"payload": b"abc", "tail": 7}

    encoded = encode(obj, fmt)

    assert encoded == b"\x02abc\x00\x07"
    assert decode(encoded, fmt) == obj


def test_scale_converter_with_sized_length_field_decodes_semantic_length_in_inspect_tree() -> None:
    fmt = types.Sized(length=scale(types.u8, 2), fmt=types.Bytes())

    value, tree = decode_inspect(b"\x02abcd", fmt)

    assert value == b"abcd"
    assert len(tree.children) == 3
    assert tree.children[0].value == 2
    assert tree.children[1].key == "--size--"
    assert tree.children[1].value == 4


def test_scale_converter_with_sized_length_field_decode_stream_leaves_trailing_bytes() -> None:
    fmt = types.Sized(length=scale(types.u8, 2), fmt=types.Bytes())
    stream = BytesIO(b"\x01abc")

    assert decode_stream(stream, fmt) == b"ab"
    assert stream.read() == b"c"
