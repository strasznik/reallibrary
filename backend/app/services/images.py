import hashlib
import io
from pathlib import Path

from PIL import Image, ImageChops, ImageOps, UnidentifiedImageError

try:  # 0.39: JPEG XL pages (Pillow has no decoder of its own); registers the "JXL" format on import
    import pillow_jxl  # noqa: F401
except ImportError:  # pragma: no cover - the image always has it (requirements.txt)
    pass

# 0.74 (security hardening): Pillow warns above MAX_IMAGE_PIXELS and refuses (DecompressionBombError) above twice
# that. Omnibus and double-page scans can be huge (a 1200 dpi tabloid spread is ~270 MP), and the app's own WebP
# copies go up to 16383 x 16383 (~268 MP, WEBP_MAX), so pages up to 300 MP open (above 150 MP with a warning); a bigger
# "page" is a per-file read error (ImageTooLarge, unreadable.is_read_error), never a crash. It was 300 MP for the
# warning, refusing only above 600 MP (~1.8 GB as RGB).
Image.MAX_IMAGE_PIXELS = 150_000_000
PIXEL_LIMIT = 2 * Image.MAX_IMAGE_PIXELS

# Formats every browser renders; anything else is converted to JPEG.
BROWSER_SAFE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}


class ImageTooLarge(UnidentifiedImageError):
    """A page above PIXEL_LIMIT (Pillow's DecompressionBombError): an OSError like any undecodable page, so every
    caller that copes with a broken page copes with it, and ``unreadable`` lists the file."""


def open_image(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
    except Image.DecompressionBombError as exc:
        raise ImageTooLarge(f"Image too large to open ({exc})") from exc
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    return img


def whole(data: bytes) -> bool:
    """The picture can be read to its end."""
    try:
        open_image(data).load()
    except Exception:  # noqa: BLE001 - Pillow raises many kinds (OSError, SyntaxError, ValueError, struct.error)
        return False
    return True


WEBP_MAX = 16383  # WebP's limit per side (libwebp: "Image size exceeds WebP limit of 16383 pixels")


def fit_size(w: int, h: int, width: int, limit: int = WEBP_MAX) -> tuple[int, int]:
    """The thumbnail size: ``width`` wide at most, and neither side above ``limit`` (0.39: a webtoon-like PDF page
    can be far taller than WebP allows even at 400 px wide, and its cover could not be stored)."""
    scale = min(1.0, width / w, limit / h, limit / w)
    if scale >= 1.0:
        return w, h
    return max(1, min(limit, round(w * scale))), max(1, min(limit, round(h * scale)))


def looks_like_text(data: bytes) -> bool:
    """0.39: a "page" that is really text: an XML or HTML document saved under an image name (e.g. a
    ComicInfo.xml stored as page 001.jpg made CBZ files unreadable with "cannot identify image file")."""
    head = data[:64].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return head.startswith((b"<?xml", b"<comicinfo", b"<!doctype", b"<html"))


_PICTURE_HEADS = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8", b"BM", b"II*\0", b"MM\0*", b"\xff\x0a",
                  b"\0\0\0\x0cJXL ")


def is_picture(path: Path) -> bool:
    """Whether a page's file holds a picture at all: its first bytes, and only when they say nothing Pillow. In doubt
    yes: the browser may know more formats."""
    with open(path, "rb") as fh:
        head = fh.read(16)
    if head.startswith(_PICTURE_HEADS) or (head[:4], head[8:12]) == (b"RIFF", b"WEBP") or head[4:8] == b"ftyp":
        return True
    try:
        Image.open(path).close()
    except UnidentifiedImageError:
        return False
    except Exception:  # noqa: BLE001 - known to Pillow, though not readable by it
        return True
    return True


def thumbnail(data: bytes, width: int, quality: int = 80) -> bytes:
    img = open_image(data)
    size = fit_size(img.width, img.height, width)
    if size != img.size:
        img = img.resize(size, Image.Resampling.LANCZOS)
    return webp_bytes(img, quality)


def webp_bytes(img: Image.Image, quality: int = 80) -> bytes:
    """0.53: the one WebP encoder: an image with a side over WEBP_MAX is scaled down to fit first (whatever the
    caller computed), so "encoding error 5: Image size exceeds WebP limit of 16383 pixels" cannot happen."""
    if img.width > WEBP_MAX or img.height > WEBP_MAX:
        img = img.resize(fit_size(img.width, img.height, img.width), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=quality, method=4)
    return buf.getvalue()


def to_browser_format(data: bytes, ext: str) -> tuple[bytes, str]:
    if ext in BROWSER_SAFE:
        return data, ext
    try:
        img = open_image(data)
    except Exception:
        return data, ext
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue(), ".jpg"


def page_look(image: Image.Image) -> tuple[float, float]:
    """(share of near-white pixels, share of clearly coloured pixels), 0..1, of one page, from a tiny copy: a printed
    page of text is mostly white and has no colour, a manga page is grey, a comic page is coloured."""
    small = image.convert("RGB")
    small.thumbnail((60, 90))
    _hue, saturation, value = small.convert("HSV").split()
    total = small.width * small.height or 1
    colour = sum(ImageChops.multiply(saturation, value).histogram()[41:])  # strong and not too dark: seen as a colour
    white = sum(small.convert("L").histogram()[226:])
    return white / total, colour / total


def file_look(data: bytes) -> tuple[float, float] | None:
    """``page_look`` of a page's image file (a JPEG is decoded small); None when it cannot be read."""
    try:
        image = Image.open(io.BytesIO(data))
        image.draft("RGB", (240, 360))
        return page_look(image)
    except Exception:  # noqa: BLE001 - a broken page is "unknown", never a scan error
        return None


def dhash(data: bytes, size: int = 8) -> str | None:
    """Perceptual difference hash (64 bit hex) used for duplicate detection."""
    try:
        img = open_image(data).convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    except Exception:
        return None
    px = img.tobytes()
    bits = 0
    for row in range(size):
        for col in range(size):
            left = px[row * (size + 1) + col]
            right = px[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:016x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


_CHUNK = 1024 * 1024


def quick_hash(path: Path) -> str:
    """Size + first/last MiB — cheap fingerprint to find identical-file candidates."""
    from .. import iostats

    size = path.stat().st_size
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size).encode())
    with open(path, "rb") as fh:
        data = fh.read(_CHUNK)
        n = len(data)
        h.update(data)
        if size > 2 * _CHUNK:
            fh.seek(-_CHUNK, 2)
            data = fh.read(_CHUNK)
            n += len(data)
            h.update(data)
    iostats.record("quick_hash", read=n)
    return h.hexdigest()


def full_hash(path: Path) -> str:
    """SHA-256 of the whole file (verifiable with `sha256sum`)."""
    from .. import iostats

    n = 0
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(8 * _CHUNK):
            n += len(chunk)
            h.update(chunk)
    iostats.record("full_hash", read=n)
    return h.hexdigest()
