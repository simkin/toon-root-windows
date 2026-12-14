#!/bin/sh
# Toon runtime helper (/usr/bin/tsc).
# Handles /tmp/tsc.command actions from ToonStore/apps without forced auto-updates.

[ -f /etc/profile ] && . /etc/profile

COMMANDFILE="/tmp/tsc.command"
ROUNDWAIT=5
ROOT_PASS_HASH="FTR0zlZvsHEF2"

detect_arch() {
    if grep -q "nxt" /etc/opkg/arch.conf 2>/dev/null; then
        ARCH="nxt"
    else
        ARCH="qb2"
    fi
}

ensure_ssh_firewall() {
    iptables -C INPUT -p tcp --dport 22 -j ACCEPT >/dev/null 2>&1 || \
        iptables -I INPUT -p tcp --dport 22 -j ACCEPT >/dev/null 2>&1
}

ensure_hosts_entries() {
    [ -f /etc/hosts ] || : > /etc/hosts
    if ! grep -q "127\.0\.0\.1.*localhost" /etc/hosts 2>/dev/null; then
        printf '127.0.0.1\tlocalhost.localdomain\tlocalhost\t%s\n' "${HOSTNAME:-toon}" >> /etc/hosts
    fi
    grep -q "ping\.quby\.nl" /etc/hosts 2>/dev/null || printf '127.0.0.1\tping.quby.nl\n' >> /etc/hosts
    grep -q "api\.quby\.io" /etc/hosts 2>/dev/null || printf '127.0.0.1\tapi.quby.io\n' >> /etc/hosts
}

ensure_qb2_safety() {
    if [ ! -s /etc/passwd ] && [ -s /root/toon_root_backup/passwd.bak ]; then
        cp /root/toon_root_backup/passwd.bak /etc/passwd
    fi
    ensure_hosts_entries
}

restore_root_password() {
    TARGET="/etc/passwd"
    [ "$ARCH" = "nxt" ] && TARGET="/etc/shadow"
    sed -i "s#^root:[^:]*:#root:${ROOT_PASS_HASH}:#" "$TARGET"
    /HCBv2/bin/bxt -d :happ_usermsg -s Notification -n CreateNotification \
        -a type -v tsc -a subType -v password -a text -v "Root password restored to 'toon'" >/dev/null 2>&1
}

flush_firewall() {
    iptables -F
    /HCBv2/bin/bxt -d :happ_usermsg -s Notification -n CreateNotification \
        -a type -v tsc -a subType -v firewall -a text -v "Firewall rules cleared" >/dev/null 2>&1
}

toonstore_remove() {
    APP="$1"
    if opkg list-installed "$APP" 2>/dev/null | grep -q "^${APP}"; then
        opkg remove "$APP" >/dev/null 2>&1
        if [ "$APP" = "toonstore" ]; then
            [ -f /HCBv2/etc/qmf_release.xml ] && sed -i 's/<enforceWhitelist>1/<enforceWhitelist>0/' /HCBv2/etc/qmf_release.xml
            killall -9 lighttpd >/dev/null 2>&1
        fi
    fi
    rm -rf "/qmf/qml/apps/${APP}"*
}

toonstore_install() {
    APP="$1"
    APPVERSION="$2"
    if curl -NLks --connect-timeout 3 --max-time 10 "https://api.github.com/repos/ToonSoftwareCollective/${APP}/tags" | grep -q "\"name\": \"${APPVERSION}\""; then
        rm -rf "/tmp/${APP}-${APPVERSION}"
        mkdir -p "/tmp/${APP}-${APPVERSION}"
        if curl -NLks --connect-timeout 3 --max-time 30 "https://api.github.com/repos/ToonSoftwareCollective/${APP}/tarball/${APPVERSION}" -o "/tmp/${APP}-${APPVERSION}/${APP}.tar.gz" && \
           tar -xzf "/tmp/${APP}-${APPVERSION}/${APP}.tar.gz" -C "/tmp/${APP}-${APPVERSION}"; then
            rm -f "/tmp/${APP}-${APPVERSION}/${APP}.tar.gz"
            APPDIR=""
            for _d in "/tmp/${APP}-${APPVERSION}"/*; do
                if [ -d "$_d" ]; then
                    APPDIR="$_d"
                    break
                fi
            done
            if [ -n "$APPDIR" ] && [ -e "$APPDIR" ]; then
                toonstore_remove "$APP"
                if mv "$APPDIR" "/qmf/qml/apps/${APP}-${APPVERSION}"; then
                    chmod +x "/qmf/qml/apps/${APP}-${APPVERSION}"/*.sh 2>/dev/null || true
                    ln -s "/qmf/qml/apps/${APP}-${APPVERSION}" "/qmf/qml/apps/${APP}"
                fi
            fi
        fi
        rm -rf "/tmp/${APP}-${APPVERSION}"
    fi
}

handle_toonstore_queue() {
    if [ -s /tmp/packages_to_install.txt ]; then
        for entry in $(tr -s ' \r\n' '\n' < /tmp/packages_to_install.txt); do
            [ -z "$entry" ] && continue
            APP=$(printf '%s' "$entry" | sed 's/\(.*\)-\([0-9].*\)/\1/')
            APPVER=$(printf '%s' "$entry" | sed 's/\(.*\)-\([0-9].*\)/\2/')
            [ -n "$APP" ] && [ -n "$APPVER" ] && toonstore_install "$APP" "$APPVER"
        done
        rm -f /tmp/packages_to_install.txt
    fi
    if [ -s /tmp/packages_to_delete.txt ]; then
        for entry in $(tr -s ' \r\n' '\n' < /tmp/packages_to_delete.txt | cut -d- -f1); do
            [ -n "$entry" ] && toonstore_remove "$entry"
        done
        rm -f /tmp/packages_to_delete.txt
    fi
    killall -9 qt-gui >/dev/null 2>&1
}

delete_appdata_files() {
    if [ -s /tmp/files_to_delete.txt ]; then
        for fname in $(tr -s ' \r\n' '\n' < /tmp/files_to_delete.txt); do
            case "$fname" in
                *..* | */* ) continue ;;
            esac
            [ -n "$fname" ] && rm -f "/mnt/data/tsc/appData/${fname}"
        done
        rm -f /tmp/files_to_delete.txt
    fi
}

update_nxt_sensors() {
    [ -r /sys/devices/soc0/soc/2100000.aips-bus/21f8000.i2c/i2c-3/3-0043/temp ] || return
    RAW_T=$(cat /sys/devices/soc0/soc/2100000.aips-bus/21f8000.i2c/i2c-3/3-0043/temp 2>/dev/null)
    RAW_H=$(cat /sys/devices/soc0/soc/2100000.aips-bus/21f8000.i2c/i2c-3/3-0043/humidity 2>/dev/null)
    RAW_L=$(cat /sys/devices/soc0/soc/2100000.aips-bus/21f8000.i2c/i2c-3/3-0029/iio:device1/in_intensity_ir_raw 2>/dev/null)
    [ -n "$RAW_T" ] && [ -n "$RAW_H" ] || return

    TEMP=$(printf '%s/1000\n' "$RAW_T" | bc -l 2>/dev/null)
    HUM=$(printf '%s/1000\n' "$RAW_H" | bc -l 2>/dev/null)
    RAW_CURTEMP=$(curl -Nks --connect-timeout 1 "http://localhost/happ_thermstat?action=getThermostatInfo" 2>/dev/null | cut -d, -f2 | cut -d: -f2 | tr -cd '0-9')
    if [ -n "$RAW_CURTEMP" ]; then
        CURTEMP=$(printf '%s/100\n' "$RAW_CURTEMP" | bc -l 2>/dev/null)
    else
        CURTEMP="$TEMP"
    fi
    CURTEMP=${CURTEMP:-$TEMP}

    SOL=$(printf '(7.5*%s/(237.7+%s))\n' "$TEMP" "$TEMP" | bc -l 2>/dev/null)
    SOLCUR=$(printf '(7.5*%s/(237.7+%s))\n' "$CURTEMP" "$CURTEMP" | bc -l 2>/dev/null)
    ES=$(printf '6.11 * e(%s * l(10))\n' "$SOL" | bc -l 2>/dev/null)
    ESCUR=$(printf '6.11 * e(%s * l(10))\n' "$SOLCUR" | bc -l 2>/dev/null)
    E=$(printf '((%s) * %s) / 100\n' "$HUM" "$ES" | bc -l 2>/dev/null)
    RH=$(printf '100 * %s / %s\n' "$E" "$ESCUR" | bc -l 2>/dev/null)

    TVOC=$([ -s /tmp/tvoc ] && tr -cd '0-9' < /tmp/tvoc || printf '0')
    ECO2=$([ -s /tmp/eco2 ] && tr -cd '0-9' < /tmp/eco2 || printf '0')
    INTENSITY=$(printf '%s' "$RAW_L" | tr -cd '0-9')
    TVOC=${TVOC:-0}
    ECO2=${ECO2:-0}
    INTENSITY=${INTENSITY:-0}

    mkdir -p /qmf/www/tsc
    printf '{"temperature":%.1f, "humidity":%.1f, "tvoc":%d, "eco2":%d, "intensity":%d}\n' \
        "${CURTEMP:-0}" "${RH:-0}" "$TVOC" "$ECO2" "$INTENSITY" > /qmf/www/tsc/sensors 2>/dev/null
}

# --- Main ---
detect_arch
ensure_ssh_firewall
ensure_hosts_entries
[ "$ARCH" = "qb2" ] && ensure_qb2_safety
mkdir -p /mnt/data/tsc/appData

while true; do
    if [ -s "$COMMANDFILE" ]; then
        while IFS= read -r line || [ -n "$line" ]; do
            case "$line" in
                external-*)
                    APP_NAME=${line#external-}
                    case "$APP_NAME" in
                        *..* | */* | "" ) ;;
                        *)
                            if [ -s "/qmf/qml/apps/${APP_NAME}/${APP_NAME}.sh" ]; then
                                /bin/sh "/qmf/qml/apps/${APP_NAME}/${APP_NAME}.sh" >/dev/null 2>&1 &
                            else
                                printf '[tsc] external script not found: %s\n' "$APP_NAME"
                            fi
                            ;;
                    esac
                    ;;
                flushfirewall) flush_firewall ;;
                restorerootpassword) restore_root_password ;;
                toonstore) handle_toonstore_queue ;;
                deletefile) delete_appdata_files ;;
                *) ;;
            esac
        done < "$COMMANDFILE"
        rm -f "$COMMANDFILE"
    fi

    [ "$ARCH" = "nxt" ] && update_nxt_sensors
    sleep "$ROUNDWAIT"
done
