from __future__ import annotations

from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass, field
from math import isfinite
from typing import TYPE_CHECKING, Any, BinaryIO

from ..stream import decode_stream, encode_stream
from ._float import Float
from ._ref import Ref

if TYPE_CHECKING:
    from .._protocol import Context, Format, Size


type ConverterFn = Callable[[Any], Any]


def scale(
    fmt: Format | Ref,
    factor: float,
    *,
    rounding: Callable[[float], int] | None = None,
) -> Converter:
    """Scale a numeric format by a positive factor.

    Decoding multiplies the inner value by ``factor`` and encoding applies the
    inverse.
    """
    if (
        not isinstance(factor, (int, float))
        or factor <= 0
        or (isinstance(factor, float) and not isfinite(factor))
    ):
        raise ValueError("scale factor must be a positive finite number")
    if rounding is not None and not callable(rounding):
        raise TypeError("rounding must be callable or None")
    if rounding is None and not isinstance(fmt, Float):
        rounding = round

    def decode_fn(raw: Any) -> Any:
        return raw * factor

    def encode_fn(value: Any) -> Any:
        scaled = value / factor
        return rounding(scaled) if rounding is not None else scaled

    return Converter(fmt, encode_fn=encode_fn, decode_fn=decode_fn)


@dataclass(frozen=True, slots=True)
class Converter:
    """Convert between Python values and a wrapped format.

    ``encode_fn`` adapts a value before it reaches the wrapped format;
    ``decode_fn`` adapts the decoded value for the caller.
    """

    fmt: Format | Ref
    _: KW_ONLY
    encode_fn: ConverterFn | None = field(default=None, repr=False, compare=False)
    decode_fn: ConverterFn | None = field(default=None, repr=False, compare=False)

    # post-init public
    size: Size = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "size",
            ... if isinstance(self.fmt, Ref) else getattr(self.fmt, "size"),
        )

    def _resolve_fmt(self, *, context: Context) -> Format:
        fmt = self.fmt
        if isinstance(fmt, Ref):
            fmt = fmt.resolve(context)
        return fmt

    def encode(self, stream: BinaryIO, value: Any, *, context: Context) -> None:
        enc_value = self.encode_fn(value) if self.encode_fn is not None else value
        encode_stream(stream, enc_value, self._resolve_fmt(context=context), context=context)

    def decode(self, stream: BinaryIO, *, context: Context) -> Any:
        value = decode_stream(stream, self._resolve_fmt(context=context), context=context)
        return self.decode_fn(value) if self.decode_fn is not None else value
