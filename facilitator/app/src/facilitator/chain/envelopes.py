"""FactoryHorde's envelope in a miner's commitment, as the validator decodes it."""

import base64
import re

# The chain's BigRaw bound for one commitment.
COMMITMENT_MAX_BYTES = 512
_SEGMENT = rb"[a-z0-9]+(?:[._-][a-z0-9]+)*"
_OWN_ENVELOPE = re.compile(rb"<F:([^<>]*)>")
_PAYLOAD = re.compile(rb"(" + _SEGMENT + rb"(?:/" + _SEGMENT + rb")*)@([A-Za-z0-9_-]{43})")
_IMAGE = re.compile(r"ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}")
_IMAGE_MAX_LENGTH = 1024


def decode_reference(value: str) -> str:
    """Decode the single FactoryHorde envelope of a hex commitment into a GHCR digest reference.

    Envelopes carry ghcr.io/OWNER/PACKAGE. Other mechanisms' envelopes are ignored.

    A copy of `decode_reference` in `validator/src/validator/discovery.py`, with the validator's `ImageReference`
    type (`validator/src/validator/records.py`) as a pattern: the facilitator is a separate uv project and cannot
    import it. Keep the two the same.

    Raises:
        ValueError: Hex, length, envelope, digest or rebuilt reference is invalid.
    """
    if re.fullmatch(r"(?:0x)?(?:[0-9a-fA-F]{2})+", value) is None:
        raise ValueError("Malformed hexadecimal commitment")
    raw = bytes.fromhex(value.removeprefix("0x"))
    if len(raw) > COMMITMENT_MAX_BYTES:
        raise ValueError(f"Commitment exceeds the chain's {COMMITMENT_MAX_BYTES}-byte limit")
    payloads = _OWN_ENVELOPE.findall(raw)
    if not payloads:
        raise ValueError("No FactoryHorde submission")
    if len(payloads) > 1:
        raise ValueError("Multiple FactoryHorde submissions")
    match = _PAYLOAD.fullmatch(payloads[0])
    if match is None:
        raise ValueError("Malformed FactoryHorde submission")
    digest = base64.urlsafe_b64decode(match[2] + b"=")
    if base64.urlsafe_b64encode(digest).rstrip(b"=") != match[2]:
        raise ValueError("Malformed FactoryHorde submission")
    path = match[1].decode()
    if path.partition("/")[0] != "ghcr.io":
        raise ValueError("FactoryHorde submission lacks its registry owner")
    image = f"{path}@sha256:{digest.hex()}"
    if len(image) > _IMAGE_MAX_LENGTH or _IMAGE.fullmatch(image) is None:
        raise ValueError("Malformed FactoryHorde submission")
    return image
