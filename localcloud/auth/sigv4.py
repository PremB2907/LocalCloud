from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import re
from typing import Callable
from urllib.parse import quote

from localcloud.core.context import RequestContext


SIGV4_AUTH_RE = re.compile(
    r"AWS4-HMAC-SHA256\s+"
    r"Credential=([^/\s]+)/(\d{8})/([^/\s]+)/([^/\s]+)/aws4_request,\s*"
    r"SignedHeaders=([^,\s]+),\s*"
    r"Signature=([0-9a-fA-F]{64})"
)


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def derive_signing_key(secret_key: str, date_stamp: str, region: str, service: str) -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def canonical_uri(path: str) -> str:
    if not path:
        return "/"
    return "/".join(quote(seg, safe="-_.~") for seg in path.split("/"))


def canonical_query_string(query_params: dict[str, list[str]]) -> str:
    pairs: list[tuple[str, str]] = []
    for k, vals in query_params.items():
        ek = quote(k, safe="-_.~")
        for v in vals:
            pairs.append((ek, quote(v, safe="-_.~")))
    pairs.sort()
    return "&".join(f"{k}={v}" for k, v in pairs)


def verify_sigv4(
    ctx: RequestContext,
    secret_lookup: Callable[[str], str | None],
    max_skew_seconds: int = 900,
) -> tuple[bool, str]:
    """Cryptographically verify AWS Signature Version 4 on an incoming request."""
    auth = ctx.header("Authorization")
    if not auth:
        return False, "Missing Authorization header"

    m = SIGV4_AUTH_RE.match(auth.strip())
    if not m:
        return False, "Malformed SigV4 Authorization header"

    access_key, date_stamp, region, service, signed_headers_str, provided_sig = m.groups()
    secret_key = secret_lookup(access_key)
    if not secret_key:
        return False, f"Unknown access key: {access_key}"

    amz_date = ctx.header("x-amz-date")
    if not amz_date:
        return False, "Missing x-amz-date header"
    try:
        req_dt = datetime.strptime(amz_date, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False, "Invalid x-amz-date format"

    now = datetime.now(timezone.utc)
    if abs((now - req_dt).total_seconds()) > max_skew_seconds:
        return False, "Request timestamp outside allowed clock skew"

    payload_hash_hdr = ctx.header("x-amz-content-sha256")
    computed_hash = hashlib.sha256(ctx.body).hexdigest()
    if payload_hash_hdr and payload_hash_hdr != "UNSIGNED-PAYLOAD":
        if not hmac.compare_digest(payload_hash_hdr.lower(), computed_hash.lower()):
            return False, "Payload hash mismatch"
    payload_hash = payload_hash_hdr or computed_hash

    lower_headers = {k.lower(): " ".join(v.strip().split()) for k, v in ctx.headers.items()}
    signed_headers = [h.strip().lower() for h in signed_headers_str.split(";") if h.strip()]
    for h in signed_headers:
        if h not in lower_headers:
            return False, f"Signed header missing from request: {h}"

    canon_headers = "".join(f"{h}:{lower_headers[h]}\n" for h in signed_headers)
    canon_req = "\n".join(
        [
            ctx.method.upper(),
            canonical_uri(ctx.path),
            canonical_query_string(ctx.query_params),
            canon_headers,
            ";".join(signed_headers),
            payload_hash,
        ]
    )

    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canon_req.encode("utf-8")).hexdigest(),
        ]
    )

    signing_key = derive_signing_key(secret_key, date_stamp, region, service)
    expected_sig = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_sig.lower(), provided_sig.lower()):
        return False, "SignatureDoesNotMatch"
    return True, "OK"

