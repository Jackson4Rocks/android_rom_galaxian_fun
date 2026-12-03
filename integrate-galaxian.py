#!/usr/bin/env python3
"""Prepare the synced Galaxian tree for Lunaris 16.2."""

from pathlib import Path
import os
import re
import sys
import py_compile


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"ERROR: {message}")


def replace_once(text: str, old: str, new: str, label: str) -> str:
    if new in text:
        return text
    require(old in text, f"could not find {label}")
    return text.replace(old, new, 1)


def main() -> None:
    require(len(sys.argv) == 2, "usage: integrate-galaxian.py <android-source-root>")
    root = Path(sys.argv[1]).resolve()
    device = root / "device/nothing/Galaxian"
    android_products = device / "AndroidProducts.mk"
    product_mk = device / "lineage_Galaxian.mk"
    device_mk = device / "device.mk"
    board_config = device / "BoardConfig.mk"
    product_prop = device / "product.prop"
    extract_files = device / "extract-files.py"
    camera = root / "packages/apps/NTCamera"
    gallery = root / "packages/apps/NTGallery"

    for path in (android_products, product_mk, device_mk, board_config, product_prop, extract_files,
                 camera / "NTCamera.mk", camera / "ntcam_extract.py",
                 camera / "nt-fwk/Android.bp", gallery / "NTGallery.apk"):
        require(path.is_file(), f"required source file missing: {path}")

    # Dolby is intentionally not part of the Lunaris build.
    text = device_mk.read_text()
    text = text.replace(
        "# Dolby\n$(call inherit-product, vendor/sony/dolby/setup.mk)\n",
        "",
    )
    require("vendor/sony/dolby/setup.mk" not in text,
            "Dolby include remains in device.mk")

    # Use the separate NTCamera product glue.
    camera_include = (
        "$(call inherit-product-if-exists, "
        "packages/apps/NTCamera/NTCamera.mk)"
    )
    if camera_include not in text:
        text = text.rstrip() + "\n\n# Nothing Camera port\n" + camera_include + "\n"

    # NTCamera.mk owns the APU permission copy rule; remove the duplicate.
    text, removed = re.subn(
        r"(?m)^PRODUCT_COPY_FILES \+= \\\n"
        r"    \$\(DEVICE_PATH\)/configs/permissions/mediatek-apu-gid\.xml:"
        r"\$\(TARGET_COPY_OUT_SYSTEM\)/etc/permissions/mediatek-apu-gid\.xml\n",
        "",
        text,
        count=1,
    )
    require(
        "$(DEVICE_PATH)/configs/permissions/mediatek-apu-gid.xml" not in text,
        "legacy APU permission copy rule remains",
    )
    device_mk.write_text(text)

    # Publish the Lunaris 16.2 product choices using the release-config suffix
    # documented by Lunaris: lineage_<codename>-bp4a-user.
    lunch_user = "lineage_Galaxian-bp4a-user"
    lunch_userdebug = "lineage_Galaxian-bp4a-userdebug"
    products = android_products.read_text()
    require(
        "$(LOCAL_DIR)/lineage_Galaxian.mk" in products,
        "AndroidProducts.mk does not register lineage_Galaxian.mk",
    )
    if "COMMON_LUNCH_CHOICES" not in products:
        products = products.rstrip() + (
            "\n\nCOMMON_LUNCH_CHOICES := \\\n"
            f"    {lunch_user} \\\n"
            f"    {lunch_userdebug}\n"
        )
    else:
        require(lunch_user in products, "Lunaris user lunch choice is missing")
        require(lunch_userdebug in products, "Lunaris userdebug lunch choice is missing")
    android_products.write_text(products)

    # Lunaris 3.13 / Android 16 GMS build.
    gms_line = "WITH_GMS := true"
    product_make = product_mk.read_text()
    if gms_line not in product_make.splitlines():
        product_anchor = "PRODUCT_MODEL := A001T"
        product_make = replace_once(
            product_make,
            product_anchor,
            product_anchor + "\\n\\n# Include Google Mobile Services\\n" + gms_line,
            "Galaxian product model/GMS insertion point",
        )
    product_mk.write_text(product_make)

    # NTCamera policy and VINTF fragments must follow the MediaTek policy include.
    board = board_config.read_text()
    anchor = (
        "BOARD_VENDOR_SEPOLICY_DIRS += "
        "$(DEVICE_PATH)/sepolicy/vendor-post\n"
    )
    additions = (
        anchor
        + "\n# Nothing Camera port\n"
        + "BOARD_VENDOR_SEPOLICY_DIRS += packages/apps/NTCamera/sepolicy/vendor\n"
        + "BOARD_VENDOR_SEPOLICY_DIRS += packages/apps/NTCamera/sepolicy/vendor-post\n"
        + "DEVICE_FRAMEWORK_COMPATIBILITY_MATRIX_FILE += "
        "packages/apps/NTCamera/vintf/framework_compatibility_matrix.xml\n"
    )
    if "packages/apps/NTCamera/sepolicy/vendor" not in board:
        board = replace_once(board, anchor, additions, "BoardConfig sepolicy insertion point")
    board_config.write_text(board)

    # The device tree and NTCamera repo ship byte-identical nt-fwk and
    # MtkApuPermission modules. Keep the package-owned definitions only.
    duplicates = (
        device / "nt-fwk/Android.bp",
        device / "MtkApuPermission/Android.bp",
    )
    for old_bp in duplicates:
        if old_bp.is_file():
            disabled = old_bp.with_name("Android.bp.disabled")
            if disabled.exists():
                old_bp.unlink()
            else:
                old_bp.rename(disabled)
        require(not old_bp.exists(), f"duplicate Soong module still enabled: {old_bp}")

    # Add the requested Lunaris maintainer property to TARGET_PRODUCT_PROP.
    prop_line = "ro.lunaris.maintainer=Jackson4Rocks"
    props = product_prop.read_text()
    props = "\n".join(
        line for line in props.splitlines()
        if not line.startswith("ro.lunaris.maintainer=")
    )
    product_prop.write_text(props.rstrip() + "\n" + prop_line + "\n")

    # Use the separately synced Nothing Gallery APK.
    extract = extract_files.read_text()
    old_gallery = (
        "    prebuilt = os.path.join(\n"
        "        ctx.module_dir, 'blob-patches/ntgallery/NTGallery.apk'\n"
        "    )"
    )
    new_gallery = (
        "    prebuilt = os.path.abspath(os.path.join(\n"
        "        ctx.module_dir, '../../../packages/apps/NTGallery/NTGallery.apk'\n"
        "    ))"
    )
    extract = replace_once(extract, old_gallery, new_gallery, "NTGallery prebuilt path")

    # Use NTCamera's extraction helper and its full patch set.
    if "from ntcam_extract import ntcam_max_digital_zoom" not in extract:
        extract = replace_once(
            extract,
            "import shutil\n",
            "import shutil\n"
            "import sys\n\n"
            "ntcamera_helper_dir = os.path.abspath(os.path.join(\n"
            "    os.path.dirname(__file__), '../../../packages/apps/NTCamera'\n"
            "))\n"
            "if ntcamera_helper_dir not in sys.path:\n"
            "    sys.path.insert(0, ntcamera_helper_dir)\n"
            "from ntcam_extract import ntcam_max_digital_zoom\n",
            "extract-files import section",
        )

    extract = extract.replace(
        ".apktool_patch('blob-patches/ntcam-patches')",
        ".apktool_patch('../../../packages/apps/NTCamera/patches')",
    )
    require(
        ".apktool_patch('../../../packages/apps/NTCamera/patches')" in extract,
        "NTCamera package patch path was not installed",
    )

    fixup_anchor = (
        "    'system_ext/priv-app/NTCamera/NTCamera.apk': blob_fixup()\n"
    )
    zoom_fixup = (
        "    'vendor/lib64/mt6878/libmtkcam_metastore.so': blob_fixup()\n"
        "        .call(ntcam_max_digital_zoom),\n"
    )
    if zoom_fixup not in extract:
        extract = replace_once(extract, fixup_anchor, zoom_fixup + fixup_anchor,
                               "NTCamera blob fixup insertion point")

    extract_files.write_text(extract)
    py_compile.compile(str(extract_files), doraise=True)

    checks = {
        "Dolby include removed": "vendor/sony/dolby/setup.mk" not in device_mk.read_text(),
        "NTCamera product glue": camera_include in device_mk.read_text(),
        "APU permission copy is not duplicated": (
            "$(DEVICE_PATH)/configs/permissions/mediatek-apu-gid.xml"
            not in device_mk.read_text()
        ),
        "NTCamera vendor sepolicy": (
            "packages/apps/NTCamera/sepolicy/vendor" in board_config.read_text()
        ),
        "NTCamera post-vendor sepolicy": (
            "packages/apps/NTCamera/sepolicy/vendor-post" in board_config.read_text()
        ),
        "NTCamera VINTF": (
            "packages/apps/NTCamera/vintf/framework_compatibility_matrix.xml"
            in board_config.read_text()
        ),
        "Lunaris maintainer property": (
            prop_line in product_prop.read_text().splitlines()
        ),
        "NTGallery external APK": new_gallery in extract_files.read_text(),
        "NTCamera helper": (
            "from ntcam_extract import ntcam_max_digital_zoom"
            in extract_files.read_text()
        ),
        "NTCamera extraction patches": (
            ".apktool_patch('../../../packages/apps/NTCamera/patches')"
            in extract_files.read_text()
        ),
        "NTCamera HAL zoom fixup": zoom_fixup.strip() in extract_files.read_text(),
        "duplicate nt-fwk module disabled": not duplicates[0].exists(),
        "duplicate APU module disabled": not duplicates[1].exists(),
        "extract-files.py syntax": True,
        "Lunaris user lunch target": lunch_user in android_products.read_text(),
        "Lunaris userdebug lunch target": lunch_userdebug in android_products.read_text(),
        "Lunaris GMS build enabled": gms_line in product_mk.read_text().splitlines(),
    }
    for label, ok in checks.items():
        print(f"{'OK' if ok else 'FAIL'}  {label}")
    require(all(checks.values()), "one or more Galaxian integration checks failed")
    print("Galaxian integration preparation completed.")


if __name__ == "__main__":
    main()
