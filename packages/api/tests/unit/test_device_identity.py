"""Tests for device identity: boot props, runtime env, cpuinfo, proxy wiring."""

import base64
import random
from pathlib import Path
from unittest.mock import MagicMock, patch

import docker.errors
import pytest

from src.services import device_identity as di
from src.services.fingerprint_service import FingerprintService

S24 = {
    "model": "SM-S928B",
    "brand": "samsung",
    "manufacturer": "Samsung",
    "product": "dm3q",
    "device": "dm3q",
    "build_fingerprint": "samsung/dm3qxxx/dm3q:14/UP1A.231005.007/S928BXXU1AWLA:user/release-keys",
    "build_id": "UP1A.231005.007",
    "build_incremental": "S928BXXU1AWLA",
    "hardware": "qcom",
    "board": "kalama",
    "platform": "sm8550",
    "bootloader": "S928BXXU1AWLA",
    "serial": "R5CR1234567890",
    "android_id": "0123456789abcdef",
    "supported_abis": ["arm64-v8a", "armeabi-v7a", "armeabi"],
    "timezone": "Asia/Shanghai",
    "locale": "zh_CN",
}

def _find_catalog() -> Path | None:
    """config/fingerprints/devices.json, wherever the tests run from (repo or image)."""
    here = Path(__file__).resolve()
    for base in [*here.parents, Path.cwd()]:
        candidate = base / "config" / "fingerprints" / "devices.json"
        if candidate.exists():
            return candidate
    return None


CATALOG = _find_catalog()


@pytest.fixture(autouse=True)
def _catalog(monkeypatch):
    from src.config import settings

    if CATALOG is None:
        pytest.skip("device catalog not available in this environment")
    monkeypatch.setattr(settings, "fingerprints_path", str(CATALOG))


MOBILE_US = {"type": "socks5", "host": "mobile.example.net", "port": 1080, "country": "us", "carrier": "att"}


class TestBootProps:
    def test_identity_set_on_every_partition(self):
        props = di.build_boot_props(S24)
        for part in di.PARTITIONS:
            assert props[f"ro.product.{part}model"] == "SM-S928B"
            assert props[f"ro.product.{part}brand"] == "samsung"
        assert props["ro.build.fingerprint"] == S24["build_fingerprint"]
        assert props["ro.vendor.build.fingerprint"] == S24["build_fingerprint"]
        assert props["ro.serialno"] == "R5CR1234567890"

    def test_never_touches_hal_selectors_or_emulator_markers(self):
        props = di.build_boot_props(S24, host_arch="aarch64", hide_debug=True)
        assert "ro.hardware" not in props
        assert "ro.boot.hardware" not in props
        assert "ro.kernel.qemu" not in props

    def test_reports_the_android_release_actually_running(self):
        props = di.build_boot_props({**S24, "android_version": "13", "sdk_version": "33"})
        assert props["ro.build.version.release"] == di.IMAGE_ANDROID_VERSION
        assert props["ro.build.version.sdk"] == di.IMAGE_SDK_VERSION
        assert props["ro.build.type"] == "user"
        assert props["ro.build.tags"] == "release-keys"

    def test_arm_abis_only_claimed_on_arm_hosts(self):
        assert "ro.product.cpu.abilist" not in di.build_boot_props(S24, host_arch="x86_64")
        arm = di.build_boot_props(S24, host_arch="aarch64")
        assert arm["ro.product.cpu.abilist"] == "arm64-v8a,armeabi-v7a,armeabi"
        assert arm["ro.product.cpu.abilist64"] == "arm64-v8a"

    def test_debug_props_only_when_enabled(self):
        assert "ro.debuggable" not in di.build_boot_props(S24)
        assert di.build_boot_props(S24, hide_debug=True)["ro.debuggable"] == "0"

    def test_args_keep_spaces_as_single_arguments(self):
        args = di.boot_props_to_args({"ro.a": "1", "ro.product.model": "Pixel 8", "ro.c": "", "ro.d": "x\ny"})
        assert args == ["ro.a=1", "ro.product.model=Pixel 8"]


class TestGeoAndCarrier:
    def test_carrier_from_proxy(self):
        assert di.resolve_carrier(MOBILE_US).mcc_mnc == "310410"
        assert di.resolve_carrier({"country": "br"}).name == "VIVO"
        assert di.resolve_carrier({"type": "socks5"}) is None
        assert di.resolve_carrier(None) is None

    def test_proxy_country_overrides_device_timezone_and_locale(self):
        tz, locale = di.resolve_geo(S24, MOBILE_US, random.Random(1))
        assert tz in di.GEO["us"][0]
        assert locale == "en_US"

    def test_explicit_proxy_timezone_wins(self):
        tz, _ = di.resolve_geo(S24, {**MOBILE_US, "timezone": "America/Chicago"})
        assert tz == "America/Chicago"

    def test_no_proxy_keeps_device_values(self):
        assert di.resolve_geo(S24, None) == ("Asia/Shanghai", "zh_CN")

    def test_runtime_env_carries_sim_and_region(self):
        env = di.build_runtime_env(S24, MOBILE_US, random.Random(1))
        assert env["MD_CARRIER_MCCMNC"] == "310410"
        assert env["MD_CARRIER_NAME"] == "AT&T"
        assert env["MD_LOCALE"] == "en-US"
        assert env["MD_ANDROID_ID"] == "0123456789abcdef"
        assert env["MD_RIL_IMPL"] == "Qualcomm RIL 1.0"
        assert 55 <= int(env["MD_BATTERY_START"]) <= 95


class TestCpuinfo:
    def test_snapdragon_8_gen_2_layout(self):
        text = di.render_cpuinfo("sm8550")
        assert text.count("processor\t:") == 8
        assert "CPU part\t: 0xd4e" in text  # Cortex-X3 prime core
        assert text.rstrip().endswith("Hardware\t: Qualcomm Technologies, Inc SM8550")
        assert "Intel" not in text and "Xeon" not in text

    def test_every_catalog_platform_has_cpuinfo(self):
        fs = FingerprintService()
        assert len(fs.get_all_fingerprints()) >= 20
        missing = {f["platform"] for f in fs.get_all_fingerprints() if not di.render_cpuinfo(f["platform"])}
        assert not missing

    def test_unknown_platform(self):
        assert di.render_cpuinfo("unknown") is None


class TestFingerprintService:
    def test_complete_fills_from_catalog_and_pins_ids(self):
        fs = FingerprintService()
        sparse = {"model": "SM-S928B", "brand": "samsung", "manufacturer": "Samsung"}
        done = fs.complete_fingerprint(sparse)
        assert done["build_id"] and done["platform"] == "sm8550"
        assert len(done["android_id"]) == 16 and done["serial"]
        # IDs already present are kept, so a phone never changes identity.
        assert fs.complete_fingerprint(done)["android_id"] == done["android_id"]
        assert fs.complete_fingerprint(done)["serial"] == done["serial"]

    def test_env_includes_cpuinfo_and_runtime(self):
        fs = FingerprintService()
        env = fs.fingerprint_to_env(S24, MOBILE_US)
        assert "Qualcomm" in base64.b64decode(env["MD_CPUINFO_B64"]).decode()
        assert env["DEVICE_WIDTH"]
        assert env["MD_CARRIER_MCCMNC"] == "310410"

    def test_random_fingerprints_match_image_release(self):
        fs = FingerprintService()
        for _ in range(30):
            assert fs.generate_random_fingerprint()["android_version"] == di.IMAGE_ANDROID_VERSION


def _docker_service():
    with patch("docker.from_env") as from_env:
        client = MagicMock()
        from_env.return_value = client
        client.containers.list.return_value = []
        client.containers.get.side_effect = docker.errors.NotFound("nope")
        client.info.return_value = {"Architecture": "aarch64"}
        net = MagicMock()
        net.attrs = {"IPAM": {"Config": [{"Subnet": "172.30.0.0/16"}]}}
        client.networks.get.return_value = net
        from src.services.docker_service import DockerService

        return DockerService(FingerprintService()), client


@pytest.mark.asyncio
class TestProxyWiring:
    async def test_mode_selection(self):
        from src.services.docker_service import DockerService

        assert DockerService.proxy_mode(None) == "none"
        assert DockerService.proxy_mode({"type": "none"}) == "none"
        assert DockerService.proxy_mode(MOBILE_US) == "tunnel"
        assert DockerService.proxy_mode({**MOBILE_US, "type": "http"}) == "system"
        assert DockerService.proxy_mode({**MOBILE_US, "type": "http", "mode": "tunnel"}) == "system"
        assert DockerService.proxy_mode({**MOBILE_US, "mode": "system"}) == "system"

    async def test_tunnel_routes_whole_phone_through_sidecar(self):
        service, client = _docker_service()
        sidecar, android = MagicMock(), MagicMock()
        sidecar.id, sidecar.name, android.id = "side-id", "mdnet-p1", "android-id"
        client.containers.run.side_effect = [sidecar, android]
        proxy = {**MOBILE_US, "username": "user", "password": "p@ss:word"}

        await service.create_container("p1", "Phone 1", S24, proxy)

        side_call, android_call = client.containers.run.call_args_list
        side_kwargs = side_call.kwargs
        assert side_call.args[0].startswith("xjasonlyu/tun2socks")
        assert side_kwargs["environment"]["PROXY"] == "socks5://user:p%40ss%3Aword@mobile.example.net:1080"
        assert side_kwargs["environment"]["TUN_EXCLUDED_ROUTES"] == "172.30.0.0/16"
        assert "blackhole" in side_kwargs["environment"]["EXTRA_COMMANDS"]
        assert side_kwargs["ports"] == {"5555/tcp": 5555}

        a = android_call.kwargs
        assert a["network_mode"] == "container:side-id"
        assert "ports" not in a and "network" not in a
        assert "PROXY_HOST" not in a["environment"]
        assert "ro.product.model=SM-S928B" in a["command"]
        assert "ro.product.cpu.abilist=arm64-v8a,armeabi-v7a,armeabi" in a["command"]
        assert a["labels"]["mobiledroid.network_container"] == "mdnet-p1"

    async def test_http_proxy_falls_back_to_system_mode(self):
        service, client = _docker_service()
        client.containers.run.return_value = MagicMock(id="android-id")
        await service.create_container("p2", "Phone 2", S24, {**MOBILE_US, "type": "http"})
        assert client.containers.run.call_count == 1
        kwargs = client.containers.run.call_args.kwargs
        assert kwargs["environment"]["PROXY_HOST"] == "mobile.example.net"
        assert kwargs["network"] and kwargs["ports"] == {"5555/tcp": 5555}

    async def test_snapshot_restore_keeps_proxy(self):
        service, client = _docker_service()
        sidecar = MagicMock(id="side", name="mdnet-p3")
        client.containers.run.side_effect = [sidecar, MagicMock(id="a")]
        assert await service.start_from_snapshot("p3", S24, "snap:1", MOBILE_US)
        android_call = client.containers.run.call_args_list[1]
        assert android_call.args[0] == "snap:1"
        assert android_call.kwargs["network_mode"] == "container:side"
