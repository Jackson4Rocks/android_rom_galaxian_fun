#!/usr/bin/env python3
"""Compare anonymous and SSH-authenticated GitHub LFS batch access.

Never prints authorization headers, tokens, signed download URLs, or action URLs.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request

REPOSITORY = "Nothing-Phone-3a-Lite/proprietary_vendor_nothing_Galaxian"
REMOTE_PATH = REPOSITORY + ".git"
DEFAULT_ENDPOINT = "https://github.com/" + REMOTE_PATH + "/info/lfs"


def run(args: list[str]) -> str:
    result = subprocess.run(args, check=True, text=True, capture_output=True)
    return result.stdout


def fail(message: str) -> None:
    print("LFS AUTH TEST: " + message)
    raise SystemExit(1)


def first_pointer() -> tuple[str, int]:
    paths = run(["git", "lfs", "ls-files", "-n"]).splitlines()
    for path in paths:
        path = path.strip()
        if not path:
            continue
        pointer = run(["git", "show", "HEAD:" + path])
        fields: dict[str, str] = {}
        for line in pointer.splitlines():
            key, separator, value = line.partition(" ")
            if separator and key in {"oid", "size"}:
                fields[key] = value.strip()
        if fields.get("oid", "").startswith("sha256:") and fields.get("size", "").isdigit():
            return fields["oid"].split(":", 1)[1], int(fields["size"])
    fail("could not locate a committed SHA-256 LFS pointer")
    raise AssertionError("unreachable")


def post_batch(url: str, payload: dict, extra_headers: dict | None = None) -> tuple[int, dict]:
    headers = {
        "Accept": "application/vnd.git-lfs+json",
        "Content-Type": "application/vnd.git-lfs+json",
        "User-Agent": "galaxian-lfs-auth-preflight",
    }
    if extra_headers:
        headers.update({str(k): str(v) for k, v in extra_headers.items()})
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read()
    try:
        return status, json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, {"message": "non-JSON response"}


def valid_download_response(status: int, result: dict) -> bool:
    objects = result.get("objects", [])
    if status != 200 or not objects:
        return False
    obj = objects[0]
    return not obj.get("error") and isinstance(obj.get("actions"), dict) and "download" in obj["actions"]


def safe_error(status: int, result: dict) -> str:
    message = str(result.get("message", "no server message"))
    request_id = result.get("request_id")
    suffix = f"; request_id={request_id}" if request_id else ""
    return f"HTTP {status}: {message}{suffix}"


def main() -> None:
    print("LFS AUTH TEST: locating one committed LFS object")
    oid, size = first_pointer()
    print(f"LFS AUTH TEST: found object (size={size} bytes)")

    payload = {
        "operation": "download",
        "transfers": ["basic"],
        "objects": [{"oid": oid, "size": size}],
        "hash_algo": "sha256",
    }

    print("LFS AUTH TEST: testing anonymous public LFS access")
    anonymous_status, anonymous_result = post_batch(DEFAULT_ENDPOINT + "/objects/batch", payload)
    if valid_download_response(anonymous_status, anonymous_result):
        print("LFS AUTH TEST: ANONYMOUS_BATCH_OK — public LFS object can be requested without credentials")
        raise SystemExit(0)
    print("LFS AUTH TEST: anonymous request: " + safe_error(anonymous_status, anonymous_result))

    print("LFS AUTH TEST: requesting temporary GitHub LFS authorization over SSH")
    try:
        raw = run([
            "ssh", "-o", "BatchMode=yes", "git@github.com",
            "git-lfs-authenticate", REMOTE_PATH, "download",
        ])
        auth = json.loads(raw)
    except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        fail(f"SSH LFS authentication command failed ({type(exc).__name__})")

    auth_headers = auth.get("header")
    if not isinstance(auth_headers, dict) or not any(
        str(key).lower() == "authorization" and bool(value)
        for key, value in auth_headers.items()
    ):
        fail("GitHub response did not contain an Authorization header")

    endpoint = auth.get("href") or DEFAULT_ENDPOINT
    scheme = next(
        (str(value).split(" ", 1)[0] for key, value in auth_headers.items()
         if str(key).lower() == "authorization"),
        "unknown",
    )
    print(f"LFS AUTH TEST: SSH supplied an authorization header (scheme={scheme}; value hidden)")
    status, result = post_batch(endpoint.rstrip("/") + "/objects/batch", payload, auth_headers)
    if valid_download_response(status, result):
        print("LFS AUTH TEST: SSH_AUTH_BATCH_OK — GitHub accepted the SSH-issued authorization")
        return
    fail("GitHub rejected the SSH-issued LFS authorization: " + safe_error(status, result))


if __name__ == "__main__":
    main()
