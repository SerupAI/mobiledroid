# How a MobileDroid phone gets its identity

## 1. Device identity — set before Android boots

The API passes the profile's identity to redroid as init arguments
(`ro.product.model=SM-S928B`, `ro.build.fingerprint=...`, ...). redroid applies
these before `build.prop` is read, which is the only reliable way to change
read-only (`ro.*`) properties: `setprop` cannot change an `ro.*` value once
`build.prop` has set it, and Android init starts services with an empty
environment, so a script run by init never sees the container's variables.

Set for every partition (system, vendor, product, odm, system_ext, bootimage):
model, brand, manufacturer, name, device, build fingerprint. Plus build ID,
display ID, incremental, description, type `user`, tags `release-keys`,
board, platform, bootloader and serial.

Deliberately left alone:

| Property | Why |
| --- | --- |
| `ro.hardware`, `ro.boot.hardware` | redroid loads its graphics HALs by this name; changing it stops the boot |
| `ro.kernel.qemu` | real phones don't have it at all; setting it to `0` is itself a tell |
| `ro.build.version.sdk/release` | always reported as the release the image really runs (14 / 34) |
| CPU ABIs | claimed as ARM only on ARM hosts (`HOST_ARCH`); x86 images need their own list for ARM translation |
| `ro.debuggable`, `ro.secure` | only with `HIDE_DEBUG_PROPS=true`, after checking ADB still connects |

Serial, Android ID and Wi-Fi MAC are generated once when the profile is
created and stored, so the phone keeps the same IDs across restarts. A
snapshot restored into a new profile gets new IDs.

## 2. Runtime identity — applied after boot

`docker/scripts/mobiledroid-runtime.sh`, started by init:

- **early**: bind-mounts a `/proc/cpuinfo` matching the spoofed SoC (core
  layout and ARM part numbers), so apps don't read the host's Xeon/EPYC/Graviton.
- **boot**: SIM and network operator matching the proxy's carrier
  (MCC/MNC, name, country), timezone and locale matching the proxy's country,
  Android ID, device name, baseband and RIL strings.
- **battery**: the battery drains through the day and charges overnight or
  when low, instead of sitting at a fixed level on AC power.

## 3. Network — nothing leaves except through the proxy

With a **SOCKS5** proxy (the default "tunnel" mode) each phone shares the
network namespace of a small sidecar (`mdnet-<profile>`, tun2socks). All TCP,
UDP and DNS goes into a TUN device and out through the proxy; a blackhole
route means that if the tunnel drops, the phone has no network rather than
falling back to the server's IP. The sidecar holds the ADB port and the
`mobiledroid-<profile>` network alias, so the API reaches the phone as before.
UDP (QUIC, DNS) needs a proxy that supports SOCKS5 UDP.

**HTTP** proxies use Android's global proxy setting ("system" mode). Apps
that ignore it, and UDP/QUIC traffic, can still leave through the server's
own IP — use SOCKS5 for anything that matters.

Set `country` (and `carrier` for mobile proxies) on the profile's proxy so the
SIM, clock and language match where the IP is.

## Known gaps (software can't close these)

- **Play Integrity** strong/device verdicts rely on hardware-backed key
  attestation. A container cannot pass them.
- **Kernel**: `uname()` returns the host kernel; `/proc/version` and uptime
  come from the host, and every phone on one host shares the same uptime.
- **Sensors**: redroid has no accelerometer/gyroscope HAL; the sensor list is
  empty.
- **Network interface**: the phone sees `eth0`, not `wlan0`/`rmnet`.
- **Boot arguments** are visible in `ro.boot.redroid_*` properties.
