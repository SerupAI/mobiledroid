"""Docker service for managing redroid containers."""

import asyncio
from typing import Any

import docker
from docker.models.containers import Container
import structlog

from src.config import settings
from src.services.fingerprint_service import FingerprintService

logger = structlog.get_logger()


class DockerService:
    """Service for managing Docker containers."""

    def __init__(self, fingerprint_service: FingerprintService):
        self.client = docker.from_env()
        self.fingerprint_service = fingerprint_service
        self._ensure_network()

    def _ensure_network(self) -> None:
        """Ensure the Docker network exists."""
        try:
            self.client.networks.get(settings.docker_network)
            logger.debug("Docker network exists", network=settings.docker_network)
        except docker.errors.NotFound:
            self.client.networks.create(
                settings.docker_network,
                driver="bridge",
            )
            logger.info("Created Docker network", network=settings.docker_network)

    def _get_available_port(self, start: int = 5555, end: int = 5600) -> int:
        """Find an available port for ADB."""
        used_ports = set()

        for container in self.client.containers.list():
            if container.name.startswith(("mobiledroid-", "mdnet-")):
                ports = container.ports
                for port_bindings in ports.values():
                    if port_bindings:
                        for binding in port_bindings:
                            used_ports.add(int(binding["HostPort"]))

        for port in range(start, end):
            if port not in used_ports:
                return port

        raise RuntimeError("No available ports for ADB")

    # ------------------------------------------------------------------
    # Profile containers
    # ------------------------------------------------------------------

    def _host_arch(self) -> str:
        if settings.host_arch != "auto":
            return settings.host_arch
        try:
            return self.client.info().get("Architecture", "x86_64")
        except Exception:
            return "x86_64"

    @staticmethod
    def proxy_mode(proxy: dict[str, Any] | None) -> str:
        """'tunnel', 'system' or 'none' for a profile's proxy config."""
        if not proxy or proxy.get("type") in (None, "", "none") or not proxy.get("host"):
            return "none"
        mode = proxy.get("mode")
        if mode in ("tunnel", "system"):
            if mode == "tunnel" and proxy.get("type") != "socks5":
                logger.warning(
                    "Tunnel mode needs a SOCKS5 proxy; falling back to system proxy",
                    proxy_type=proxy.get("type"),
                )
                return "system"
            return mode
        return "tunnel" if proxy.get("type") == "socks5" else "system"

    @staticmethod
    def _proxy_url(proxy: dict[str, Any]) -> str:
        from urllib.parse import quote

        auth = ""
        if proxy.get("username"):
            auth = quote(proxy["username"], safe="")
            if proxy.get("password"):
                auth += ":" + quote(proxy["password"], safe="")
            auth += "@"
        return f"socks5://{auth}{proxy['host']}:{proxy['port']}"

    def _network_subnets(self) -> list[str]:
        try:
            net = self.client.networks.get(settings.docker_network)
            return [c["Subnet"] for c in net.attrs.get("IPAM", {}).get("Config", []) if c.get("Subnet")]
        except Exception:
            return []

    def _remove_if_exists(self, name: str) -> None:
        try:
            existing = self.client.containers.get(name)
            logger.info("Removing existing container", name=name)
            existing.remove(force=True)
        except docker.errors.NotFound:
            pass

    def _run_tunnel(self, profile_id: str, proxy: dict[str, Any], adb_port: int, mac: str | None) -> Container:
        """Start the network sidecar that owns the profile's network namespace.

        Every packet the phone sends goes into a TUN device and out through the
        SOCKS5 proxy (TCP and UDP, DNS included). If the proxy or the sidecar
        goes down the phone has no network at all rather than falling back to
        the server's own IP. The sidecar carries the `mobiledroid-<id>` DNS
        alias and the ADB port, so the API reaches the phone exactly as before.
        """
        name = f"mdnet-{profile_id}"
        self._remove_if_exists(name)
        excluded = ",".join(self._network_subnets())
        kwargs: dict[str, Any] = {}
        if mac:
            kwargs["mac_address"] = mac
        return self.client.containers.run(
            settings.tunnel_image,
            name=name,
            detach=True,
            cap_add=["NET_ADMIN"],
            devices=["/dev/net/tun:/dev/net/tun"],
            sysctls={"net.ipv6.conf.all.disable_ipv6": "1"},
            environment={
                "PROXY": self._proxy_url(proxy),
                "LOGLEVEL": "warning",
                "TUN_EXCLUDED_ROUTES": excluded,
                # Kill switch: if tun0 disappears, traffic is dropped instead
                # of leaving through eth0 with the server's IP.
                "EXTRA_COMMANDS": "ip route add blackhole default metric 4096 table 0x22b",
            },
            ports={"5555/tcp": adb_port},
            network=settings.docker_network,
            networking_config={
                settings.docker_network: self.client.api.create_endpoint_config(
                    aliases=[f"mobiledroid-{profile_id}"]
                )
            },
            labels={"mobiledroid.profile_id": profile_id, "mobiledroid.role": "network"},
            restart_policy={"Name": "unless-stopped"},
        )

    def _android_run_kwargs(
        self,
        profile_id: str,
        fingerprint: dict[str, Any],
        proxy: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], list[str], str]:
        """Environment and init arguments shared by fresh starts and snapshots."""
        mode = self.proxy_mode(proxy)
        env = self.fingerprint_service.fingerprint_to_env(fingerprint, proxy)
        if mode == "system":
            env["PROXY_HOST"] = proxy.get("host", "")
            env["PROXY_PORT"] = str(proxy.get("port", ""))
            logger.warning(
                "Profile uses system-proxy mode: apps that ignore Android's proxy "
                "(and UDP/QUIC traffic) can leave through the server's own IP. "
                "Use a SOCKS5 proxy for tunnel mode.",
                profile_id=profile_id,
            )
        command = [
            f"androidboot.redroid_width={env['DEVICE_WIDTH']}",
            f"androidboot.redroid_height={env['DEVICE_HEIGHT']}",
            f"androidboot.redroid_dpi={env['DEVICE_DPI']}",
            "androidboot.redroid_fps=30",
            *self.fingerprint_service.boot_args(
                fingerprint, host_arch=self._host_arch(), hide_debug=settings.hide_debug_props
            ),
        ]
        return env, command, mode

    async def create_container(
        self,
        profile_id: str,
        name: str,
        fingerprint: dict[str, Any],
        proxy: dict[str, Any] | None = None,
        image: str | None = None,
    ) -> tuple[str, int]:
        """Create a new redroid container for a profile.

        Returns:
            Tuple of (container_id, adb_port)
        """
        container_name = f"mobiledroid-{profile_id}"
        adb_port = self._get_available_port()
        env, command, mode = self._android_run_kwargs(profile_id, fingerprint, proxy)
        completed = self.fingerprint_service.complete_fingerprint(fingerprint)

        try:
            self._remove_if_exists(container_name)
            self._remove_if_exists(f"mdnet-{profile_id}")

            run_kwargs: dict[str, Any] = {
                "command": command,
                "name": container_name,
                "detach": True,
                "privileged": True,
                "environment": env,
                "labels": {
                    "mobiledroid.profile_id": profile_id,
                    "mobiledroid.profile_name": name,
                    "mobiledroid.proxy_mode": mode,
                },
                "mem_limit": settings.phone_memory,
                "nano_cpus": int(settings.phone_cpus * 1_000_000_000),
                "tmpfs": {"/dev/shm": "size=256m"},
            }

            if mode == "tunnel":
                sidecar = self._run_tunnel(profile_id, proxy, adb_port, completed.get("wifi_mac"))
                run_kwargs["network_mode"] = f"container:{sidecar.id}"
                run_kwargs["labels"]["mobiledroid.network_container"] = sidecar.name
            else:
                run_kwargs["network"] = settings.docker_network
                run_kwargs["ports"] = {"5555/tcp": adb_port}
                if completed.get("wifi_mac"):
                    run_kwargs["mac_address"] = completed["wifi_mac"]

            container = self.client.containers.run(image or settings.redroid_image, **run_kwargs)

            logger.info(
                "Created container",
                container_id=container.id,
                name=container_name,
                adb_port=adb_port,
                proxy_mode=mode,
            )
            return container.id, adb_port

        except Exception as e:
            logger.error(
                "Failed to create container",
                error=str(e),
                profile_id=profile_id,
            )
            raise

    def get_running_proxy_mode(self, container_id: str | None) -> str | None:
        """Proxy mode a profile container was started with, if it exists."""
        if not container_id:
            return None
        try:
            container = self.client.containers.get(container_id)
        except Exception:
            return None
        labels = container.labels if isinstance(container.labels, dict) else {}
        mode = labels.get("mobiledroid.proxy_mode")
        return mode if isinstance(mode, str) else None

    def _network_container_of(self, container: Container) -> Container | None:
        labels = container.labels if isinstance(container.labels, dict) else {}
        name = labels.get("mobiledroid.network_container")
        if not isinstance(name, str) or not name:
            return None
        try:
            return self.client.containers.get(name)
        except docker.errors.NotFound:
            return None

    async def start_container(self, container_id: str) -> bool:
        """Start a stopped container."""
        try:
            container = self.client.containers.get(container_id)
            net = self._network_container_of(container)
            if net is not None and net.status != "running":
                net.start()
            container.start()
            logger.info("Started container", container_id=container_id)
            return True
        except Exception as e:
            logger.error("Failed to start container", error=str(e))
            return False

    async def stop_container(self, container_id: str, timeout: int = 10) -> bool:
        """Stop a running container."""
        try:
            container = self.client.containers.get(container_id)
            container.stop(timeout=timeout)
            net = self._network_container_of(container)
            if net is not None:
                net.stop(timeout=timeout)
            logger.info("Stopped container", container_id=container_id)
            return True
        except Exception as e:
            logger.error("Failed to stop container", error=str(e))
            return False

    async def remove_container(self, container_id: str, force: bool = True) -> bool:
        """Remove a container."""
        try:
            container = self.client.containers.get(container_id)
            net = self._network_container_of(container)
            container.remove(force=force)
            if net is not None:
                net.remove(force=True)
            logger.info("Removed container", container_id=container_id)
            return True
        except docker.errors.NotFound:
            logger.debug("Container not found", container_id=container_id)
            return True
        except Exception as e:
            logger.error("Failed to remove container", error=str(e))
            return False

    def get_container_status(self, container_id: str) -> str | None:
        """Get container status."""
        try:
            container = self.client.containers.get(container_id)
            return container.status
        except docker.errors.NotFound:
            return None
        except Exception as e:
            logger.error("Failed to get container status", error=str(e))
            return None

    def get_container_logs(
        self,
        container_id: str,
        tail: int = 100,
    ) -> str:
        """Get container logs."""
        try:
            container = self.client.containers.get(container_id)
            logs = container.logs(tail=tail, timestamps=True)
            return logs.decode("utf-8")
        except Exception as e:
            logger.error("Failed to get container logs", error=str(e))
            return ""

    async def wait_for_boot(
        self,
        container_id: str,
        timeout: int = 120,
    ) -> bool:
        """Wait for Android to fully boot in container."""
        start_time = asyncio.get_event_loop().time()

        while True:
            elapsed = asyncio.get_event_loop().time() - start_time
            if elapsed > timeout:
                logger.warning("Boot timeout", container_id=container_id)
                return False

            try:
                container = self.client.containers.get(container_id)
                result = container.exec_run(
                    "getprop sys.boot_completed",
                    demux=True,
                )
                stdout = result.output[0] or b""
                if stdout.strip() == b"1":
                    logger.info(
                        "Android boot completed",
                        container_id=container_id,
                        elapsed=elapsed,
                    )
                    return True
            except Exception as e:
                logger.debug("Boot check error", error=str(e))

            await asyncio.sleep(2)

    async def list_containers(self, filters: dict | None = None) -> list[dict]:
        """List containers with optional filters."""
        if filters is None:
            filters = {"name": "mobiledroid-"}
        
        containers = self.client.containers.list(all=True, filters=filters)
        return [
            {
                "Id": c.id,
                "Name": c.name,
                "Status": c.status,
                "State": c.attrs["State"]["Status"],
                "Created": c.attrs["Created"],
                "Labels": c.labels,
            }
            for c in containers
        ]

    async def commit_container(
        self,
        container_id: str,
        image_tag: str,
        message: str = "",
    ) -> bool:
        """Commit a container to create a new image."""
        try:
            container = self.client.containers.get(container_id)
            
            # Commit the container
            image = container.commit(
                repository=image_tag.split(":")[0],
                tag=image_tag.split(":")[1] if ":" in image_tag else "latest",
                message=message,
            )
            
            logger.info(
                "Container committed to image",
                container_id=container_id,
                image_id=image.id,
                image_tag=image_tag,
            )
            return True
            
        except Exception as e:
            logger.error(
                "Failed to commit container",
                error=str(e),
                container_id=container_id,
            )
            return False

    async def get_image_info(self, image_tag: str) -> dict | None:
        """Get information about a Docker image."""
        try:
            image = self.client.images.get(image_tag)
            return {
                "Id": image.id,
                "Tags": image.tags,
                "Size": image.attrs.get("Size", 0),
                "Created": image.attrs.get("Created"),
            }
        except Exception as e:
            logger.error("Failed to get image info", error=str(e), image_tag=image_tag)
            return None

    async def start_from_snapshot(
        self,
        profile_id: str,
        fingerprint: dict[str, Any],
        snapshot_image: str,
        proxy: dict[str, Any] | None = None,
    ) -> bool:
        """Start a container from a snapshot image.

        Uses the same launch path as a fresh profile, so the restored phone
        keeps its identity and its proxy. (Previously a restore started with
        no proxy at all and went out through the server's own IP.)
        """
        try:
            await self.create_container(
                profile_id=profile_id,
                name=f"snapshot-{profile_id}",
                fingerprint=fingerprint,
                proxy=proxy,
                image=snapshot_image,
            )
            logger.info("Started container from snapshot", snapshot_image=snapshot_image)
            return True
        except Exception as e:
            logger.error(
                "Failed to start from snapshot",
                error=str(e),
                snapshot_image=snapshot_image,
            )
            return False

    async def remove_image(self, image_tag: str) -> bool:
        """Remove a Docker image."""
        try:
            self.client.images.remove(image=image_tag, force=True)
            logger.info("Image removed", image_tag=image_tag)
            return True
        except Exception as e:
            logger.error("Failed to remove image", error=str(e), image_tag=image_tag)
            return False
