"""
General utility functions to assist conversion
"""

import codecs
import re
import warnings
from typing import Any, TypeGuard

from builder2ibek.types import Entity


def str_or_empty(value: Any) -> str:
    """
    value as a string, or "" for an attribute the XML does not give, where
    str(None) would write the text "None".
    """
    return "" if value is None else str(value)


def decode_escapes(value: str) -> str:
    r"""
    A string XML attribute as builder reads it, backslash escapes decoded:
    builder decodes every string argument with Python 2's string_escape, so
    the XML's \\r\\n reaches the module as \r\n. A backslash that starts no
    escape, as in \d, stays as it is, as builder left it.
    """
    try:
        with warnings.catch_warnings():
            # escape_decode warns about such a backslash, then keeps it
            warnings.simplefilter("ignore", DeprecationWarning)
            decoded = codecs.escape_decode(value.encode("latin-1"))[0]
        return decoded.decode("latin-1")
    except (UnicodeEncodeError, ValueError):
        return value


def has_value(value: Any) -> TypeGuard[Any]:
    """
    True unless value is absent (None) or an empty XML attribute (""), which
    convert.py gives the builder's value for the parameter's type.
    """
    return value is not None and value != ""


def make_bool(value: Any):
    value = str(value)
    if value.lower() in ["true", "yes", "1"]:
        result = True
    elif value.lower() in ["false", "no", "0"]:
        result = False
    else:
        raise (ValueError(f"Cannot convert {value} to a boolean"))

    return result


_JINJA_RE = re.compile(r"^\{\{(.*)\}\}$", re.S)


def is_jinja(value: Any) -> bool:
    """
    True for a Jinja expression string, as make_entity writes for a $(MACRO)
    cross-reference (e.g. "{{ X | int }}"); ibek renders it.
    """
    return isinstance(value, str) and "{{" in value


def jinja_int(value: Any) -> str:
    """
    value as an integer term for use inside a Jinja expression: a literal for
    plain values (int() raises on anything that is not an integer), or the
    body of a whole-string Jinja expression cast to int, so that
    f"{{{{ {jinja_int(v)} * 10 }}}}" scales "{{ X | int }}" (or a zero-padded
    "{{ X | string }}") numerically.
    """
    if not is_jinja(value):
        return str(int(value))
    match = _JINJA_RE.match(value.strip())
    if not match:
        raise ValueError(f"cannot do arithmetic on partly templated value {value!r}")
    return f"(({match.group(1).strip()}) | int)"


def hex_to_int(entity: Entity, prefix: str):
    """
    Loop through A-F suffixes on the prefix supplied.
    If the entity has a key with that prefix-suffix, rename it to the
    # integer equivalent
    """
    for n in range(10, 16):
        hex_key = f"{prefix}{hex(n)[2:].upper()}"
        if hex_key in entity:
            entity.rename(hex_key, f"{prefix}{n}")


hz_list = [
    "1Hz",
    "2Hz",
    "5Hz",
    "10Hz",
    "20Hz",
    "50Hz",
    "100Hz",
    "200Hz",
    "500Hz",
    "1kHz",
    "2kHz",
    "5kHz",
    "10kHz",
    "20kHz",
    "50kHz",
    "100kHz",
]


def int_to_hertz(entity: Entity, key: str):
    """
    Convert an integer key to a Hertz key
    """
    if key in entity and type(entity[key]) is int:
        hz = hz_list[entity[key]]
        entity[key] = hz
