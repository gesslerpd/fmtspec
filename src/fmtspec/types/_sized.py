"""Sized type for context-driven dynamic sizing (simplified)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import KW_ONLY, dataclass, field
from io import BytesIO
from typing import TYPE_CHECKING, Any, BinaryIO

from ..stream import decode_stream, encode_stream, read_exactly, write_all
from ._ref import Ref

if TYPE_CHECKING:
    from types import EllipsisType

    from .._protocol import Context, Format, Type


@dataclass(frozen=True, slots=True)
class Sized:
    """Wrap an inner format whose byte length is determined at runtime.

    `length` may be:
    - an `int`: fixed-size (pad to that size with `fill`)
    - a `Ref`: read a sibling value from `context` (no length header written)
    - a format/type: encode/decode the length using that format

    Example:
        >>> from fmtspec import decode, encode, types
        >>> fmt = types.Sized(length=types.u8, fmt=types.Bytes())
        >>> decode(encode(b"abc", fmt), fmt)
        b'abc'
    """

    # FUTURE: Consider a Sized-local factor for Ref lengths to preserve the
    # wire-unit count in the Python model; encode and decode must agree.
    length: int | Type | Ref
    fmt: Format
    _: KW_ONLY
    align: int | None = None
    fill: bytes = b"\x00"
    inline: bool = False

    # post-init public
    size: int | EllipsisType = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.align is not None and (
            not isinstance(self.align, int) or isinstance(self.align, bool) or self.align <= 0
        ):
            raise ValueError("align must be a positive integer")
        if isinstance(self.length, int) and self.align is not None:
            raise ValueError("align is not allowed with fixed int length")
        if not isinstance(self.fill, bytes) or not self.fill:
            raise ValueError("fill must be non-empty bytes")
        if self.inline and not isinstance(self.fmt, Mapping):
            raise ValueError("inline=True requires fmt to be a Mapping")

        object.__setattr__(self, "size", self.length if isinstance(self.length, int) else ...)

    def _pad_len(self, length: int) -> int:
        if self.align is None:
            return 0
        return (self.align - (length % self.align)) % self.align

    def _padding(self, pad_len: int) -> bytes:
        repeats = (pad_len + len(self.fill) - 1) // len(self.fill)
        return (self.fill * repeats)[:pad_len]

    def _check_padding(self, padding: bytes | bytearray, pad_len: int) -> None:
        if len(padding) != pad_len or padding != self._padding(pad_len):
            raise ValueError("Invalid or missing padding bytes after sized field")

    def encode(self, stream: BinaryIO, value: Any, *, context: Context) -> None:
        buf = BytesIO()
        encode_stream(buf, value, self.fmt, context=context)
        encoded = buf.getvalue()
        length = len(encoded)

        if isinstance(self.length, Ref):
            expected = self.length.resolve(context)
            if length != expected:
                raise ValueError(
                    f"Encoded length {length} does not match expected length {expected} from key {self.length!r}"
                )
        elif isinstance(self.length, int):
            if length > self.length:
                raise ValueError(f"Encoded length {length} exceeds fixed size {self.length}")
        else:
            start = stream.tell()
            self.length.encode(stream, length, context=context)
            context.inspect_leaf(
                stream,
                "--size--",
                self.length,
                length,
                start,
                prepend=True,
            )

        write_all(stream, encoded)
        pad = self.length - length if isinstance(self.length, int) else self._pad_len(length)
        if pad:
            write_all(stream, self._padding(pad))

    def decode(self, stream: BinaryIO, *, context: Context) -> Any:
        if isinstance(self.length, Ref):
            length = self.length.resolve(context)
            data = read_exactly(stream, length)
            pad_len = self._pad_len(length)
        elif isinstance(self.length, int):
            length = self.length
            data = read_exactly(stream, length)
            pad_len = 0
        else:
            start = stream.tell()
            length = self.length.decode(stream, context=context)
            context.inspect_leaf(stream, "--size--", self.length, length, start)
            data = read_exactly(stream, length)
            pad_len = self._pad_len(length)

        if pad_len:
            self._check_padding(read_exactly(stream, pad_len), pad_len)

        inner_stream = BytesIO(data)
        value = decode_stream(inner_stream, self.fmt, context=context)
        remaining = inner_stream.read()
        if remaining:
            if isinstance(self.length, int):
                self._check_padding(remaining, len(remaining))
            elif isinstance(self.length, Ref) or self.align is None:
                raise ValueError(f"Inner format left {len(remaining)} unused bytes")
            else:
                self._check_padding(remaining, self._pad_len(len(data) - len(remaining)))
        return value
