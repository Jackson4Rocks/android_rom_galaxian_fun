#!/usr/bin/env python3
"""Download public Git LFS objects through GitHub's Batch API and verify them."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

REPOSITORY = "Nothing-Phone-3a-Lite/proprietary_vendor_nothing_Galaxian"
BATCH_ENDPOINT = (
    "https://github.com/" + REPOSITORY + ".git/info/lfs/objects/batch"
)
CHUNK_SIZE = 1024 * 1024
BATCH_SIZE = 100


def run_git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.stdout.strip()


def read_pointer(path: str) -> tuple[str, int]:
    raw = subprocess.run(
        ["git", "show", "HEAD:" + path],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"Invalid LFS pointer encoding: {path}") from exc

    if not lines or lines[0] != "version https://git-lfs.github.com/spec/v1":
        raise RuntimeError(f"Expected a Git LFS pointer in HEAD: {path}")

    fields: dict[str, str] = {}
    for line in lines[1:]:
        key, separator, value = line.partition(" ")
        if separator:
            fields[key] = value.strip()

    oid = fields.get("oid", "")
    size_text = fields.get("size", "")
    if not oid.startswith("sha256:") or not size_text.isdigit():
        raise RuntimeError(f"Malformed Git LFS pointer: {path}")

    return oid.split(":", 1)[1], int(size_text)


def post_batch(objects: list[dict[str, object]]) -> list[dict]:
    payload = {
        "operation": "download",
        "transfers": ["basic"],
        "objects": objects,
        "hash_algo": "sha256",
    }
    request = urllib.request.Request(
        BATCH_ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/vnd.git-lfs+json",
            "Content-Type": "application/vnd.git-lfs+json",
            "User-Agent": "galaxian-public-lfs-hydrator",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            status = response.status
            body = response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            details = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            details = {}
        message = details.get("message", "no server message")
        request_id = details.get("request_id")
        suffix = f"; request_id={request_id}" if request_id else ""
        raise RuntimeError(
            f"GitHub LFS batch request returned HTTP {exc.code}: {message}{suffix}"
        ) from exc

    try:
        result = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("GitHub LFS batch response was not valid JSON") from exc

    if status != 200 or not isinstance(result.get("objects"), list):
        raise RuntimeError("GitHub LFS batch response did not contain an object list")
    return result["objects"]


def download_object(oid: str, expected_size: int, action: dict, git_dir: Path) -> None:
    href = action.get("href")
    headers = action.get("header", {})
    if not isinstance(href, str) or not href.startswith("https://"):
        raise RuntimeError(f"GitHub returned an invalid HTTPS download action for {oid[:12]}")
    if not isinstance(headers, dict):
        raise RuntimeError(f"GitHub returned invalid download headers for {oid[:12]}")

    object_path = git_dir / "lfs" / "objects" / oid[:2] / oid[2:4] / oid
    object_path.parent.mkdir(parents=True, exist_ok=True)

    if object_path.is_file():
        digest = hashlib.sha256()
        actual_size = 0
        with object_path.open("rb") as existing:
            while True:
                chunk = existing.read(CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
                actual_size += len(chunk)
        if digest.hexdigest() == oid and actual_size == expected_size:
            print(f"Already cached: {oid[:12]} ({actual_size} bytes)")
            return
        object_path.unlink()

    request = urllib.request.Request(
        href,
        headers={str(key): str(value) for key, value in headers.items()},
        method="GET",
    )
    temp_dir = git_dir / "lfs" / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    digest = hashlib.sha256()
    actual_size = 0

    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=temp_dir, prefix=oid + ".", delete=False
        ) as temporary:
            temp_name = temporary.name
            try:
                with urllib.request.urlopen(request, timeout=120) as response:
                    while True:
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        temporary.write(chunk)
                        digest.update(chunk)
                        actual_size += len(chunk)
            except urllib.error.HTTPError as exc:
                raise RuntimeError(
                    f"GitHub LFS object download returned HTTP {exc.code} for {oid[:12]}"
                ) from exc

        if actual_size != expected_size:
            raise RuntimeError(
                f"Size mismatch for {oid[:12]}: expected {expected_size}, got {actual_size}"
            )
        if digest.hexdigest() != oid:
            raise RuntimeError(f"SHA-256 mismatch for downloaded object {oid[:12]}")

        os.replace(temp_name, object_path)
        temp_name = None
        print(f"Downloaded and verified: {oid[:12]} ({actual_size} bytes)")
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def main() -> None:
    paths = [line for line in run_git("lfs", "ls-files", "-n").splitlines() if line]
    if not paths:
        print("No Git LFS objects are tracked by this vendor repository.")
        return

    path_objects: dict[str, tuple[str, int]] = {}
    for path in paths:
        path_objects[path] = read_pointer(path)

    unique_objects = sorted(
        {oid: size for oid, size in path_objects.values()}.items()
    )
    print(
        f"GitHub public LFS hydration: {len(unique_objects)} unique object(s), "
        f"{len(path_objects)} tracked path(s)"
    )

    response_by_oid: dict[str, dict] = {}
    for offset in range(0, len(unique_objects), BATCH_SIZE):
        batch = unique_objects[offset : offset + BATCH_SIZE]
        requested = [{"oid": oid, "size": size} for oid, size in batch]
        for obj in post_batch(requested):
            oid = obj.get("oid")
            if isinstance(oid, str):
                response_by_oid[oid] = obj

    git_dir_text = run_git("rev-parse", "--git-dir")
    git_dir = Path(git_dir_text)
    if not git_dir.is_absolute():
        git_dir = (Path.cwd() / git_dir).resolve()

    for oid, size in unique_objects:
        obj = response_by_oid.get(oid)
        if not obj:
            raise RuntimeError(f"GitHub omitted requested LFS object {oid[:12]}")
        if obj.get("error"):
            error = obj["error"]
            raise RuntimeError(
                f"GitHub rejected LFS object {oid[:12]}: "
                f"{error.get('message', 'unknown object error')}"
            )
        actions = obj.get("actions")
        action = actions.get("download") if isinstance(actions, dict) else None
        if not isinstance(action, dict):
            raise RuntimeError(f"GitHub provided no download action for {oid[:12]}")
        download_object(oid, size, action, git_dir)

    subprocess.run(["git", "lfs", "checkout"], check=True)

    for path, (oid, expected_size) in path_objects.items():
        file_path = Path(path)
        if not file_path.is_file():
            raise RuntimeError(f"Git LFS checkout did not materialize: {path}")
        digest = hashlib.sha256()
        actual_size = 0
        with file_path.open("rb") as source:
            while True:
                chunk = source.read(CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
                actual_size += len(chunk)
        if actual_size != expected_size or digest.hexdigest() != oid:
            raise RuntimeError(f"Post-checkout verification failed: {path}")
        print(f"Verified worktree file: {path}")

    print("PUBLIC_LFS_HYDRATION_OK")


if __name__ == "__main__":
    main()
