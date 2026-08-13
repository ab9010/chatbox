"""Generate VAPID keys for Web Push.

Run:
    python generate_vapid_keys.py

Copy the two output values into Render environment variables:
    VAPID_PRIVATE_KEY
    VAPID_PUBLIC_KEY
"""
import base64
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


key = ec.generate_private_key(ec.SECP256R1())
private_der = key.private_bytes(
    serialization.Encoding.DER,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)
public_bytes = key.public_key().public_bytes(
    serialization.Encoding.X962,
    serialization.PublicFormat.UncompressedPoint,
)

print("VAPID_PRIVATE_KEY=" + b64url(private_der))
print("VAPID_PUBLIC_KEY=" + b64url(public_bytes))
print("VAPID_SUBJECT=mailto:your-email@example.com")
