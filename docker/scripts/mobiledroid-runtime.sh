#!/system/bin/sh
# mobiledroid-runtime.sh
# Applies the parts of a profile's identity that can only be set once Android
# is running. Started by init (see init-fingerprint.rc) in three stages:
#
#   early    - mount a /proc/cpuinfo matching the spoofed SoC
#   boot     - SIM/carrier, timezone, locale, Android ID, device name
#   battery  - long-running: battery that drains and charges like a real phone
#
# Values come from runtime.env, written by the container entrypoint (init
# services do not inherit the container environment).

STATE_DIR=/data/local/tmp/mobiledroid
ENV_FILE=$STATE_DIR/runtime.env
TAG=MobileDroid

md_log() { /system/bin/log -t "$TAG" "$1" 2>/dev/null; echo "[$TAG] $1"; }

[ -f "$ENV_FILE" ] && . "$ENV_FILE"

set_prop() {
    [ -n "$2" ] && setprop "$1" "$2"
}

stage_early() {
    if [ -f "$STATE_DIR/cpuinfo" ]; then
        mount -o bind "$STATE_DIR/cpuinfo" /proc/cpuinfo && md_log "cpuinfo mounted"
    fi
}

stage_boot() {
    # Region
    set_prop persist.sys.timezone "$MD_TIMEZONE"
    set_prop persist.sys.locale "$MD_LOCALE"
    set_prop persist.sys.language "$MD_LANGUAGE"
    set_prop persist.sys.country "$MD_REGION"

    # Radio / SIM. Matches the carrier of the mobile proxy when known.
    set_prop gsm.version.baseband "$MD_BASEBAND"
    set_prop gsm.version.ril-impl "$MD_RIL_IMPL"
    if [ -n "$MD_CARRIER_MCCMNC" ]; then
        set_prop gsm.sim.state READY
        set_prop gsm.sim.operator.numeric "$MD_CARRIER_MCCMNC"
        set_prop gsm.sim.operator.alpha "$MD_CARRIER_NAME"
        set_prop gsm.sim.operator.iso-country "$MD_CARRIER_COUNTRY"
        set_prop gsm.operator.numeric "$MD_CARRIER_MCCMNC"
        set_prop gsm.operator.alpha "$MD_CARRIER_NAME"
        set_prop gsm.operator.iso-country "$MD_CARRIER_COUNTRY"
        set_prop gsm.operator.isroaming false
        set_prop gsm.network.type LTE
        set_prop gsm.current.phone-type 1
        md_log "SIM: $MD_CARRIER_NAME ($MD_CARRIER_MCCMNC)"
    fi

    # Settings need the settings provider, which is up after boot_completed.
    [ -n "$MD_ANDROID_ID" ] && settings put secure android_id "$MD_ANDROID_ID"
    if [ -n "$MD_DEVICE_NAME" ]; then
        settings put global device_name "$MD_DEVICE_NAME"
        settings put secure bluetooth_name "$MD_DEVICE_NAME"
    fi
    [ -n "$MD_TIMEZONE" ] && settings put global auto_time_zone 0
    settings put global adb_enabled 1
    md_log "boot identity applied"
}

stage_battery() {
    level=${MD_BATTERY_START:-80}
    charging=0
    dumpsys battery unplug
    while true; do
        hour=$(date +%H)
        # Charge overnight or when low; otherwise drain ~1% every few minutes.
        if [ "$level" -le 15 ] || { [ "$hour" -ge 1 ] && [ "$hour" -lt 6 ] && [ "$level" -lt 100 ]; }; then
            charging=1
        elif [ "$level" -ge 100 ]; then
            charging=0
        fi
        if [ "$charging" = 1 ]; then
            dumpsys battery set ac 1
            dumpsys battery set status 2
            level=$((level + 1))
            [ "$level" -gt 100 ] && level=100
        else
            dumpsys battery set ac 0
            dumpsys battery set usb 0
            dumpsys battery set status 3
            level=$((level - 1))
        fi
        dumpsys battery set level "$level"
        sleep $((150 + RANDOM % 300))
    done
}

case "$1" in
    early) stage_early ;;
    boot) stage_boot ;;
    battery) stage_battery ;;
    *) echo "usage: $0 early|boot|battery" ; exit 1 ;;
esac
