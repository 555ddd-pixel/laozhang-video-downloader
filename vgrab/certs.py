"""自签 CA 与按域名动态签发证书（MITM 用）。

证书存放在 %APPDATA%\\老张的视频下载器\\certs 或 ~/.老张的视频下载器/certs。
首次运行生成根 CA（有效期 10 年），之后每个被访问的域名按需签发
一张 1 年期的服务器证书，缓存在内存与磁盘。
"""
from __future__ import annotations

import datetime as _dt
import ipaddress
import os
import ssl
import threading

CA_NAME = "老张的视频下载器 Root CA"
CA_DAYS = 3650
LEAF_DAYS = 825

_lock = threading.Lock()
_leaf_cache: dict[str, tuple[str, str]] = {}


def cert_dir() -> str:
    """证书目录，优先 APPDATA，其次用户主目录。"""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "老张的视频下载器", "certs")
    os.makedirs(d, exist_ok=True)
    return d


def ca_paths() -> tuple[str, str]:
    d = cert_dir()
    return (os.path.join(d, "ca.crt"), os.path.join(d, "ca.key"))


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _write(path: str, data: bytes):
    with open(path, "wb") as f:
        f.write(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def ensure_ca(force: bool = False) -> tuple[str, str]:
    """确保根 CA 存在，返回 (cert_path, key_path)。"""
    crt, key = ca_paths()
    if not force and os.path.isfile(crt) and os.path.isfile(key):
        return crt, key

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    with _lock:
        if not force and os.path.isfile(crt) and os.path.isfile(key):
            return crt, key

        pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name([
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "老张的视频下载器"),
            x509.NameAttribute(NameOID.COMMON_NAME, CA_NAME),
        ])
        now = _now()
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(pk.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _dt.timedelta(days=1))
            .not_valid_after(now + _dt.timedelta(days=CA_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None),
                           critical=True)
            .add_extension(
                x509.KeyUsage(digital_signature=True, content_commitment=False,
                              key_encipherment=False, data_encipherment=False,
                              key_agreement=False, key_cert_sign=True,
                              crl_sign=True, encipher_only=False,
                              decipher_only=False),
                critical=True)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(pk.public_key()),
                critical=False)
            .sign(pk, hashes.SHA256())
        )
        _write(crt, cert.public_bytes(serialization.Encoding.PEM))
        _write(key, pk.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ))
    return crt, key


def _load_ca():
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    crt, key = ensure_ca()
    with open(crt, "rb") as f:
        ca_cert = x509.load_pem_x509_certificate(f.read())
    with open(key, "rb") as f:
        ca_key = serialization.load_pem_private_key(f.read(), password=None)
    return ca_cert, ca_key


def leaf_for(host: str) -> tuple[str, str]:
    """为 host 签发（或取缓存的）服务器证书，返回 (cert_path, key_path)。"""
    host = (host or "").strip().lower()
    if not host:
        raise ValueError("empty host")
    if host in _leaf_cache:
        return _leaf_cache[host]

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    with _lock:
        if host in _leaf_cache:
            return _leaf_cache[host]

        safe = host.replace(":", "_").replace("*", "wildcard")
        d = cert_dir()
        crt_p = os.path.join(d, f"leaf_{safe}.crt")
        key_p = os.path.join(d, f"leaf_{safe}.key")

        # 磁盘缓存命中且未过期则直接复用
        if os.path.isfile(crt_p) and os.path.isfile(key_p):
            try:
                with open(crt_p, "rb") as f:
                    old = x509.load_pem_x509_certificate(f.read())
                if old.not_valid_after_utc > _now() + _dt.timedelta(days=1):
                    _leaf_cache[host] = (crt_p, key_p)
                    return crt_p, key_p
            except Exception:
                pass

        ca_cert, ca_key = _load_ca()
        pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = _now()

        try:
            san = x509.SubjectAlternativeName([
                x509.IPAddress(ipaddress.ip_address(host))])
        except ValueError:
            san = x509.SubjectAlternativeName([x509.DNSName(host)])

        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([
                x509.NameAttribute(NameOID.COMMON_NAME, host[:64]),
            ]))
            .issuer_name(ca_cert.subject)
            .public_key(pk.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _dt.timedelta(days=1))
            .not_valid_after(now + _dt.timedelta(days=LEAF_DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None),
                           critical=True)
            .add_extension(san, critical=False)
            .add_extension(
                x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]),
                critical=False)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(pk.public_key()),
                critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    ca_key.public_key()),
                critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        _write(crt_p, cert.public_bytes(serialization.Encoding.PEM))
        _write(key_p, pk.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ))
        _leaf_cache[host] = (crt_p, key_p)
        return crt_p, key_p


def server_ssl_context(host: str) -> ssl.SSLContext:
    """构造用于 MITM 服务端的 SSLContext。"""
    crt, key = leaf_for(host)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    try:
        ctx.set_alpn_protocols(["http/1.1"])
    except Exception:
        pass
    return ctx


def ca_fingerprint() -> str:
    """根 CA 的 SHA-256 指纹，便于用户核对。"""
    import hashlib
    crt, _ = ensure_ca()
    with open(crt, "rb") as f:
        pem = f.read()
    body = b"".join(
        line for line in pem.splitlines()
        if not line.startswith(b"-----"))
    import base64
    der = base64.b64decode(body)
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def ca_thumbprint(crt_path: str | None = None) -> str:
    """返回根 CA 的 SHA-1 指纹（大写十六进制，无分隔符）。"""
    import hashlib
    if crt_path is None:
        crt_path, _ = ensure_ca()
    with open(crt_path, "rb") as f:
        pem = f.read()
    body = b"".join(
        line for line in pem.splitlines()
        if not line.startswith(b"-----"))
    import base64
    der = base64.b64decode(body)
    return hashlib.sha1(der).hexdigest().upper()


def is_ca_installed() -> bool:
    """检测根 CA 是否已在当前用户的受信任根存储中。"""
    if os.name != "nt":
        return False
    import subprocess
    try:
        crt, _ = ensure_ca()
        tp = ca_thumbprint(crt)
        r = subprocess.run(
            ["certutil", "-user", "-verifystore", "Root", tp],
            capture_output=True, timeout=60,
            creationflags=0x08000000,
        )
        return r.returncode == 0
    except Exception:
        return False


def install_ca_windows() -> tuple[bool, str]:
    """把根 CA 安装到当前用户的「受信任的根证书颁发机构」。"""
    crt, _ = ensure_ca()
    if os.name != "nt":
        return False, "仅支持 Windows 自动安装，其他系统请手动导入 ca.crt"
    import subprocess
    try:
        if is_ca_installed():
            return True, "根证书已在受信任根存储中，无需重复安装"
        r = subprocess.run(
            ["certutil", "-user", "-addstore", "Root", crt],
            capture_output=True, timeout=60,
            creationflags=0x08000000,
        )
        out = (r.stdout or b"").decode("utf-8", errors="replace")
        err = (r.stderr or b"").decode("utf-8", errors="replace")
        if r.returncode == 0:
            return True, "根证书已安装到当前用户受信任根存储"
        return False, (err or out).strip()[:300]
    except Exception as e:
        return False, str(e)


def uninstall_ca_windows() -> tuple[bool, str]:
    crt, _ = ensure_ca()
    if os.name != "nt":
        return False, "仅支持 Windows"
    import subprocess
    try:
        r = subprocess.run(
            ["certutil", "-user", "-delstore", "Root", CA_NAME],
            capture_output=True, timeout=60,
            creationflags=0x08000000,
        )
        if r.returncode == 0:
            return True, "根证书已从受信任根存储移除"
        return False, ((r.stderr or r.stdout or b"").decode(
            "utf-8", errors="replace")).strip()[:300]
    except Exception as e:
        return False, str(e)
