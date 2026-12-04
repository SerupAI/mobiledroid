"""Device identity builder.

Turns a stored fingerprint (plus the profile's proxy) into what a redroid
container actually needs at boot:

* ``build_boot_props``   -> ``ro.*`` overrides passed as init arguments. redroid
  applies these before ``build.prop`` is read, which is the only reliable way
  to change read-only properties (``setprop`` cannot change an ``ro.*`` value
  once ``build.prop`` has set it).
* ``build_runtime_env``  -> values for the post-boot script (carrier/SIM,
  timezone, locale, Android ID, battery, ...). Android init starts services
  with an empty environment, so these are written to a file by the container
  entrypoint instead of being read from ``$ENV`` inside Android.
* ``render_cpuinfo``     -> a ``/proc/cpuinfo`` matching the spoofed SoC, so the
  host CPU (Xeon / EPYC / Graviton) is not what apps read.

Everything here is pure and side-effect free so it can be unit tested without
Docker.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

# The Android release baked into the redroid image. Claiming a different
# release than the one actually running is an easy inconsistency to detect
# (API behaviour vs. reported SDK), so profiles are always reported as this.
IMAGE_ANDROID_VERSION = "14"
IMAGE_SDK_VERSION = "34"

PARTITIONS = ("", "system.", "vendor.", "product.", "odm.", "system_ext.", "bootimage.")


# --------------------------------------------------------------------------
# Carriers / geography
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Carrier:
    key: str
    name: str
    mcc_mnc: str
    country: str  # ISO 3166-1 alpha-2, lower case


CARRIERS: dict[str, Carrier] = {
    c.key: c
    for c in (
        # United States
        Carrier("tmobile", "T-Mobile", "310260", "us"),
        Carrier("att", "AT&T", "310410", "us"),
        Carrier("verizon", "Verizon", "311480", "us"),
        # Canada
        Carrier("rogers", "Rogers", "302720", "ca"),
        Carrier("bell", "Bell", "302610", "ca"),
        Carrier("telus", "TELUS", "302220", "ca"),
        # United Kingdom
        Carrier("ee", "EE", "23430", "gb"),
        Carrier("vodafone_uk", "Vodafone UK", "23415", "gb"),
        Carrier("o2_uk", "O2 - UK", "23410", "gb"),
        # Brazil
        Carrier("vivo_br", "VIVO", "72410", "br"),
        Carrier("claro_br", "Claro BR", "72405", "br"),
        Carrier("tim_br", "TIM", "72402", "br"),
    )
}

# Default carrier per country when the proxy does not say which one it is.
DEFAULT_CARRIER = {"us": "tmobile", "ca": "rogers", "gb": "ee", "br": "vivo_br"}

# country -> (timezones to pick from, locale)
GEO: dict[str, tuple[tuple[str, ...], str]] = {
    "us": (
        ("America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles"),
        "en_US",
    ),
    "ca": (("America/Toronto", "America/Vancouver", "America/Edmonton"), "en_CA"),
    "gb": (("Europe/London",), "en_GB"),
    "br": (("America/Sao_Paulo",), "pt_BR"),
}


def resolve_carrier(proxy: dict[str, Any] | None) -> Carrier | None:
    """Pick the SIM carrier that matches the profile's proxy.

    A mobile proxy exits through a real carrier's network; the SIM the phone
    reports should be that same carrier. ``proxy.carrier`` wins, otherwise the
    country default is used. Returns None when nothing is known.
    """
    if not proxy:
        return None
    key = (proxy.get("carrier") or "").lower().strip()
    if key in CARRIERS:
        return CARRIERS[key]
    country = (proxy.get("country") or "").lower().strip()
    if country in DEFAULT_CARRIER:
        return CARRIERS[DEFAULT_CARRIER[country]]
    return None


def resolve_geo(
    fingerprint: dict[str, Any], proxy: dict[str, Any] | None, rng: random.Random | None = None
) -> tuple[str, str]:
    """Return (timezone, locale) consistent with the proxy's country.

    A profile whose IP is in Texas but whose clock says Asia/Shanghai is an
    obvious mismatch, so the proxy country overrides the device default. An
    explicit ``proxy.timezone`` wins over the country default.
    """
    rng = rng or random.Random()
    tz = fingerprint.get("timezone") or "America/New_York"
    locale = fingerprint.get("locale") or "en_US"
    if not proxy:
        return tz, locale

    country = (proxy.get("country") or "").lower().strip()
    carrier = resolve_carrier(proxy)
    if not country and carrier:
        country = carrier.country

    if country in GEO:
        zones, geo_locale = GEO[country]
        if proxy.get("timezone"):
            tz = proxy["timezone"]
        elif tz not in zones:
            tz = rng.choice(zones)
        locale = geo_locale
    elif proxy.get("timezone"):
        tz = proxy["timezone"]
    return tz, locale


# --------------------------------------------------------------------------
# CPU
# --------------------------------------------------------------------------

# ARM core part numbers (MIDR) per SoC, ordered by CPU index (little -> big).
# (implementer, part, variant, revision)
_A510 = ("0x41", "0xd46", "0x1", "1")
_A520 = ("0x41", "0xd80", "0x0", "1")
_A55 = ("0x41", "0xd05", "0x1", "0")
_A76 = ("0x41", "0xd0b", "0x4", "0")
_A78 = ("0x41", "0xd41", "0x1", "1")
_A710 = ("0x41", "0xd47", "0x2", "0")
_A715 = ("0x41", "0xd4d", "0x0", "0")
_A720 = ("0x41", "0xd81", "0x0", "1")
_X1 = ("0x41", "0xd44", "0x1", "0")
_X2 = ("0x41", "0xd48", "0x2", "0")
_X3 = ("0x41", "0xd4e", "0x0", "0")
_X4 = ("0x41", "0xd82", "0x0", "1")

SOCS: dict[str, dict[str, Any]] = {
    "sm8650": {"hardware": "Qualcomm Technologies, Inc SM8650", "cores": [_A520] * 2 + [_A720] * 5 + [_X4]},
    "sm8550": {"hardware": "Qualcomm Technologies, Inc SM8550", "cores": [_A510] * 3 + [_A715] * 2 + [_A710] * 2 + [_X3]},
    "sm8450": {"hardware": "Qualcomm Technologies, Inc SM8450", "cores": [_A510] * 4 + [_A710] * 3 + [_X2]},
    "gs101": {"hardware": "Tensor", "cores": [_A55] * 4 + [_A76] * 2 + [_X1] * 2},
    "gs201": {"hardware": "Tensor G2", "cores": [_A55] * 4 + [_A78] * 2 + [_X1] * 2},
    "zuma": {"hardware": "Tensor G3", "cores": [_A510] * 4 + [_A715] * 4 + [_X3]},
    "exynos2100": {"hardware": "Samsung Exynos 2100", "cores": [_A55] * 4 + [_A78] * 3 + [_X1]},
    "exynos1380": {"hardware": "Samsung Exynos 1380", "cores": [_A55] * 4 + [_A78] * 4},
    "mt6985": {"hardware": "MT6985", "cores": [_A510] * 4 + [_A715] * 3 + [_X3]},
    "kirin9000s": {"hardware": "Hisilicon Kirin 9000S", "cores": [_A510] * 4 + [_A78] * 3 + [_X1]},
}

_FEATURES = (
    "fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid "
    "asimdrdm jscvt fcma lrcpc dcpop sha3 sm3 sm4 asimddp sha512 asimdfhm dit "
    "uscat ilrcpc flagm ssbs sb paca pacg dcpodp flagm2 frint i8mm bf16 bti"
)


def render_cpuinfo(platform: str) -> str | None:
    """Render an ARM64 /proc/cpuinfo for a known SoC, else None."""
    soc = SOCS.get((platform or "").lower())
    if not soc:
        return None
    blocks = []
    for idx, (impl, part, variant, rev) in enumerate(soc["cores"]):
        blocks.append(
            f"processor\t: {idx}\n"
            f"BogoMIPS\t: 38.40\n"
            f"Features\t: {_FEATURES}\n"
            f"CPU implementer\t: {impl}\n"
            f"CPU architecture: 8\n"
            f"CPU variant\t: {variant}\n"
            f"CPU part\t: {part}\n"
            f"CPU revision\t: {rev}\n"
        )
    return "\n".join(blocks) + f"\nHardware\t: {soc['hardware']}\n"


def ril_impl(platform: str) -> str:
    p = (platform or "").lower()
    if p.startswith("sm"):
        return "Qualcomm RIL 1.0"
    if p.startswith("exynos"):
        return "Samsung RIL v3.0"
    if p in ("gs101", "gs201", "zuma"):
        return "Google RIL 1.0"
    if p.startswith("mt"):
        return "mtk ril 1.0"
    return "android reference-ril 1.0"


# --------------------------------------------------------------------------
# Boot (ro.*) properties
# --------------------------------------------------------------------------


def build_boot_props(
    fingerprint: dict[str, Any],
    *,
    host_arch: str = "x86_64",
    hide_debug: bool = False,
) -> dict[str, str]:
    """Build the ``ro.*`` overrides passed to redroid's init.

    Deliberately NOT overridden:
    * ``ro.hardware`` / ``ro.boot.hardware`` - redroid loads its graphics and
      other HALs by these names; changing them stops the phone from booting.
    * ``ro.kernel.qemu`` - real phones don't have it at all; setting it to "0"
      is itself a tell.
    """
    model = fingerprint.get("model") or ""
    brand = fingerprint.get("brand") or ""
    manufacturer = fingerprint.get("manufacturer") or brand
    product = fingerprint.get("product") or fingerprint.get("device") or ""
    device = fingerprint.get("device") or product
    build_fp = fingerprint.get("build_fingerprint") or ""
    build_id = fingerprint.get("build_id") or ""
    incremental = fingerprint.get("build_incremental") or ""
    display = fingerprint.get("build_display") or build_id
    serial = fingerprint.get("serial") or ""

    props: dict[str, str] = {}

    for part in PARTITIONS:
        if model:
            props[f"ro.product.{part}model"] = model
        if brand:
            props[f"ro.product.{part}brand"] = brand
        if manufacturer:
            props[f"ro.product.{part}manufacturer"] = manufacturer
        if product:
            props[f"ro.product.{part}name"] = product
        if device:
            props[f"ro.product.{part}device"] = device
        if build_fp:
            key = "ro.build.fingerprint" if part == "" else f"ro.{part}build.fingerprint"
            props[key] = build_fp

    if build_id:
        props["ro.build.id"] = build_id
    if display:
        props["ro.build.display.id"] = display
    if incremental:
        props["ro.build.version.incremental"] = incremental
    props["ro.build.type"] = "user"
    props["ro.build.tags"] = "release-keys"
    props["ro.build.version.release"] = IMAGE_ANDROID_VERSION
    props["ro.build.version.release_or_codename"] = IMAGE_ANDROID_VERSION
    props["ro.build.version.sdk"] = IMAGE_SDK_VERSION
    if product and build_id and incremental:
        props["ro.build.description"] = (
            f"{product}-user {IMAGE_ANDROID_VERSION} {build_id} {incremental} release-keys"
        )
    if device:
        props["ro.build.product"] = device

    if fingerprint.get("board"):
        props["ro.product.board"] = fingerprint["board"]
    if fingerprint.get("platform"):
        props["ro.board.platform"] = fingerprint["platform"]
    if fingerprint.get("bootloader"):
        props["ro.bootloader"] = fingerprint["bootloader"]
    if serial:
        props["ro.serialno"] = serial
        props["ro.boot.serialno"] = serial

    # Only claim ARM ABIs when the container really is ARM. On x86 hosts the
    # published redroid image translates ARM apps (libndk_translation) and
    # needs its own abilist to keep working.
    if host_arch in ("aarch64", "arm64"):
        abis = fingerprint.get("supported_abis") or ["arm64-v8a", "armeabi-v7a", "armeabi"]
        props["ro.product.cpu.abi"] = abis[0]
        props["ro.product.cpu.abilist"] = ",".join(abis)
        props["ro.product.cpu.abilist64"] = ",".join(a for a in abis if "64" in a)
        props["ro.product.cpu.abilist32"] = ",".join(a for a in abis if "64" not in a)

    if hide_debug:
        # Off by default: needs testing that adbd still accepts the API's
        # connection on your host before you turn it on.
        props["ro.debuggable"] = "0"
        props["ro.secure"] = "1"
        props["ro.adb.secure"] = "0"

    return props


def boot_props_to_args(props: dict[str, str]) -> list[str]:
    """Format props as redroid init arguments (``key=value``).

    Each prop is its own argv entry (Docker passes the list as-is and the
    entrypoint forwards it with "$@"), so values with spaces such as
    "Pixel 8" or ro.build.description are safe.
    """
    return [f"{k}={v}" for k, v in props.items() if v and "\n" not in v]


# --------------------------------------------------------------------------
# Runtime (post-boot) environment
# --------------------------------------------------------------------------


def build_runtime_env(
    fingerprint: dict[str, Any],
    proxy: dict[str, Any] | None = None,
    rng: random.Random | None = None,
) -> dict[str, str]:
    """Values the post-boot script applies with setprop / settings / dumpsys."""
    rng = rng or random.Random()
    tz, locale = resolve_geo(fingerprint, proxy, rng)
    language, _, region = locale.partition("_")
    env: dict[str, str] = {
        "MD_TIMEZONE": tz,
        "MD_LOCALE": locale.replace("_", "-"),
        "MD_LANGUAGE": language,
        "MD_REGION": region,
        "MD_DEVICE_NAME": fingerprint.get("model") or "",
        "MD_ANDROID_ID": fingerprint.get("android_id") or "",
        "MD_BASEBAND": fingerprint.get("bootloader") or "",
        "MD_RIL_IMPL": ril_impl(fingerprint.get("platform") or ""),
        "MD_BATTERY_START": str(rng.randint(55, 95)),
    }
    carrier = resolve_carrier(proxy)
    if carrier:
        env.update(
            {
                "MD_CARRIER_NAME": carrier.name,
                "MD_CARRIER_MCCMNC": carrier.mcc_mnc,
                "MD_CARRIER_COUNTRY": carrier.country,
            }
        )
    return env
