"""Enum type backed by an integer, string, or bitfield format."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass, field
from enum import Enum as PyEnum
from enum import EnumType
from typing import TYPE_CHECKING, Any, BinaryIO, cast

from ..stream import decode_stream, encode_stream
from ._bitfield import Bitfield
from ._int import Int
from ._str import Str

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .._protocol import Context


@dataclass(frozen=True, slots=True)
class Enum[T: Int | Str | Bitfield]:
    """Encode enum members using an integer, string, or bitfield format.

    Unknown underlying values pass through unchanged by default.
    """

    enum: EnumType
    fmt: T
    _: KW_ONLY
    strict: bool = False

    # post-init public
    size: int | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.enum, EnumType):
            raise TypeError("enum must be an Enum class")
        if not isinstance(self.fmt, (Int, Str, Bitfield)):
            raise TypeError("fmt must be an Int, Str, or Bitfield format")
        if not isinstance(self.strict, bool):
            raise TypeError("strict must be a bool")
        # FUTURE: Consider type-dependent defaults by making strict optional:
        # if self.strict is None:
        #     object.__setattr__(
        #         self, "strict", not issubclass(self.enum, (int, str))
        #     )
        members = cast("Iterable[PyEnum]", self.enum.__members__.values())
        if isinstance(self.fmt, (Int, Bitfield)):
            if any(
                isinstance(member.value, bool) or not isinstance(member.value, int)
                for member in members
            ):
                raise TypeError("Enum members must have integer values for this format")
        elif any(not isinstance(member.value, str) for member in members):
            raise TypeError("Enum members must have string values for this format")

        object.__setattr__(self, "size", self.fmt.size)

    def _encode_value(self, value: object) -> object:
        try:
            member = cast("PyEnum", self.enum(value))
            return member.value
        except (TypeError, ValueError) as exc:
            if self.strict:
                raise ValueError(f"Invalid enum value {value!r} for {self.enum.__name__}") from exc
            return value

    def _decode_value(self, value: int | str) -> PyEnum | int | str:
        # Don't gate construction on membership; unnamed IntFlag bits are valid.
        try:
            return cast("PyEnum", self.enum(value))
        except (TypeError, ValueError) as exc:
            if not self.strict:
                return value
            raise ValueError(f"Invalid enum value {value!r} for {self.enum.__name__}") from exc

    def encode(self, stream: BinaryIO, value: Any, *, context: Context) -> None:
        encode_stream(stream, self._encode_value(value), self.fmt, context=context)

    def decode(self, stream: BinaryIO, *, context: Context) -> PyEnum | int | str:
        return self._decode_value(decode_stream(stream, self.fmt, context=context))
