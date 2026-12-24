"""RAR files for tests, without the ``rar`` tool (shareware, not on every test machine):

* ``write_rar`` builds a RAR 5 archive of stored (uncompressed) files and symbolic links by hand. Format:
  https://www.rarlab.com/technote.htm. Every header is a CRC-32, its size, a type, flags and fields; the numbers are
  "vint", 7 bits a byte, the low ones first, the high bit set on all but the last byte.
* ``SOLID`` is a ready-made solid archive (``rar a -s -ep -ts- -ma5``): four pages packed as one stream, which a hand
  cannot store. ``SOLID_PAGES`` is what it holds.
"""

import base64
import zlib
from pathlib import Path

SOLID_PAGES = {f"{i:03d}.jpg": f"page {i}\n".encode() * (400 + i) for i in range(1, 5)}
SOLID = base64.b64decode(
    "UmFyIRoHAQAJ78hvCwEFBwQGAQGAgIAAtXrJtxkCAqUABPcVtIMCwIzKlIAbAQcwMDEuanBnwroiU1RD+EAiPiKqFvBQ0G+0uv8mDxLfHAxfxMwefutbQ5"
    "w8wIz1OQcZAgKIAAT+FbSDAr05znnAGwEHMDAyLmpwZ0QbBZcTuw+wCXXlTRkCAogABIUWtIMCAPofcMAbAQcwMDMuanBnRBsFl1O9EBAigeq4GQICiAAE"
    "jBa0gwJQbeXewBsBBzAwNC5qcGdEGwWXk76QkB13VlEDBQQA")

_SIGNATURE = b"Rar!\x1a\x07\x01\x00"
_MAIN, _FILE, _END = 1, 2, 5  # header types
_HAS_EXTRA, _HAS_DATA = 1, 2  # header flags
_HAS_CRC = 4  # file flag
_UNIX = 1
_REDIRECTION, _UNIX_SYMLINK = 5, 1  # the extra record of a link


def _vint(n: int) -> bytes:
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    return bytes([*out, n])


def _header(kind: int, flags: int, *fields: int | bytes) -> bytes:
    body = b"".join(f if isinstance(f, bytes) else _vint(f) for f in (kind, flags, *fields))
    sized = _vint(len(body)) + body
    return zlib.crc32(sized).to_bytes(4, "little") + sized


def _name(name: str) -> bytes:
    raw = name.encode()
    return _vint(len(raw)) + raw


def write_rar(path: Path, files: dict[str, bytes], links: dict[str, str] | None = None) -> Path:
    """An archive of ``files`` (name: content), then ``links`` (name: target; listed, as ``rar -ol`` does, with the
    length of the target as the size)."""
    out = [_SIGNATURE, _header(_MAIN, 0, 0)]
    stored = 0  # compression: none
    for name, data in files.items():
        out += [_header(_FILE, _HAS_DATA, len(data), _HAS_CRC, len(data), 0o100644, zlib.crc32(data).to_bytes(4, "little"),
                        stored, _UNIX, _name(name)), data]
    for name, target in (links or {}).items():
        record = _vint(_REDIRECTION) + _vint(_UNIX_SYMLINK) + _vint(0) + _name(target)
        extra = _vint(len(record)) + record
        out.append(_header(_FILE, _HAS_EXTRA | _HAS_DATA, len(extra), 0, _HAS_CRC, len(target.encode()), 0o120777, bytes(4),
                           stored, _UNIX, _name(name), extra))
    path.write_bytes(b"".join([*out, _header(_END, 0, 0)]))
    return path
