import inspect
import io
import ipaddress
from collections.abc import Buffer, Iterable, Iterator, Mapping
from copy import copy
from io import BytesIO
from types import NoneType
from typing import Any, BinaryIO, Literal, assert_never, get_type_hints, overload

import msgspec

from ._exceptions import DecodeError, EncodeError, ExcessDecodeError, TypeConversionError
from ._protocol import Context, Format, InspectNode
from ._stream import (
    _decode_stream,
    _encode_stream,
)
from ._utils import derive_fmt, sizeof


class FrozenDict(dict):
    def __hash__(self) -> int:
        return hash(tuple(sorted(self.items())))

    # for roundtrip eq checks
    def __eq__(self, other) -> bool:
        if isinstance(other, Mapping):
            return dict.__eq__(self, other)
        # tuples should also compare equal if they have the same items
        try:
            return dict.__eq__(self, dict(other))
        except (TypeError, ValueError):
            return NotImplemented


# types for msgspec to preserve during to_builtin / convert calls
# FUTURE: allow disabling to_builtins call so advanced users can call themselves?
BUILTIN_TYPES = (
    # disable base64 conversion for bytes-like types
    bytes,
    bytearray,
    memoryview,
    # ... add more as needed
)

# Types that should be completely preserved (not converted to dicts by msgspec)
# These are types with custom encode methods that handle their own serialization
PRESERVED_TYPES: set[type] = set()


def register_builtin_type(cls: type) -> None:
    """Register a type to be preserved during to_builtins conversion.

    Types registered here won't be converted to dicts by msgspec.to_builtins.
    This is useful for custom types that implement their own encode/decode methods.

    Note: This only affects _to_builtins, not _convert. These types are preserved
    during encoding but should be handled by their own encode methods.
    """
    if cls not in PRESERVED_TYPES:
        PRESERVED_TYPES.add(cls)


INT_CONVERTIBLE_TYPES = (
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
)

_INIT_SUPPORTED_PARAM_KINDS = {
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
    inspect.Parameter.KEYWORD_ONLY,
}


def _normalize_inspect_tree(children: Iterable[InspectNode], parent_offset: int) -> None:
    """Recursively normalize inspect tree.

    - fix offsets for children that came from sub-streams
    - shift children to be contiguous with preceding siblings
    - convert all bytearrays to bytes

    """
    next_offset = parent_offset
    for child in children:
        if isinstance(child.value, bytearray):
            child.value = bytes(child.value)
        if child.offset < next_offset:
            shift = next_offset - child.offset
            child.offset = next_offset
            if child.children:
                _shift_children(child.children, shift)
        next_offset = child.offset + child.size
        if child.children:
            _normalize_inspect_tree(child.children, child.offset)


def _shift_children(children: Iterable[InspectNode], shift: int) -> None:
    """Shift offsets of all nodes in a list by a fixed amount."""
    for node in children:
        node.offset += shift
        if node.children:
            _shift_children(node.children, shift)


def _create_new_instance[T](cls: type[T], data: dict[str, Any]) -> T:
    instance = cls.__new__(cls)

    # copy input so we can pop keys used for __init__
    remaining = dict(data)

    sig = inspect.signature(cls)
    # collect parameter names excluding 'self' and var-args
    init_param_names = [
        name
        for name, param in sig.parameters.items()
        if name != "self" and param.kind in _INIT_SUPPORTED_PARAM_KINDS
    ]
    init_kwargs: dict[str, Any] = {}
    for name in init_param_names:
        if name in remaining:
            init_kwargs[name] = remaining.pop(name)

    # Call __init__ with the subset of provided data
    if init_kwargs:
        cls.__init__(instance, **init_kwargs)
    else:
        # If no kwargs matched, still attempt a no-arg __init__
        cls.__init__(instance)

    # Set any leftover items as attributes (handles renamed/mismatched names)
    for key, value in remaining.items():
        object.__setattr__(instance, key, value)

    return instance


def _msgspec_encode_hook(obj: Any) -> Any:
    if hasattr(obj, "to_builtins") and callable(obj.to_builtins):
        obj = obj.to_builtins()
    elif hasattr(obj, "__int__") and callable(obj.__int__):
        # generically support types convertable to int? use INT_CONVERTIBLE_TYPES?
        # if isinstance(obj, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        obj = int(obj)
    else:
        raise TypeError(f"Unsupported type for encoding hook: {type(obj)} ({obj})")
    return obj


def _msgspec_decode_hook(cls: type, obj: Any) -> Any:
    if hasattr(cls, "from_builtins") and callable(cls.from_builtins):
        obj = cls.from_builtins(obj)
    elif hasattr(cls, "__int__") and callable(cls.__int__) and isinstance(obj, int):
        # generically support types constructible from int? use INT_CONVERTIBLE_TYPES?
        # if issubclass(cls, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        obj = cls(obj)
    else:
        raise TypeError(f"Unsupported type for decoding hook: {cls} ({obj})")
    return obj


# def _preserve_types(obj: Any) -> Any:
#     """Recursively preserve registered types in collections.

#     This function walks through lists/tuples and replaces items that would
#     otherwise be converted to dicts by msgspec.to_builtins.
#     """
#     if not PRESERVED_TYPES:
#         return obj

#     preserved_tuple = tuple(PRESERVED_TYPES)

#     if isinstance(obj, preserved_tuple):
#         # Already a preserved type, return as-is
#         return obj
#     elif isinstance(obj, list):
#         # Check if any items are preserved types
#         result = []
#         for item in obj:
#             if isinstance(item, preserved_tuple):
#                 result.append(item)
#             else:
#                 result.append(_preserve_types(item))
#         return result
#     elif isinstance(obj, tuple):
#         return tuple(_preserve_types(item) for item in obj)
#     elif isinstance(obj, dict):
#         return {k: _preserve_types(v) for k, v in obj.items()}
#     return obj

PRIMITIVE_TYPES = (*BUILTIN_TYPES, int, str, float, bool, NoneType)


def is_all_primitive(obj: Any) -> bool:
    if isinstance(obj, dict):
        return all(is_all_primitive(k) and is_all_primitive(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return all(is_all_primitive(v) for v in obj)

    return isinstance(obj, PRIMITIVE_TYPES)


def _to_builtins(obj: Any, recursive: bool) -> Any:
    # First, extract any preserved types from collections
    # These will be kept as-is while the rest is converted
    # preserved_items: list[tuple[list[int], Any]] = []

    # def extract_preserved(o: Any, path: list[int]) -> Any:
    #     """Extract preserved types from nested structure, replacing with placeholders."""
    #     if not PRESERVED_TYPES:
    #         return o

    #     preserved_tuple = tuple(PRESERVED_TYPES)

    #     if isinstance(o, preserved_tuple):
    #         # Mark this position for later restoration
    #         preserved_items.append((list(path), o))
    #         # Return a placeholder dict that won't cause issues
    #         return {"__preserved_index__": len(preserved_items) - 1}
    #     elif isinstance(o, list):
    #         return [extract_preserved(item, [*path, i]) for i, item in enumerate(o)]
    #     elif isinstance(o, tuple):
    #         return tuple(extract_preserved(item, [*path, i]) for i, item in enumerate(o))
    #     elif isinstance(o, dict):
    #         return {k: extract_preserved(v, path) for k, v in o.items()}
    #     return o

    # def restore_preserved(o: Any) -> Any:
    #     """Restore preserved types from placeholders."""
    #     if isinstance(o, dict) and "__preserved_index__" in o:
    #         idx = o["__preserved_index__"]
    #         return preserved_items[idx][1]
    #     elif isinstance(o, list):
    #         return [restore_preserved(item) for item in o]
    #     elif isinstance(o, tuple):
    #         return tuple(restore_preserved(item) for item in o)
    #     elif isinstance(o, dict):
    #         return {k: restore_preserved(v) for k, v in o.items()}
    #     return o

    # # Extract preserved types before conversion
    # obj_with_placeholders = extract_preserved(obj, [])

    result = obj
    try:
        result = msgspec.to_builtins(
            obj,
            builtin_types=BUILTIN_TYPES,
            enc_hook=None if recursive else _msgspec_encode_hook,
        )
        # Restore preserved types after conversion
        # return restore_preserved(result)
    except TypeError:
        # fallback for unsupported types that already consist of all primitives
        if is_all_primitive(obj):
            return obj
        if not recursive:
            raise
        types = get_type_hints(type(obj))
        if types:
            result = {key: _to_builtins(getattr(obj, key), recursive=recursive) for key in types}
    return result


def _convert[T](obj: Any, type_cls: type[T], recursive: bool) -> T:
    try:
        return msgspec.convert(
            obj,
            type_cls,
            from_attributes=True,  # allow conversion from Type objects that return dataclasses
            dec_hook=None if recursive else _msgspec_decode_hook,
            builtin_types=BUILTIN_TYPES,
        )
    except msgspec.DecodeError:
        if not recursive:
            raise
        # handle (fmt, type) pairs that have mismatched types?
        # `strict=False` doesn't work, fallback to manual construction
        if isinstance(obj, Mapping):
            result = {}
            for k, y in obj.items():
                hints = get_type_hints(type_cls)
                result[k] = _convert(y, hints[k], recursive=recursive)
            return _create_new_instance(type_cls, result)
    return obj


class WriteStreamWrapper(BinaryIO):
    """Compatibility wrapper for non-seekable streams."""

    __slots__ = ("_offset", "_stream")

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._offset = 0

    def write(self, data: Buffer) -> int:
        n = self._stream.write(data)
        self._offset += n
        return n

    def tell(self) -> int:
        return self._offset


class ReadStreamWrapper(BinaryIO):
    """Compatibility wrapper for non-seekable streams."""

    __slots__ = ("_offset", "_stream")

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._offset = 0

    def read(self, size: int = -1) -> bytes:
        data = self._stream.read(size)
        self._offset += len(data)
        return data

    def tell(self) -> int:
        return self._offset


@overload
def _encode_stream_impl(
    stream: BinaryIO, obj: Any, fmt: Format | None, *, inspect: Literal[False] = False
) -> None: ...


@overload
def _encode_stream_impl(
    stream: BinaryIO, obj: Any, fmt: Format | None, *, inspect: Literal[True]
) -> InspectNode: ...


def _encode_stream_impl(
    stream: BinaryIO, obj: Any, fmt: Format | None = None, *, inspect: bool = False
) -> InspectNode | None:
    # Convert iterators to lists first since msgspec.to_builtins doesn't support them
    if isinstance(obj, Iterator):
        obj = tuple(obj)

    if fmt is None:
        fmt = derive_fmt(type(obj))
    # FUTURE: reenable generic Annotated formats?
    # else:
    #     fmt = _normalize_format(fmt)

    # FUTURE: preprocess unsupported types with msgspec.convert(from_attributes=True)?

    # perf: only recursively convert once as pre-process operation
    # FUTURE: enable recursive to support standard classes?
    obj = _to_builtins(obj, recursive=False)

    if not stream.seekable():
        stream = WriteStreamWrapper(stream)

    start_offset = stream.tell()
    ctx = Context(inspect=inspect, start_offset=start_offset)

    try:
        # specify key=None for root node
        tree = _encode_stream(stream, obj, fmt, context=ctx, key=None)
    except EncodeError as e:  # pragma: no cover
        assert_never(e)  # type: ignore
        raise
    except Exception as e:
        parents = ctx.parents
        raise EncodeError(
            message=repr(e),
            obj=obj,
            stream=stream,
            fmt=ctx.fmt,
            context=parents[1] if len(parents) > 1 else parents[0],
            local_context=parents[-1],
            cause=e,
            path=tuple(ctx.path),
            inspect_node=ctx.inspect_node,
            start_offset=start_offset,
            offset=stream.tell(),
        ) from e

    if tree:
        # FUTURE: do this for exceptions inspect_node too?
        _normalize_inspect_tree(tree.children, tree.offset)

    return tree


def encode_stream(stream: BinaryIO, obj: Any, fmt: Format | None = None) -> None:
    """Encode a value directly into stream.

    If ``fmt`` is omitted, fmtspec attempts to derive it from ``obj``.

    Example:
        >>> from io import BytesIO
        >>> from fmtspec import encode_stream, types
        >>> stream = BytesIO()
        >>> encode_stream(stream, 7, types.u16)
        >>> stream.getvalue()
        b'\x00\x07'
    """
    _encode_stream_impl(stream, obj, fmt, inspect=False)


@overload
def _decode_stream_impl[T](
    stream: BinaryIO, fmt: Format | None = None, *, type: type[T], inspect: Literal[False] = False
) -> tuple[T, None]: ...


@overload
def _decode_stream_impl(
    stream: BinaryIO,
    fmt: Format | None = None,
    *,
    type: None = None,
    inspect: Literal[False] = False,
) -> tuple[Any, None]: ...


@overload
def _decode_stream_impl[T](
    stream: BinaryIO, fmt: Format | None = None, *, type: type[T], inspect: Literal[True]
) -> tuple[T, InspectNode]: ...


@overload
def _decode_stream_impl(
    stream: BinaryIO, fmt: Format | None = None, *, type: None = None, inspect: Literal[True]
) -> tuple[Any, InspectNode]: ...


def _decode_stream_impl[T](  # noqa: PLR0912
    stream: BinaryIO,
    fmt: Format | None = None,
    *,
    type: type[T] | None = None,  # noqa: A002
    inspect: bool = False,
) -> tuple[T, InspectNode | None] | tuple[Any, InspectNode | None]:
    # derive format from the provided type when not given
    if fmt is None:
        if type is None:
            raise ValueError("Either fmt or type must be provided for decoding.")
        fmt = derive_fmt(type)

    # FUTURE: reenable generic Annotated formats?
    # else:
    #     fmt = _normalize_format(fmt)

    if not stream.seekable():
        stream = ReadStreamWrapper(stream)

    start_offset = stream.tell()
    ctx = Context(inspect=inspect, start_offset=start_offset)

    try:
        # specify key=None for root node
        result, tree = _decode_stream(stream, fmt, context=ctx, key=None)
    except DecodeError as e:  # pragma: no cover
        assert_never(e)  # type: ignore
        raise
    except Exception as e:
        parents = ctx.parents
        local_context = parents[-1]
        obj = None
        # FUTURE: set to None and add deferred conversion attempt as method on DecodeError?
        if type is not None:
            try:
                obj = _convert(local_context, type, recursive=False)
            except msgspec.DecodeError:
                pass
        # Stitch partially-decoded tree: link consecutive dict parents
        # via the string path keys so context gives the full partial result.
        path = ctx.path
        if len(parents) > 2:  # noqa: PLR2004
            pi = 0  # path index
            for i in range(1, len(parents) - 1):
                # advance past non-string (list index) path segments
                while pi < len(path) and not isinstance(path[pi], str):
                    pi += 1
                if pi < len(path) and isinstance(parents[i], dict):
                    parents[i][path[pi]] = parents[i + 1]
                    pi += 1
                else:
                    break
        raise DecodeError(
            message=repr(e),
            obj=obj,
            stream=stream,
            fmt=ctx.fmt,
            context=parents[1] if len(parents) > 1 else parents[0],
            local_context=local_context,
            cause=e,
            path=tuple(path),
            inspect_node=ctx.inspect_node,
            start_offset=start_offset,
            offset=stream.tell(),
        ) from e
    # perf: only recursively convert once as post-process operation
    if type is not None:
        # FUTURE: enable recursive to support standard classes?
        try:
            result = _convert(result, type, recursive=False)
        except msgspec.DecodeError as e:
            raise TypeConversionError(
                message=f"Decoded object does not conform to expected type {type}: {e}",
                obj=result,
                type=type,
                fmt=fmt,
                cause=e,
                inspect_node=ctx.inspect_node,
            ) from e
    if tree:
        # FUTURE: do this for exceptions inspect_node too?
        _normalize_inspect_tree(tree.children, tree.offset)

    return result, tree


@overload
def decode_stream[T](stream: BinaryIO, fmt: Format | None = None, *, type: type[T]) -> T: ...


@overload
def decode_stream(stream: BinaryIO, fmt: Format | None = None, *, type: None = None) -> Any: ...


def decode_stream[T](
    stream: BinaryIO,
    fmt: Format | None = None,
    *,
    type: type[T] | None = None,  # noqa: A002
) -> T | Any:
    """Decode a value directly from stream.

    If ``fmt`` is omitted, ``type`` must be provided so fmtspec can derive
    the format before decoding.

    The stream is left positioned immediately after the decoded data. Trailing
    bytes are not an error — call ``stream.read()`` to access any remainder.

    Example:
        >>> from io import BytesIO
        >>> from fmtspec import decode_stream, types
        >>> decode_stream(BytesIO(b'\x00\x07'), types.u16)
        7
    """
    return _decode_stream_impl(stream, fmt, type=type)[0]


def encode(obj: Any, fmt: Format | None = None) -> bytes:
    """Encode a value into bytes.

    Example:
        >>> from fmtspec import encode, types
        >>> encode(7, types.u16)
        b'\x00\x07'
    """
    stream = BytesIO()
    encode_stream(stream, obj, fmt=fmt)
    return stream.getvalue()


@overload
def decode[T](data: Buffer, fmt: Format | None = None, *, type: type[T]) -> T: ...


@overload
def decode(data: Buffer, fmt: Format | None = None, *, type: None = None) -> Any: ...


def decode[T](data: Buffer, fmt: Format | None = None, *, type: type[T] | None = None) -> T | Any:  # noqa: A002
    """Decode a value from bytes.

    Raises ``ExcessDecodeError`` if trailing bytes remain after a successful
    decode. Use ``decode_stream`` when partial consumption is intended.

    Example:
        >>> from fmtspec import decode, types
        >>> decode(b'\x00\x07', types.u16)
        7
    """
    # do this here for greedy field preprocessing
    if fmt is None:
        if type is None:
            raise ValueError("Either fmt or type must be provided for decoding.")
        fmt = derive_fmt(type)

    # FUTURE: infer bounds for a single greedy field when surrounding fields have fixed sizes.
    # if isinstance(fmt, Mapping):
    #     fmt = _preprocess_greedy_fmt(data, fmt)
    stream = BytesIO(data)
    result = decode_stream(stream, fmt=fmt, type=type)
    cur = stream.tell()
    end = stream.seek(0, io.SEEK_END)
    stream.seek(cur)
    remaining = end - cur
    if remaining:
        raise ExcessDecodeError(
            obj=result,
            stream=stream,
            fmt=fmt,
            inspect_node=None,
            remaining=remaining,
            start_offset=0,
            offset=cur,
        )
    return result


# FUTURE: Re-enable from decode() when the supported greedy-field cases are defined.
def _preprocess_greedy_fmt(data, fmt):
    greedy_fmt_key = None
    pre_size = 0
    post_size = 0

    for key, field_fmt in fmt.items():
        size = sizeof(field_fmt)

        if isinstance(size, int):
            if greedy_fmt_key is None:
                pre_size += size
            else:
                post_size += size
        elif size is None:
            # FUTURE: both greedy / dynamic formats can be wrapped in Sized to limit their size?
            if greedy_fmt_key is not None:
                # clear so we know there's multiple greedy fields
                greedy_fmt_key = None
                break
            greedy_fmt_key = key
        else:
            # for now, give up if there's a dynamic size format
            # dynamic size - cannot preprocess
            greedy_fmt_key = None
            break

    if greedy_fmt_key is not None:
        from .types import Sized  # noqa: PLC0415

        fmt = copy(fmt)
        fixed_size = len(data) - pre_size - post_size
        if fixed_size < 0:
            raise ValueError("Data is smaller than expected fixed-size fields")
        fmt[greedy_fmt_key] = Sized(fixed_size, fmt[greedy_fmt_key])
    return fmt
