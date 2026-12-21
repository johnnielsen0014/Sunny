"""Makes a self-signed TLS certificate for Sunny's Mira listener.

python -m sunny_agent.make_cert --ip 192.168.30.10 --out C:\\ProgramData\\Sunny\\tls

Mira on the Legion is given the .crt file (public) and trusts only that.
The .key file stays on the Surface.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
from pathlib import Path


def make(ip: str, out: Path, name: str = "listener", days: int = 1825) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"sunny-{name}")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    crt, keyfile = out / f"{name}.crt", out / f"{name}.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return crt, keyfile


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Make Sunny's listener certificate")
    p.add_argument("--ip", default="192.168.30.10")
    p.add_argument("--out", type=Path, default=Path(r"C:\ProgramData\Sunny\tls"))
    args = p.parse_args(argv)
    crt, key = make(args.ip, args.out)
    print(f"Certificate: {crt}\nPrivate key: {key} (keep it on this machine)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
