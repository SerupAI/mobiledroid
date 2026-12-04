"""Proxy handling across profile start and hot-apply: none, tunnel, system."""

from unittest.mock import AsyncMock

import pytest

from src.services.profile_service import ProfileService
from src.models.profile import Profile, ProfileStatus

NONE = {"type": "none", "host": None, "port": None, "username": None, "password": None}
SOCKS = {"type": "socks5", "host": "m.example.net", "port": 1080, "username": "u", "password": "p", "country": "us"}
HTTP = {"type": "http", "host": "h.example.net", "port": 8080, "username": None, "password": None}


async def _profile(db, proxy, status=ProfileStatus.RUNNING):
    p = Profile(
        id="p-1",
        name="Phone",
        fingerprint={"model": "Pixel 7", "brand": "google", "manufacturer": "Google"},
        proxy=proxy,
        status=status,
        container_id="c-1",
    )
    db.add(p)
    await db.flush()
    return p


@pytest.mark.asyncio
class TestEffectiveProxy:
    async def test_no_proxy_is_none(self, db_session, mock_docker_service, mock_adb_service):
        svc = ProfileService(db_session, mock_docker_service, mock_adb_service)
        assert await svc._effective_proxy(await _profile(db_session, NONE)) is None

    async def test_empty_proxy_is_none(self, db_session, mock_docker_service, mock_adb_service):
        svc = ProfileService(db_session, mock_docker_service, mock_adb_service)
        assert await svc._effective_proxy(await _profile(db_session, {})) is None

    async def test_manual_proxy_keeps_geo_fields(self, db_session, mock_docker_service, mock_adb_service):
        svc = ProfileService(db_session, mock_docker_service, mock_adb_service)
        assert (await svc._effective_proxy(await _profile(db_session, SOCKS)))["country"] == "us"


@pytest.mark.asyncio
class TestApplyProxy:
    async def test_no_proxy_does_nothing(self, db_session, mock_docker_service, mock_adb_service):
        mock_adb_service.set_proxy = AsyncMock(return_value=True)
        svc = ProfileService(db_session, mock_docker_service, mock_adb_service)
        assert await svc._apply_proxy_settings(await _profile(db_session, NONE))
        mock_adb_service.set_proxy.assert_not_called()

    async def test_tunnel_skips_android_proxy(self, db_session, mock_docker_service, mock_adb_service):
        mock_adb_service.set_proxy = AsyncMock(return_value=True)
        mock_docker_service.get_running_proxy_mode.return_value = "tunnel"
        svc = ProfileService(db_session, mock_docker_service, mock_adb_service)
        assert await svc._apply_proxy_settings(await _profile(db_session, SOCKS))
        mock_adb_service.set_proxy.assert_not_called()

    async def test_http_sets_android_proxy(self, db_session, mock_docker_service, mock_adb_service):
        mock_adb_service.set_proxy = AsyncMock(return_value=True)
        mock_docker_service.get_running_proxy_mode.return_value = "system"
        svc = ProfileService(db_session, mock_docker_service, mock_adb_service)
        assert await svc._apply_proxy_settings(await _profile(db_session, HTTP))
        assert mock_adb_service.set_proxy.call_args.kwargs["host"] == "h.example.net"
