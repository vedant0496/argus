"""API key helpers. Only key hashes are ever stored or configured."""

import argparse
import hashlib
import json
import secrets

PREFIX = "argus_"


def generate_key() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description="Issue an ingestion API key for a tenant")
    parser.add_argument("tenant")
    args = parser.parse_args()
    key = generate_key()
    print(f"API key (shown once): {key}")
    print(f"ARGUS_API_KEYS entry: {json.dumps({hash_key(key): args.tenant})}")


if __name__ == "__main__":
    main()
