from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from typing import TYPE_CHECKING, Any

from ..stream import decode_stream, encode_stream
from ._float import Float
from ._ref import Ref

if TYPE_CHECKING:
    from collections.abc import Callable

    from .._protocol import Context, Format, Size


type ConverterFn = Callable[[Any], Any]


def scale(
    fmt: Format | Ref,
    factor: int | float,
    *,
    int_fn: Callable[[float], int] | None = None,
) -> Converter:
    """Create a converter that scales values by a positive factor.

    Decoding multiplies the inner value by ``factor``.
    Encoding applies ``int_fn`` when provided. Otherwise, floating-point
    formats preserve fractional results and other formats round to the nearest
    integer.
    """
    if (
        not isinstance(factor, (int, float))
        or factor <= 0
        or (isinstance(factor, float) and not isfinite(factor))
    ):
        raise ValueError("scale factor must be a positive finite number")
    if int_fn is not None and not callable(int_fn):
        raise TypeError("int_fn must be callable or None")

    def _decode(raw: Any) -> Any:
        return raw * factor

    def _encode(obj: Any) -> Any:
        scaled = obj / factor
        if int_fn is not None:
            return int_fn(scaled)
        if isinstance(fmt, Float):
            return scaled
        return round(scaled)

    return Converter(fmt, decode_fn=_decode, encode_fn=_encode)


@dataclass(frozen=True, slots=True)
class Converter:
    """Adapt values encoded by an inner format.

    ``Converter`` wraps a single inner format and applies optional conversion
    functions around its encode and decode operations. This is useful when the
    wire representation is already handled by an existing fmtspec format but the
    public Python value should be a different shape.
    """

    fmt: Format | Ref
    decode_fn: ConverterFn | None = field(default=None, repr=False, compare=False)
    encode_fn: ConverterFn | None = field(default=None, repr=False, compare=False)
    size: Size = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "size",
            ... if isinstance(self.fmt, Ref) else getattr(self.fmt, "size", ...),
        )

    def _resolve_fmt(self, *, context: Context) -> Format:
        fmt = self.fmt
        if isinstance(fmt, Ref):
            fmt = fmt.resolve(context)
        return fmt

    def encode(self, stream, value: Any, *, context: Context) -> None:
        converted = self.encode_fn(value) if self.encode_fn is not None else value
        encode_stream(stream, converted, self._resolve_fmt(context=context), context=context)

    def decode(self, stream, *, context: Context) -> Any:
        value = decode_stream(stream, self._resolve_fmt(context=context), context=context)
        if self.decode_fn is not None:
            value = self.decode_fn(value)
        return value
