#!/system/bin/sh
# entrypoint.sh
# Custom entrypoint for MobileDroid redroid containers.
#
# Runs BEFORE Android's init, as root, with the container environment. That
# matters because Android init starts its services with an EMPTY environment:
# anything the in-Android scripts need has to be written to a file here.
#
# Identity (ro.* properties) is NOT set here. The API passes it as redroid init
# arguments (ro.product.model=... etc.), which redroid applies before
# build.prop is read. setprop cannot change ro.* values afterwards.

set -e

LOG_PREFIX="[MobileDroid]"
log_info() { echo "$LOG_PREFIX $1"; }

STATE_DIR="/data/local/tmp/mobiledroid"
mkdir -p "$STATE_DIR"
chmod 755 "$STATE_DIR" 2>/dev/null || true
chmod 755 /system/bin/mobiledroid-runtime.sh 2>/dev/null || true

log_info "Starting MobileDroid redroid container"
log_info "Device: ${MD_DEVICE_NAME:-default}"

# ------------------------------------------------------------------
# 1. Values for the post-boot script (carrier, timezone, Android ID...)
#    Only MD_* variables are written, one per line, shell-quoted.
# ------------------------------------------------------------------
ENV_FILE="$STATE_DIR/runtime.env"
: > "$ENV_FILE"
for var in $(env | sed -n 's/^\(MD_[A-Z0-9_]*\)=.*/\1/p'); do
    [ "$var" = "MD_CPUINFO_B64" ] && continue
    eval "value=\"\${$var}\""
    # single-quote and escape embedded single quotes
    printf "%s='%s'\n" "$var" "$(printf '%s' "$value" | sed "s/'/'\\\\''/g")" >> "$ENV_FILE"
done
chmod 644 "$ENV_FILE"

# ------------------------------------------------------------------
# 2. /proc/cpuinfo matching the spoofed SoC (mounted by the runtime script
#    once Android has set up /proc).
# ------------------------------------------------------------------
if [ -n "$MD_CPUINFO_B64" ]; then
    echo "$MD_CPUINFO_B64" | base64 -d > "$STATE_DIR/cpuinfo" && chmod 444 "$STATE_DIR/cpuinfo"
    log_info "Prepared cpuinfo for spoofed SoC"
fi

# ------------------------------------------------------------------
# 3. redroid display / network arguments
# ------------------------------------------------------------------
REDROID_ARGS=""
if [ -e /dev/dri ]; then
    REDROID_ARGS="$REDROID_ARGS androidboot.redroid_gpu_mode=host"
else
    REDROID_ARGS="$REDROID_ARGS androidboot.redroid_gpu_mode=guest"
fi

# System-proxy mode only. In tunnel mode (the default for SOCKS5 proxies) the
# whole network namespace is routed through the proxy by a sidecar, so no
# Android-level proxy is set and nothing can bypass it.
if [ -n "$PROXY_HOST" ] && [ -n "$PROXY_PORT" ]; then
    log_info "System proxy mode: $PROXY_HOST:$PROXY_PORT (apps that ignore it can bypass it)"
    REDROID_ARGS="$REDROID_ARGS androidboot.redroid_net_proxy_type=static"
    REDROID_ARGS="$REDROID_ARGS androidboot.redroid_net_proxy_host=$PROXY_HOST"
    REDROID_ARGS="$REDROID_ARGS androidboot.redroid_net_proxy_port=$PROXY_PORT"
fi

# One DNS server. (The previous value "ndns=8.8.8.8" was not a count.)
REDROID_ARGS="$REDROID_ARGS androidboot.redroid_net_ndns=1 androidboot.redroid_net_dns1=${MD_DNS:-8.8.8.8}"

log_info "Booting Android"
# "$@" carries the API's arguments: display size and the ro.* identity.
exec /init $REDROID_ARGS "$@"
