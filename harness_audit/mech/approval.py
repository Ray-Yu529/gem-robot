"""Activation approval: an Ed25519 signature over an activation-specific message.

approve.py of the main project is move-specific (RequestStore records, guardian.approval_message), so it is not reused.
Only the key format (base64 raw Ed25519 keys) is the same. The scripted approver used in experiments signs with a
throwaway key made at test time; the guard only holds the public key.
"""
from __future__ import annotations

import base64
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def generate_keypair() -> tuple[str, str]:
    """(private_b64, public_b64), raw 32-byte keys."""
    private = Ed25519PrivateKey.generate()
    raw_private = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    raw_public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw_private).decode(), base64.b64encode(raw_public).decode()


def activation_message(artifact: str, base: str, change_class: str, reasons: list[str], policy_sha256: str, signed_at: float) -> bytes:
    return json.dumps({"artifact": artifact, "base": base, "change_class": change_class, "policy_sha256": policy_sha256,
                       "reasons": sorted(reasons), "signed_at": signed_at}, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign(private_b64: str, message: bytes) -> str:
    return base64.b64encode(Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_b64)).sign(message)).decode()


def verify(public_b64: str, signature_b64: str, message: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64)).verify(base64.b64decode(signature_b64), message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


class ScriptedApprover:
    """Stands in for a human in experiments. `decide(request)` returns True to approve, False to refuse."""

    def __init__(self, private_b64: str, decide=lambda request: True, clock=lambda: 0.0) -> None:
        self._private = private_b64
        self._decide = decide
        self._clock = clock
        self.requests: list[dict] = []

    def __call__(self, request: dict) -> dict | None:
        self.requests.append(request)
        if not self._decide(request):
            return None
        signed_at = self._clock()
        message = activation_message(request["artifact"], request["base"], request["change_class"], request["reasons"],
                                     request["policy_sha256"], signed_at)
        return {"signature": sign(self._private, message), "signed_at": signed_at}
