"""HTTPS: the certificate and key the server uses, and whether HTTPS is on.

Files live in ``<data>/tls/`` (``cert.pem`` = certificate chain, ``key.pem`` = private key,
mode 0600). The on/off switch is the internal setting ``_https_enabled``; ``app.serve``
reads both when it starts the server. A certificate is checked before it is stored, so the
server never starts with a pair that does not load.
"""

import datetime as dt
import ipaddress
import os
import ssl
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .config import APP_NAME, get_config

SETTING = "_https_enabled"
# Written by the app when it wants ``app.serve`` to start it again (HTTP <-> HTTPS switch).
RESTART_FLAG = "restart-requested"


class CertificateError(ValueError):
    pass


def tls_dir() -> Path:
    return get_config().data_dir / "tls"


def cert_path() -> Path:
    return tls_dir() / "cert.pem"


def key_path() -> Path:
    return tls_dir() / "key.pem"


def has_certificate() -> bool:
    return cert_path().is_file() and key_path().is_file()


def check_pair(cert_pem: bytes, key_pem: bytes) -> None:
    """Raises CertificateError unless the certificate and key load together as a TLS server pair."""
    with tempfile.TemporaryDirectory() as tmp:
        c, k = Path(tmp, "c.pem"), Path(tmp, "k.pem")
        c.write_bytes(cert_pem)
        k.write_bytes(key_pem)
        try:
            ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(c, k)
        except ssl.SSLError as exc:
            raise CertificateError(f"The certificate and the key do not match or cannot be read ({exc.reason})") from None
        except (OSError, ValueError) as exc:
            raise CertificateError(f"The certificate or the key cannot be read ({exc})") from None


def _names(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return [str(v) for v in san.get_values_for_type(x509.DNSName)] + \
               [str(v) for v in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return [str(cn[0].value)] if cn else []


def describe(cert_pem: bytes) -> dict:
    try:
        cert = x509.load_pem_x509_certificates(cert_pem)[0]
    except ValueError:
        raise CertificateError("This is not a PEM certificate (-----BEGIN CERTIFICATE-----)") from None
    not_after = cert.not_valid_after_utc
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "names": _names(cert),
        "not_before": cert.not_valid_before_utc.isoformat(),
        "not_after": not_after.isoformat(),
        "days_left": (not_after - dt.datetime.now(dt.UTC)).days,
        "self_signed": cert.issuer == cert.subject,
    }


def info() -> dict | None:
    if not has_certificate():
        return None
    try:
        return describe(cert_path().read_bytes())
    except (OSError, CertificateError):
        return None


def store(cert_pem: bytes, key_pem: bytes) -> dict:
    """Checks and saves a certificate chain + private key; returns its description."""
    cert_pem, key_pem = cert_pem.strip() + b"\n", key_pem.strip() + b"\n"
    details = describe(cert_pem)
    check_pair(cert_pem, key_pem)
    folder = tls_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for path, data, mode in ((cert_path(), cert_pem, 0o644), (key_path(), key_pem, 0o600)):
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    return details


def remove() -> None:
    cert_path().unlink(missing_ok=True)
    key_path().unlink(missing_ok=True)


def self_signed(names: list[str], days: int = 825) -> tuple[bytes, bytes]:
    """A self-signed certificate for the given host names / IP addresses (browsers will warn once)."""
    names = [n.strip() for n in names if n and n.strip()] or ["localhost"]
    key = ec.generate_private_key(ec.SECP256R1())
    alt: list[x509.GeneralName] = []
    for n in dict.fromkeys(names):
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            alt.append(x509.DNSName(n))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0]),
                         x509.NameAttribute(NameOID.ORGANIZATION_NAME, APP_NAME)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return cert.public_bytes(serialization.Encoding.PEM), key_pem


def enabled() -> bool:
    from . import settings_store

    try:
        return bool(settings_store.read(SETTING))
    except Exception:  # noqa: BLE001 - a broken database must not stop the server from starting over HTTP
        return False


def set_enabled(value: bool) -> None:
    from . import settings_store
    from .db import session_scope

    with session_scope() as db:
        settings_store.set_setting(db, SETTING, bool(value))


def supervised() -> bool:
    return os.environ.get("RC_SUPERVISED") == "1"


def request_restart() -> None:
    """Asks ``app.serve`` to start the server again (it re-reads the HTTPS switch)."""
    import signal
    import threading

    tls_dir().mkdir(parents=True, exist_ok=True)
    (tls_dir() / RESTART_FLAG).touch()
    # Give the HTTP response time to reach the browser, then shut down gracefully (jobs stop cleanly).
    threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
