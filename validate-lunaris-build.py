#!/usr/bin/env python3
"""Validate the complete Lunaris/Galaxian source tree before compiling."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TARGET = "lineage_Galaxian-bp4a-user"
RECOMMENDED_RAM_BYTES = 64 * 1024**3
RECOMMENDED_FREE_DISK_BYTES = 400 * 1024**3
REQUIRED_PATHS = (
    "build/envsetup.sh",
    "build/soong/soong_ui.bash",
    "build/make/core/main.mk",
    "frameworks/base",
    "frameworks/native",
    "system/core",
    "vendor/lineage/config/common_full_phone.mk",
    "vendor/lineage/config/common_mobile_full.mk",
    "vendor/nothing/Galaxian/Galaxian-vendor.mk",
    "device/nothing/Galaxian/AndroidProducts.mk",
    "device/nothing/Galaxian/lineage_Galaxian.mk",
    "device/nothing/Galaxian/product.prop",
)
REQUIRED_TOOLS = (
    "git", "curl", "python3", "make", "gcc", "g++", "zip", "unzip",
    "bc", "bison", "flex", "rsync", "zstd",
)


def read_limit(paths: tuple[str, ...]) -> int | None:
    for item in paths:
        try:
            value = Path(item).read_text().strip()
        except OSError:
            continue
        if value and value != "max":
            try:
                return int(value)
            except ValueError:
                continue
    return None


def memory_limit_bytes() -> int:
    total = 0
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemTotal:"):
            total = int(line.split()[1]) * 1024
            break
    cgroup = read_limit((
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    ))
    if cgroup is not None and cgroup > 0:
        return min(total, cgroup) if total else cgroup
    return total


def cpu_limit() -> float:
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            return max(0.1, int(quota) / int(period))
    except (OSError, ValueError, ZeroDivisionError):
        pass
    try:
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
        period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
        if quota > 0 and period > 0:
            return max(0.1, quota / period)
    except (OSError, ValueError, ZeroDivisionError):
        pass
    return float(os.cpu_count() or 1)


def repo_list(root: Path, all_projects: bool) -> set[str]:
    args = ["repo", "list", "--groups", "all", "-p"]
    if all_projects:
        args.insert(2, "--all")
    result = subprocess.run(
        args, cwd=root, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=True,
    )
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: validate-lunaris-build.py <android-source-root>")
        return 2

    root = Path(sys.argv[1]).resolve()
    print("===== LUNARIS GALAXIAN BUILD TARGET =====")
    print(f"Target: {TARGET}")
    print("Build command: m bacon")
    print("Product: lineage_Galaxian")
    print("Device codename: Galaxian")

    products_file = root / "device/nothing/Galaxian/AndroidProducts.mk"
    product_file = root / "device/nothing/Galaxian/lineage_Galaxian.mk"
    prop_file = root / "device/nothing/Galaxian/product.prop"
    if not products_file.is_file() or not product_file.is_file() or not prop_file.is_file():
        print("ERROR: Galaxian product makefiles or product properties are missing.")
        return 1

    products_text = products_file.read_text()
    product_text = product_file.read_text()
    prop_text = prop_file.read_text().splitlines()
    static_checks = {
        "AndroidProducts.mk registers lineage_Galaxian.mk":
            "$(LOCAL_DIR)/lineage_Galaxian.mk" in products_text,
        "Lunaris BP4A user lunch choice is registered":
            TARGET in products_text,
        "product name matches lunch target":
            "PRODUCT_NAME := lineage_Galaxian" in product_text,
        "device codename matches target":
            "PRODUCT_DEVICE := Galaxian" in product_text,
        "maintainer property is exact":
            "ro.lunaris.maintainer=Jackson4Rocks" in prop_text,
        "GMS is enabled":
            "WITH_GMS := true" in product_text.splitlines(),
    }
    for label, ok in static_checks.items():
        print(f"{'OK' if ok else 'FAIL'}: {label}")
    if not all(static_checks.values()):
        return 1

    ram = memory_limit_bytes()
    disk_free = shutil.disk_usage(root).free
    cpus = cpu_limit()
    print("===== AVAILABLE CIRCLECI BUILD CAPACITY =====")
    print(f"RAM limit: {ram / 1024**3:.1f} GiB (recommended AOSP baseline: 64 GiB)")
    print(f"Free disk: {disk_free / 1024**3:.1f} GiB (recommended AOSP baseline: 400 GiB)")
    print(f"CPU quota: {cpus:.2f} cores")
    if ram < RECOMMENDED_RAM_BYTES:
        print("WARNING: RAM is below the recommended baseline; the kernel may OOM-kill compilation.")
    if disk_free < RECOMMENDED_FREE_DISK_BYTES:
        print("WARNING: Free disk is below the recommended baseline; sync/build may run out of space.")
    print("Resource warnings will NOT cancel the build.")

    blockers: list[str] = []
    missing = [path for path in REQUIRED_PATHS if not (root / path).exists()]
    if missing:
        blockers.append("required Android build source paths are missing")
        for path in missing:
            print(f"MISSING SOURCE: {path}")

    missing_tools = [tool for tool in REQUIRED_TOOLS if shutil.which(tool) is None]
    if missing_tools:
        blockers.append("required host tools are missing")
        for tool in missing_tools:
            print(f"MISSING HOST TOOL: {tool}")

    try:
        manifest_projects = repo_list(root, all_projects=True)
        synced_projects = repo_list(root, all_projects=False)
        not_synced = sorted(manifest_projects - synced_projects)
        print(
            f"Manifest projects checked out: {len(synced_projects)} / "
            f"{len(manifest_projects)}"
        )
        if not_synced:
            blockers.append("the Lunaris manifest is only partially synced")
            print("First missing project paths: " + ", ".join(not_synced[:20]))
            if len(not_synced) > 20:
                print(f"... and {len(not_synced) - 20} more")
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        blockers.append("could not determine repo sync completeness")
        print(f"REPO STATUS ERROR: {type(exc).__name__}")

    if blockers:
        print("===== BUILD CANNOT START: SOURCE/HOST CHECKS FAILED =====")
        for item in blockers:
            print(f"BLOCKED: {item}")
        return 1

    print("===== BUILD READINESS CHECKS PASSED =====")
    print(f"Ready to run lunch {TARGET} && m bacon")
    print("The next CircleCI step will launch the build using the runner's CPU quota.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
