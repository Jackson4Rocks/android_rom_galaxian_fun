#!/usr/bin/env python3
"""Validate the GitHub Git-LFS SSH auth token against one real LFS batch request.

This deliberately reports only HTTP status and object metadata. It never prints
authorization headers, tokens, signed download URLs, or response action URLs.
"""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request

REPOSITORY = "Nothing-Phone-3a-Lite/proprietary_vendor_nothing_Galaxian"
REMOTE_PATH = REPOSITORY + ".git"
DEFAULT_ENDPOINT = "https://github.com/" + REMOTE_PATH + "/info/lfs"


def run(args: list[str]) -> str:
    result = subprocess.run(args, check=True, text=True, capture_output=True)
    return result.stdout


def fail(message: str, code: int = 1) -> None:
    print("LFS AUTH TEST: " + message)
    raise SystemExit(code)


def first_pointer() -> tuple[str, int]:
    paths = run(["git", "lfs", "ls-files", "-n"]).splitlines()
    for path in paths:
        path = path.strip()
        if not path:
            continue
        pointer = run(["git", "show", "HEAD:" + path])
        fields = {}
        for line in pointer.splitlines():
            key, separator, value = line.partition(" ")
            if not separator:
                continue
            if key == "oid":
                fields["oid"] = value.strip()
            elif key == "size":
                fields["size"] = value.strip()
        if fields.get("oid", "").startswith("sha256:") and fields.get("size", "").isdigit():
            return fields["oid"].split(":", 1)[1], int(fields["size"])
    fail("could not locate a committed SHA-256 LFS pointer")
    raise AssertionError("unreachable")


def main() -> None:
    print("LFS AUTH TEST: locating one committed LFS object")
    oid, size = first_pointer()
    print(f"LFS AUTH TEST: found object (size={size} bytes)")

    print("LFS AUTH TEST: requesting temporary GitHub LFS authorization over SSH")
    try:
        raw = run([
            "ssh", "-o", "BatchMode=yes", "git@github.com",
            "git-lfs-authenticate", REMOTE_PATH, "download",
        ])
        auth = json.loads(raw)
    except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        fail(f"SSH LFS authentication command failed ({type(exc).__name__})")

    headers = auth.get("header")
    if not isinstance(headers, dict) or not any(
        str(key).lower() == "authorization" and bool(value)
        for key, value in headers.items()
    ):
        fail("GitHub response did not contain an Authorization header")

    endpoint = auth.get("href") or DEFAULT_ENDPOINT
    batch_url = endpoint.rstrip("/") + "/objects/batch"
    payload = {
        "operation": "download",
        "transfers": ["basic"],
        "objects": [{"oid": oid, "size": size}],
        "hash_algo": "sha256",
    }
    request_headers = {
        "Accept": "application/vnd.git-lfs+json",
        "Content-Type": "application/vnd.git-lfs+json",
        "User-Agent": "galaxian-lfs-auth-preflight",
    }
    request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(
        batch_url,
        data=json.dumps(payload).encode("utf-8"),
        headers=request_headers,
        method="POST",
    )

    print("LFS AUTH TEST: posting one-object batch request (credentials hidden)")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status = response.status
            body = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = exc.read()
    except Exception as exc:
        fail(f"batch request could not complete ({type(exc).__name__})")

    try:
        result = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        fail(f"batch endpoint returned HTTP {status} with a non-JSON response")

    if status != 200:
        message = result.get("message", "no server message")
        request_id = result.get("request_id")
        suffix = f"; request_id={request_id}" if request_id else ""
        fail(f"GitHub LFS batch API returned HTTP {status}: {message}{suffix}")

    objects = result.get("objects", [])
    if not objects:
        fail("batch API returned HTTP 200 but no objects")
    obj = objects[0]
    error = obj.get("error")
    if error:
        fail(f"batch API authorized the request, but object response was {error.get('code')}: {error.get('message')}")

    has_download_action = isinstance(obj.get("actions"), dict) and "download" in obj["actions"]
    if not has_download_action:
        fail("batch API authorized the request but supplied no download action")
    print("LFS AUTH TEST: PASS — GitHub accepted the SSH-issued authorization for the vendor LFS object")


if __name__ == "__main__":
    main()
