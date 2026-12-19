"""Exact digest inputs for standard-proof projections, never new approvals.

Text is sensitive source metadata and must stay inside the controlled proof
path. Persisting or enabling projections is separate from this encoding step.
"""
import json
import re

from operations.authorization_anchor import AnchorVerificationError, _unique_pairs

from .governance import GovernanceConflict
from .standard_governance import _digest


STANDARD_PROOF_ENCODING = 'python-json-utf8-v1'
STANDARD_PROOF_MAX_BYTES = 128 * 1024


def standard_proof_text(payload, expected_sha256):
    """Reconstruct only bytes that match the existing approval's exact digest.

    A successful reconstruction is derived evidence from today's record; it
    does not establish what original bytes were retained at approval time.
    """
    if (not isinstance(payload, dict) or not isinstance(expected_sha256, str)
            or re.fullmatch(r'[0-9a-f]{64}', expected_sha256) is None):
        raise GovernanceConflict('Invalid standard proof encoding input')
    try:
        if _digest(payload) != expected_sha256:
            raise GovernanceConflict('Standard proof does not match the approved digest')
        return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), allow_nan=False)
    except (UnicodeError, TypeError, ValueError, RecursionError):
        raise GovernanceConflict('Standard proof is not canonical UTF-8 JSON') from None


def verify_standard_proof_text(text, expected_payload, expected_sha256, *, encoding):
    """Check encoded bytes, typed JSON and the matching current record together.

    JSONB equality is insufficient: canonical comparisons below preserve
    numeric representation, missing/null and boolean/number distinctions.
    The caller must still verify current authorization and approval lifecycle.
    """
    if encoding != STANDARD_PROOF_ENCODING or not isinstance(text, str):
        raise GovernanceConflict('Unknown standard proof encoding')
    try:
        if not 0<len(text.encode('utf-8'))<=STANDARD_PROOF_MAX_BYTES:
            raise GovernanceConflict('Standard proof exceeds the controlled budget')
        payload = json.loads(text, object_pairs_hook=_unique_pairs)
        if (standard_proof_text(payload, expected_sha256) != text
                or standard_proof_text(expected_payload, expected_sha256) != text):
            raise GovernanceConflict('Standard proof encoding or current record changed')
    except (UnicodeError, TypeError, ValueError, RecursionError, AnchorVerificationError):
        raise GovernanceConflict('Standard proof is not canonical UTF-8 JSON') from None
    return payload
