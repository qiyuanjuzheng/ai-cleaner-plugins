#!/usr/bin/env python3
"""Sign registry.json with Ed25519 and write registry.json.sig (lowercase hex, 64-byte signature).

The signature covers the exact bytes of registry.json. The private key (PKCS#8 PEM) is read
from the REGISTRY_SIGNING_KEY environment variable and is never written to disk.
The matching public key (raw 32 bytes, hex) is pinned in the AI Cleaner desktop host.

Usage: sign-registry.py [registry.json] [--verify-pubkey HEX]
"""
import argparse
import os
import sys
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("registry", nargs="?", default="registry.json")
    parser.add_argument("--verify-pubkey", help="raw Ed25519 public key (hex) to verify the result against")
    args = parser.parse_args()

    pem = os.environ.get("REGISTRY_SIGNING_KEY", "")
    if not pem.strip():
        print("REGISTRY_SIGNING_KEY is not set", file=sys.stderr)
        return 1
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        print("REGISTRY_SIGNING_KEY is not an Ed25519 key", file=sys.stderr)
        return 1

    path = Path(args.registry)
    data = path.read_bytes()
    signature = key.sign(data)
    sig_path = path.with_name(path.name + ".sig")
    sig_path.write_text(signature.hex() + "\n", encoding="ascii")

    pub_raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    if args.verify_pubkey and args.verify_pubkey.lower() != pub_raw.hex():
        print("signing key does not match the pinned public key", file=sys.stderr)
        sig_path.unlink(missing_ok=True)
        return 1
    try:
        key.public_key().verify(signature, data)
    except InvalidSignature:
        print("self-verification failed", file=sys.stderr)
        return 1
    print(f"signed {path} -> {sig_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
