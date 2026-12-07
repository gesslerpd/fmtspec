"""Reference helper for resolving sibling/context values."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .._protocol import Context


@dataclass(frozen=True, slots=True)
class Ref:
    """Typed reference to a sibling value in the current serialization context.

    A ``Ref`` deliberately resolves only a value. Keeping format selection in
    ``Switch`` lets references remain plain inputs to lengths, dimensions, and
    offsets.

    Attributes:
        key: Sibling field name to lookup on the target parent mapping.
        parent: How many levels up to look (1 => context.parents[-1]).
    """

    key: str
    _: KW_ONLY
    parent: int = 1

    def resolve(self, context: Context) -> Any:
        """Resolve this reference against the given `Context`.

        Raises KeyError when the key is missing.
        """
        # determine parent mapping
        try:
            target = context.parents[-self.parent]
        except IndexError:
            raise KeyError(f"Invalid parent level {self.parent}")

        return target[self.key]
