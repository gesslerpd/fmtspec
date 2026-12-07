# Types API Reference

This page documents the public constructors and aliases exported from `fmtspec.types`.

The goal is to help you choose the right building block, not just list names. Start with the primitive section, then add boundaries, repetition, and dynamic dispatch as needed.

## Primitive Values

### `Int(byteorder, signed, size)`

General fixed-width integer type.

- `byteorder` is `"big"` or `"little"`
- `signed` controls signed or unsigned interpretation
- `size` is `1`, `2`, `4`, `8`, or `16` bytes

Aliases:

- big-endian shorthand: `u8`, `u16`, `u32`, `u64`, `u128`, `i8`, `i16`, `i32`, `i64`, `i128`
- explicit big-endian: `u8be`, `u16be`, `u32be`, `u64be`, `u128be`, `i8be`, `i16be`, `i32be`, `i64be`, `i128be`
- little-endian: `u8le`, `u16le`, `u32le`, `u64le`, `u128le`, `i8le`, `i16le`, `i32le`, `i64le`, `i128le`

```python
from fmtspec import decode, encode, types

assert encode(0x1234, types.u16) == b"\x12\x34"
assert decode(b"\x34\x12", types.u16le) == 0x1234
```

### `Enum(enum, fmt, strict=False)`

Encode and decode enum members using an integer (`Int`) or string (`Str`)
format. Encoding also accepts a valid underlying value. By default, unknown
underlying values pass through as integers or strings. Set `strict=True` to
raise the normal fmtspec encode/decode errors for unknown values. `IntFlag`
values remain valid even when they contain unnamed bits. The wrapper retains
the underlying format's size, so it composes with `sizeof`, arrays, and other
formats.

```python
from enum import IntEnum
from typing import Annotated

import msgspec

from fmtspec import decode, encode, types


class FixKind(IntEnum):
    NONE = 0
    GPS = 1


fix_fmt = types.Enum(FixKind, fmt=types.u8)
assert decode(encode(FixKind.GPS, fix_fmt), fix_fmt) is FixKind.GPS


class Report(msgspec.Struct):
    fix: Annotated[FixKind, types.u8]  # wire format inferred by derive_fmt
```

For plain `enum.Enum` classes whose values are integers or strings, use
`Enum(enum, fmt)` for direct enum conversion, or annotate the field with
the corresponding `Int` or `Str` format and let `decode(..., type=...)` use
msgspec's native enum conversion.

### `Float(byteorder, size)`

Fixed-width IEEE floating-point type.

- `size=4` gives single precision
- `size=8` gives double precision

Aliases: `f32`, `f64`, `f32be`, `f64be`, `f32le`, `f64le`

### `Bytes(size=None)`

Binary blob format.

- with `size`, it reads or writes exactly that many bytes
- without `size`, it greedily consumes the remaining stream

Alias: `bytes_`

### `Str(size=None, encoding="utf-8")`

Text format backed by encoded bytes.

- with `size`, it reads or writes exactly that many encoded bytes
- without `size`, it greedily consumes the remaining stream

Aliases: `str_`, `str_utf8`, `str_ascii`

In practice, greedy `Bytes()` and `Str()` are usually wrapped in `Sized(...)`, `TakeUntil(...)`, or an enclosing structure that already provides a boundary.

### `Converter(fmt, *, encode_fn=None, decode_fn=None)`

Wrap an inner format with Python-value conversions. `encode_fn` adapts a Python
value before it is encoded by the wrapped format; `decode_fn` adapts the decoded
value for the caller. This can scale numeric fields or construct unit-aware
values without changing the wire representation.

```python
from fmtspec import decode, encode, types

celsius = types.Converter(
    types.i16le,
    decode_fn=lambda raw: raw / 100,
    encode_fn=lambda value: round(value * 100),
)

assert decode(encode(21.5, celsius), celsius) == 21.5
```

### `scale(fmt, factor, *, rounding=None)`

For a numeric format, convert between a wire value and a scaled Python value.
Decoding multiplies by `factor`; encoding applies the inverse. The factor must
be a positive finite number.

- By default, integer wire formats round the inverse-scaled value to the
  nearest integer; floating-point wire formats preserve the fractional value.
- Pass `round`, `floor`, or another integer conversion as `rounding` to choose
  integer quantization explicitly.
For example, the default rounding quantizes degree values to the nearest `i32`:

```python
from fmtspec import types

degrees = types.scale(types.i32le, 180 / 2**31)
```

### `Literal(value, *, strict=True)`

Fixed byte sequence.

- encoding always writes `value`
- when `strict=True`, encoding rejects a non-`None` input that does not match the literal
- decoding verifies the incoming bytes and returns the literal value

### `Null()`

Zero-width format that accepts and returns `None`.

Alias: `null`

## Boundaries and Repetition

### `Sized(length, fmt, align=None, fill=b"\x00")`

Wrap another format whose byte length is determined at runtime.

`length` can be:

- an `int` for a fixed-width field
- a `Ref(...)` that resolves to a sibling length
- another type object that encodes and decodes the length header itself

Other parameters:

- `align` pads the payload to a multiple of that many bytes after the content
- `fill` is a non-empty byte pattern repeated and truncated to the padding length

This is the standard tool for length-prefixed payloads, fixed-width payload slots, and padded protocol bodies.

**TLS Client Hello Example: Cipher Suites**

TLS uses `Sized` to wrap variable-length arrays in protocol messages. The cipher
suites in a TLS Client Hello are prefixed with a 2-byte length (in bytes) followed
by an array of 2-byte cipher suite values:

```python
from fmtspec import decode, encode, types

# Cipher suites: 2-byte length prefix, then u16 values (repeated as many as fit)
cipher_suites_fmt = types.Sized(length=types.u16, fmt=types.array(types.u16))

cipher_suites = [0x1301, 0x1302, 0x1303]  # TLS 1.3 cipher suites
data = encode(cipher_suites, cipher_suites_fmt)
# Result: b"\x00\x06\x13\x01\x13\x02\x13\x03"
#         length: 6 bytes for 3 u16 values, then the suites

assert decode(data, cipher_suites_fmt) == cipher_suites
```

### `TakeUntil(fmt, terminator, max_size=None)`

Repeatedly encode or decode `fmt` values until a terminator byte sequence is reached.

Common uses include null-terminated strings and delimiter-separated byte fields.

```python
from fmtspec import decode, encode, types

line_fmt = types.TakeUntil(types.str_utf8, b"\n")
assert decode(encode("hello", line_fmt), line_fmt) == "hello"
```

### `Array(element_fmt, dims)`

Array format for one or more dimensions.

`dims` may contain:

- fixed integers
- `Ref(...)` objects that resolve lengths from sibling values
- type objects that encode or decode a length prefix

An empty dimension tuple means a greedy array that repeats until end-of-stream.

Decoded arrays are nested Python lists.

### `array(fmt, dims=())`

Convenience wrapper around `Array(...)`.

Examples:

- `types.array(types.u8, 3)` for three bytes
- `types.array(types.u8, types.u16)` for a count-prefixed array
- `types.array(types.u16, (2, 3))` for a fixed 2x3 matrix
- `types.array(types.u8)` for a greedy array

**TLS Client Hello Example: Extensions Array**

TLS Client Hello messages include a variable-length array of extensions. Each
extension is a nested mapping, and the entire array is length-prefixed with a
2-byte length field:

```python
from fmtspec import decode, encode, types

extension_fmt = {
    "type": types.u16,
    "body": types.Sized(length=types.u16, fmt=types.Bytes()),  # extension body
}

# Extensions array: 2-byte length prefix, then variable number of extension records
extensions_fmt = types.Sized(length=types.u16, fmt=types.array(extension_fmt))

extensions = [
    {"type": 0x0000, "body": b"...sni_data..."},
    {"type": 0x0010, "body": b"...alpn_data..."},
]

data = encode(extensions, extensions_fmt)
assert decode(data, extensions_fmt) == extensions
```

## Dynamic and Referential Types

### `Ref(key, parent=1)`

Resolve a sibling value from the active `Context`.

- `key` is the sibling field name
- `parent=1` means the current parent mapping

`Ref(...)` connects array lengths, `Sized(...)`, and dispatch formats.
It only resolves a value; use `Switch(...)` when that value selects a format.

When the referenced field uses different units, scale that field so the
referenced value matches the byte length `Sized` expects:

Scale the field itself to expose the byte length in Python:

```python
from fmtspec import decode, encode, types

fmt = {
    "byte_length": types.scale(types.u8, 2),
    "data": types.Sized(length=types.Ref("byte_length"), fmt=types.Bytes()),
}

packet = encode({"byte_length": 4, "data": b"data"}, fmt)
assert packet == b"\x02data"
assert decode(packet, fmt) == {"byte_length": 4, "data": b"data"}
```

### `Switch(key, cases, default=None)`

Choose a branch format based on a sibling value.

Use this when an earlier field determines the layout of the current field.
`Ref` provides the selector, while `Switch` declares the value-to-format mapping
explicitly for both encoding and decoding.

```python
from fmtspec import decode, encode, types

fmt = {
    "kind": types.u8,
    "body": types.Switch(types.Ref("kind"), {1: types.u16}, default=types.bytes_),
}

assert decode(encode({"kind": 1, "body": 5}, fmt), fmt)["body"] == 5
```

Practical note: `Switch(...)` works best when the selected branch is already bounded by the surrounding format or is naturally the trailing part of a structure.

**TLS Client Hello Example: Extension Dispatch**

TLS extensions use a type tag to select how to parse the extension body. Different
extension types (SNI, ALPN, etc.) have entirely different payload structures.
`Switch` with `Ref` enables this dynamic dispatch:

```python
from fmtspec import decode, encode, types

# SNI extension: array of {name_type: u8, host_name: length-prefixed bytes}
sni_fmt = types.Sized(
    length=types.u16,
    fmt=types.array(
        {
            "name_type": types.u8,
            "host_name": types.Sized(length=types.u16, fmt=types.Bytes()),
        }
    ),
)

# ALPN extension: array of {protocol_name: length-prefixed bytes}
alpn_fmt = types.Sized(
    length=types.u16, fmt=types.array(types.Sized(length=types.u8, fmt=types.Bytes()))
)

EXT_SNI = 0x0000
EXT_ALPN = 0x0010

# Extension with type-driven dispatch
extension_fmt = {
    "type": types.u16,
    "body": types.Sized(
        length=types.u16,
        fmt=types.Switch(
            key=types.Ref("type"),  # backward reference to the type field
            cases={
                EXT_SNI: sni_fmt,
                EXT_ALPN: alpn_fmt,
            },
            default=types.bytes_,  # unknown extensions return raw bytes
        ),
    ),
}

# Encode an SNI extension
sni_extension = {
    "type": EXT_SNI,
    "body": [{"name_type": 0, "host_name": b"example.com"}],
}
data = encode(sni_extension, extension_fmt)

# Decode automatically dispatches to the SNI format based on the type field
result = decode(data, extension_fmt)
assert result["body"] == [{"name_type": 0, "host_name": b"example.com"}]
```

### `TaggedUnion(tag, fmt_map=...)`

Tagged union helper for tagged `msgspec.Struct` branches.

Important constraints:

- branches in `fmt_map` must be tagged `msgspec.Struct` classes
- `tag` may be a type that reads and writes the tag, or a plain `Ref(...)` to a sibling tag field
- decode returns the selected struct instance, not a raw dictionary
- when `tag` is a `Ref(...)`, fmtspec can auto-populate the sibling tag field during encoding when the branch provides it

The tag reference must remain plain because auto-populating a scaled reference
would require an inverse conversion to recover the sibling's wire value.

Use `TaggedUnion(...)` when you want strongly typed tagged payloads instead of raw `Switch(...)` branches.

### `Optional(fmt)`

Optional trailing-value wrapper.

- encoding omits the wrapped value when the Python value is `None`
- decoding returns `None` only when the wrapped format would hit end-of-stream

This is intentionally narrow. It is mainly for trailing fields that may or may not be present at the end of a record.

### `Lazy(get_format)`

Defer format construction until encode or decode time.

Use this for recursive formats or when the format graph cannot be constructed eagerly.

```python
from fmtspec import types

node_fmt = None
node_ref = types.Lazy(lambda: node_fmt)

node_fmt = {
    "value": types.u8,
    "children": types.Sized(length=types.u8, fmt=types.array(node_ref)),
}
```

## Bit Packing

### `Bitfield(bits, offset=0, align=None)`

Describe one packed bit range inside a larger integer value.

- `bits` must be positive
- `offset` counts from the least-significant bit
- `align` can force the bitfield or auto-placement group into a `1`, `2`, `4`, or `8` byte bucket

Wrap a bitfield in `Enum` to encode and decode enum values:

```python
from enum import IntEnum

from fmtspec import types


class Permission(IntEnum):
    NONE = 0
    READ = 1
    WRITE = 2


flags = types.Bitfields(
    {
        "permission": types.Enum(Permission, fmt=types.Bitfield(bits=3)),
        "enabled": types.Bitfield(bits=1),
    },
    size=1,
)
```

When `bits == 1`, an unwrapped bitfield decodes to `bool`.

### `Bitfields(fields, size=None)`

Pack multiple named bitfield definitions into one integer-backed value. Entries may
be plain `Bitfield(...)` definitions or `Enum(...)` wrappers around a bitfield.

- `size` may be omitted to infer the smallest supported container width
- the result encodes and decodes dictionaries keyed by field name

```python
from fmtspec import decode, encode, types

flags = types.Bitfields(
    size=1,
    fields={
        "opcode": types.Bitfield(bits=4),
        "fin": types.Bitfield(bits=1, offset=7),
    },
)

decoded = decode(encode({"opcode": 2, "fin": True}, flags), flags)
assert decoded == {"opcode": 2, "fin": True}
```

## Choosing the Right Tool

- Use `Int`, `Float`, `Bytes`, and `Str` for primitive values.
- Use `Sized`, `TakeUntil`, and `Literal` to express boundaries.
- Use `Array` when the wire format repeats a value or tuple shape.
- Use `Ref`, `Switch`, and `TaggedUnion` when one field controls another.
- Use `Optional` only for trailing EOF-based optional values.
- Use `Bitfield` and `Bitfields` when multiple values share one integer.
- Use `Lazy` when the format graph is recursive.