"""A second owner of one originally armed, already claimed native Collect."""

import hmac
from pathlib import Path
import re
from secrets import token_hex

from . import native_serial_convergence as convergence
from .run_store import sha256_bytes, strict_loads


FILE = "_native_join_recovery.json"
REFUSED = "CONVERGENCE_RECOVERY_UNAVAILABLE"
INVALID = "CONVERGENCE_RECOVERY_PROOF_INVALID"
FENCED = "CONVERGENCE_HANDOFF_OWNER_FENCED"
_HEX = re.compile("[a-f0-9]{64}")
_BEARER_DOMAIN = b"SoulRun native convergence recovery bearer v1\0"
_OWNER_DOMAIN = b"SoulRun native convergence recovery owner v1\0"


def _hex(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _commitment(value, domain):
    convergence._require(_hex(value), INVALID)
    return sha256_bytes(domain + bytes.fromhex(value))


def commitment(bearer, trace_id):
    convergence._require(isinstance(trace_id, str) and trace_id and "\0" not in trace_id, INVALID)
    return _commitment(bearer, _BEARER_DOMAIN + trace_id.encode("utf-8") + b"\0")


def require_commitment(independent, pin):
    convergence._require(independent is True and _hex(pin), INVALID)


def present(store):
    return convergence._claim_present(store.cache_dir / FILE)


def _original_anchor(store, index):
    from . import native_join_handoff as handoff

    anchor = index.get(handoff.KEY)
    convergence._require(anchor is not None and anchor["state"] == "claimed", REFUSED)
    raw = convergence._claim_bytes(store, store.cache_dir / handoff.FILE)
    convergence._require(sha256_bytes(raw) == anchor["intent_sha256"], FENCED)
    return anchor


def check_generation(store, index, anchor, generation, owner):
    """Fence generation one as soon as the second receipt exists."""
    convergence._require(anchor is not None and anchor["generation"] == generation == 2
                         and "recovery_sha256" in anchor and _hex(owner), FENCED)
    _original_anchor(store, index)
    raw = convergence._claim_bytes(store, store.cache_dir / FILE)
    convergence._require(sha256_bytes(raw) == anchor["recovery_sha256"], FENCED)
    receipt = strict_loads(raw.decode("utf-8"))
    convergence._require(
        receipt.get("generation") == 2
        and receipt.get("handoff_sha256") == anchor["intent_sha256"]
        and receipt.get("activation_sha256") == index.get(convergence.KEY)
        and receipt.get("trace_id") == index["trace_id"] and receipt.get("session_id") == index["session_id"]
        and receipt.get("engine_build_sha256") == index["engine_build_sha256"]
        and hmac.compare_digest(receipt["owner_sha256"], _commitment(owner, _OWNER_DOMAIN)),
        FENCED,
    )


def publish_locked(store, entry_path, expected_index_sha, bearer):
    """Verify the original precommitment, then persist the replacement fence."""
    from . import native_join_handoff as handoff

    index = store.read_index()
    anchor = _original_anchor(store, index)
    convergence._require(anchor["generation"] == 1 and not present(store), REFUSED)
    raw_index = convergence._claim_bytes(store, store.index_path)
    convergence._require(sha256_bytes(raw_index) == expected_index_sha, handoff.CHANGED)
    original_activation = convergence._claim_bytes(store, store.cache_dir / convergence.FILE)
    activation = index.get(convergence.KEY)
    convergence._require(sha256_bytes(original_activation) == activation, handoff.CHANGED)
    record = strict_loads(original_activation.decode("utf-8"))
    pin = record.get("recovery_commitment")
    convergence._require(_hex(pin) and hmac.compare_digest(pin, commitment(bearer, index["trace_id"])), INVALID)
    handoff._ready(store, index, record, Path(entry_path))
    owner = token_hex(32)
    pin = convergence._write_claim(store, store.cache_dir / FILE, {
        "schema_version": 1, "generation": 2, "trace_id": index["trace_id"], "session_id": index["session_id"],
        "engine_build_sha256": index["engine_build_sha256"], "activation_sha256": activation,
        "handoff_sha256": anchor["intent_sha256"], "prior_index_sha256": expected_index_sha,
        "owner_sha256": _commitment(owner, _OWNER_DOMAIN),
    })
    index[handoff.KEY] = {**anchor, "generation": 2, "recovery_sha256": pin}
    store.write_index(index)
    convergence._require(store.read_index().get(handoff.KEY) == index[handoff.KEY], FENCED)
    check_generation(store, index, index[handoff.KEY], 2, owner)
    return owner
