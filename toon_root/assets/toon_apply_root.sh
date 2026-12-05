#!/bin/sh
# Rewritten Toon 1 (qb2) & Toon 2 (nxt) root + configuration script.
# Strict POSIX sh syntax for BusyBox compatibility.

LOG_FILE="/qmf/www/rsrc/log"
BACKUP_DIR="/root/toon_root_backup"
ASSET_BASE_URL="${1:-${TOON_LOCAL_ASSETS_URL:-}}"
EXTRA_UI="${2:-none}"
AUTO_SWITCH_UI="${3:-0}"
ROOT_PASS_HASH="FTR0zlZvsHEF2" # crypt hash for password 'toon'

log_msg() {
    mkdir -p /qmf/www/rsrc 2>/dev/null || true
    printf '%s\n' "$1" >> "$LOG_FILE"
}

notify_ui() {
    if [ -x /qmf/bin/bxt ]; then
        /qmf/bin/bxt -d :happ_usermsg -s Notification -n CreateNotification \
            -a type -v task -a subType -v notify -a text -v "$1" >/dev/null 2>&1
    fi
}

detect_arch_and_version() {
    if grep -q "nxt" /etc/opkg/arch.conf 2>/dev/null; then
        ARCH="nxt"
    else
        ARCH="qb2"
    fi
    RUNNINGVERSION=$(opkg list-installed "base-${ARCH}-*" 2>/dev/null | sed -n 's/.* - \([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' | head -n 1)
    if [ -z "$RUNNINGVERSION" ] && [ -f /HCBv2/etc/qmf_release.xml ]; then
        RUNNINGVERSION=$(sed -n 's/.*<version>\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)<.*/\1/p' /HCBv2/etc/qmf_release.xml | head -n 1)
    fi
    VERS_MAJOR=$(printf '%s' "$RUNNINGVERSION" | cut -d. -f1)
    VERS_MINOR=$(printf '%s' "$RUNNINGVERSION" | cut -d. -f2)
    VERS_MAJOR=${VERS_MAJOR:-0}
    VERS_MINOR=${VERS_MINOR:-0}
    log_msg "Detected device: arch=${ARCH}, firmware=${RUNNINGVERSION:-unknown}"
}

patch_iptables_conf() {
    CONF="/etc/default/iptables.conf"
    [ -f "$CONF" ] || return 0
    sed -i 's/^#-A/-A/' "$CONF" >> "$LOG_FILE" 2>&1
    for PORT in 22 80; do
        if ! grep -q -- "--dport ${PORT} -j ACCEPT" "$CONF" 2>/dev/null; then
            if grep -q -- "-A INPUT -j HCB-INPUT" "$CONF" 2>/dev/null; then
                awk -v p="$PORT" '/-A INPUT -j HCB-INPUT/ && !done { print "-A INPUT -p tcp -m tcp --dport " p " -j ACCEPT"; done=1 } { print }' "$CONF" > "${CONF}.tmp" && mv -f "${CONF}.tmp" "$CONF"
            else
                printf '%s\n' "-A INPUT -p tcp -m tcp --dport ${PORT} -j ACCEPT" >> "$CONF"
            fi
        fi
    done
}

open_initial_firewall() {
    iptables -I HCB-INPUT -p tcp --dport 80 -j ACCEPT >/dev/null 2>&1
    iptables -I INPUT -p tcp --dport 22 -j ACCEPT >/dev/null 2>&1
    if [ -f /etc/default/iptables.conf ]; then
        [ ! -f "${BACKUP_DIR}/iptables.conf.bak" ] && cp /etc/default/iptables.conf "${BACKUP_DIR}/iptables.conf.bak" 2>/dev/null
        patch_iptables_conf
    fi
    if [ -d /etc/rcS.d ]; then
        cat <<'EOF' > /etc/rcS.d/S39fixiptables
#!/bin/sh
CONF="/etc/default/iptables.conf"
if [ -f "$CONF" ]; then
    for PORT in 22 80; do
        if ! grep -q -- "--dport ${PORT} -j ACCEPT" "$CONF" 2>/dev/null; then
            if grep -q -- "-A INPUT -j HCB-INPUT" "$CONF" 2>/dev/null; then
                awk -v p="$PORT" '/-A INPUT -j HCB-INPUT/ && !done { print "-A INPUT -p tcp -m tcp --dport " p " -j ACCEPT"; done=1 } { print }' "$CONF" > "${CONF}.tmp" && mv -f "${CONF}.tmp" "$CONF"
            else
                printf '%s\n' "-A INPUT -p tcp -m tcp --dport ${PORT} -j ACCEPT" >> "$CONF"
            fi
        fi
    done
fi
EOF
        chmod +x /etc/rcS.d/S39fixiptables 2>/dev/null
    fi
}

install_dropbear_and_password() {
    [ ! -f "${BACKUP_DIR}/passwd.bak" ] && cp /etc/passwd "${BACKUP_DIR}/passwd.bak" 2>/dev/null
    [ -f /etc/shadow ] && [ ! -f "${BACKUP_DIR}/shadow.bak" ] && cp /etc/shadow "${BACKUP_DIR}/shadow.bak" 2>/dev/null

    if [ "$ARCH" = "nxt" ]; then
        IPK_NAME="dropbear_2014.66-r0_cortexa9hf-vfp-neon.ipk"
        TARGET_AUTH="/etc/shadow"
    else
        IPK_NAME="dropbear_2015.71-r0_qb2.ipk"
        TARGET_AUTH="/etc/passwd"
    fi

    if [ -n "$ASSET_BASE_URL" ]; then
        log_msg "Downloading ${IPK_NAME} from ${ASSET_BASE_URL}..."
        if curl -fNks --connect-timeout 3 --max-time 30 "${ASSET_BASE_URL}/${IPK_NAME}" -o "/tmp/${IPK_NAME}" >> "$LOG_FILE" 2>&1 && [ -s "/tmp/${IPK_NAME}" ]; then
            opkg install --force-downgrade --force-overwrite --force-reinstall "/tmp/${IPK_NAME}" >> "$LOG_FILE" 2>&1 || \
                opkg install --force-depends --force-downgrade --force-overwrite --force-reinstall "/tmp/${IPK_NAME}" >> "$LOG_FILE" 2>&1 || \
                opkg install --force-reinstall "/tmp/${IPK_NAME}" >> "$LOG_FILE" 2>&1 || \
                opkg install "/tmp/${IPK_NAME}" >> "$LOG_FILE" 2>&1 || \
                log_msg "[WARN] opkg install ${IPK_NAME} returned non-zero"
        else
            log_msg "[WARN] Failed to fetch ${IPK_NAME}"
        fi
        rm -f "/tmp/${IPK_NAME}"
    fi

    if [ -f /etc/shadow ] && grep -q "^root:" /etc/shadow 2>/dev/null; then
        TARGET_AUTH="/etc/shadow"
        AUTH_BAK="${BACKUP_DIR}/shadow.bak"
        # Zorg dat /etc/passwd 'root:x:' gebruikt (ook bij DISABLED/!/*) zodat Dropbear /etc/shadow leest
        if grep -q "^root:" /etc/passwd 2>/dev/null && ! grep -q "^root:x:" /etc/passwd 2>/dev/null; then
            sed -i 's#^root:[^:]*:#root:x:#' /etc/passwd
        fi
    else
        TARGET_AUTH="/etc/passwd"
        AUTH_BAK="${BACKUP_DIR}/passwd.bak"
    fi
    if [ -f /etc/passwd ]; then
        sed -i '/^root:/s#:[^:]*nologin$#:/bin/sh#; /^root:/s#:[^:]*false$#:/bin/sh#' /etc/passwd
    fi
    if [ -f "$TARGET_AUTH" ]; then
        sed -i "s#^root:[^:]*:#root:${ROOT_PASS_HASH}:#" "$TARGET_AUTH"
        if ! grep -q "^root:${ROOT_PASS_HASH}:" "$TARGET_AUTH" 2>/dev/null || [ ! -s "$TARGET_AUTH" ]; then
            [ -s "$AUTH_BAK" ] && cp "$AUTH_BAK" "$TARGET_AUTH"
            ROOT_ERRORS=$((ROOT_ERRORS + 1))
            log_msg "[FAIL] Restored backup of ${TARGET_AUTH} after unexpected edit failure"
        fi
    fi

    if [ -f /etc/default/dropbear ]; then
        sed -i 's/NO_START=1/NO_START=0/g' /etc/default/dropbear 2>/dev/null || true
    fi
    if [ -x /usr/sbin/update-rc.d ] && [ -x /etc/init.d/dropbear ]; then
        /usr/sbin/update-rc.d dropbear defaults >/dev/null 2>&1 || true
    fi
    if [ ! -d /etc/dropbear ]; then
        mkdir -p /etc/dropbear
    fi
    if [ ! -s /etc/dropbear/dropbear_rsa_host_key ] && type dropbearkey >/dev/null 2>&1; then
        dropbearkey -t rsa -f /etc/dropbear/dropbear_rsa_host_key >> "$LOG_FILE" 2>&1 || true
    fi

    /etc/init.d/iptables restart >> "$LOG_FILE" 2>&1 || true
    iptables -I HCB-INPUT -p tcp --dport 80 -j ACCEPT >/dev/null 2>&1
    iptables -I INPUT -p tcp --dport 22 -j ACCEPT >/dev/null 2>&1
    if ! ps | grep -q '[l]ighttpd' && [ -x /etc/init.d/lighttpd ]; then
        /etc/init.d/lighttpd start >> "$LOG_FILE" 2>&1 || true
    fi
    /etc/init.d/dropbear restart >> "$LOG_FILE" 2>&1 || /etc/init.d/dropbear start >> "$LOG_FILE" 2>&1 || true
    if ps | grep -q '[d]ropbear'; then
        log_msg "SSH (dropbear) started — login: root / password: toon"
    else
        log_msg "[WARN] dropbear process not detected after init.d start; attempting direct launch"
        [ -x /usr/sbin/dropbear ] && /usr/sbin/dropbear -r /etc/dropbear/dropbear_rsa_host_key >> "$LOG_FILE" 2>&1 || true
        if ps | grep -q '[d]ropbear'; then
            log_msg "SSH (dropbear) started directly — login: root / password: toon"
        else
            ROOT_ERRORS=$((ROOT_ERRORS + 1))
            log_msg "[FAIL] dropbear could not be started"
        fi
    fi
}

patch_timeserver_and_hosts() {
    if [ -f /etc/chrony.conf ]; then
        cp /etc/chrony.conf "${BACKUP_DIR}/chrony.conf.bak" 2>/dev/null
        sed -i '/^#server time\.quby\.nl/d; /^#initstepslew .* time\.quby\.nl/d' /etc/chrony.conf
        sed -i '/^bindaddress/d; /^bindcmdaddress/d' /etc/chrony.conf
        sed -i 's~^server time\.quby\.nl minpoll 8~#replaced by toon-root\nserver 0.nl.pool.ntp.org minpoll 8\nserver 1.nl.pool.ntp.org minpoll 8\nserver 2.nl.pool.ntp.org minpoll 8\nserver 3.nl.pool.ntp.org minpoll 8~g' /etc/chrony.conf
        sed -i 's~^server time-iot\.hub\.quby\.com minpoll 8~#replaced by toon-root\nserver 0.nl.pool.ntp.org minpoll 8\nserver 1.nl.pool.ntp.org minpoll 8\nserver 2.nl.pool.ntp.org minpoll 8\nserver 3.nl.pool.ntp.org minpoll 8~g' /etc/chrony.conf
        sed -i 's~^initstepslew .* time\.quby\.nl~#replaced by toon-root\ninitstepslew 30 0.nl.pool.ntp.org\ninitstepslew 30 1.nl.pool.ntp.org\ninitstepslew 30 2.nl.pool.ntp.org\ninitstepslew 30 3.nl.pool.ntp.org~g' /etc/chrony.conf
        sed -i 's~^initstepslew .* time-iot\.hub\.quby\.com~#replaced by toon-root\ninitstepslew 30 0.nl.pool.ntp.org\ninitstepslew 30 1.nl.pool.ntp.org\ninitstepslew 30 2.nl.pool.ntp.org\ninitstepslew 30 3.nl.pool.ntp.org~g' /etc/chrony.conf
    fi

    cp /etc/hosts "${BACKUP_DIR}/hosts.bak" 2>/dev/null
    sed -i '/ping\.quby\.nl/d; /api\.quby\.io/d' /etc/hosts
    printf '127.0.0.1    ping.quby.nl\n127.0.0.1    api.quby.io\n' >> /etc/hosts
    if ! grep -q "127\.0\.0\.1.*localhost" /etc/hosts 2>/dev/null; then
        printf '127.0.0.1\tlocalhost.localdomain\tlocalhost\t%s\n' "${HOSTNAME:-toon}" >> /etc/hosts
    fi

    if [ "$ARCH" = "nxt" ]; then
        mount -o remount,rw /mnt/persist/ >/dev/null 2>&1
        touch /mnt/persist/udhcpc-skip-prepend-google-pub-dns 2>/dev/null
        mount -o remount,ro /mnt/persist/ >/dev/null 2>&1
    else
        mkdir -p /mnt/persist 2>/dev/null
        touch /mnt/persist/udhcpc-skip-prepend-google-pub-dns 2>/dev/null
    fi
}

disable_quby_vpn_and_telemetry() {
    if [ -f /etc/inittab ]; then
        cp /etc/inittab "${BACKUP_DIR}/inittab.bak" 2>/dev/null
        sed -i 's~^#*ovpn:235~#ovpn:235~g' /etc/inittab
    fi

    if [ -f /qmf/var/hcb_bxtproxy-oidcIdToken.json ]; then
        rm -f /qmf/var/hcb_bxtproxy-oidcIdToken.json
        killall -9 hcb_bxtproxy >/dev/null 2>&1
    fi

    CFG_SCSYNC="/qmf/config/config_happ_scsync.xml"
    if [ -f "$CFG_SCSYNC" ]; then
        # Pauzeer happ_scsync zodat hij geen oude <activated>0</activated> uit RAM terugschrijft bij herstart
        killall -STOP happ_scsync >/dev/null 2>&1 || true
        [ ! -f "${BACKUP_DIR}/config_happ_scsync.xml.bak" ] && cp "$CFG_SCSYNC" "${BACKUP_DIR}/config_happ_scsync.xml.bak" 2>/dev/null
        sed -i 's~Standalone~Toon~g' "$CFG_SCSYNC"
        sed -i 's~<activated> *0 *</activated>~<activated>1</activated>~g' "$CFG_SCSYNC"
        sed -i 's~<wizardDone> *0 *</wizardDone>~<wizardDone>1</wizardDone>~g' "$CFG_SCSYNC"
        sed -i 's~<SoftwareUpdates>0</SoftwareUpdates>~<SoftwareUpdates>1</SoftwareUpdates>~g' "$CFG_SCSYNC"
        sed -i 's~<ElectricityDisplay>0</ElectricityDisplay>~<ElectricityDisplay>1</ElectricityDisplay>~g' "$CFG_SCSYNC"
        sed -i 's~<GasDisplay>0</GasDisplay>~<GasDisplay>1</GasDisplay>~g' "$CFG_SCSYNC"
        sed -i 's~<EndDate>[^<]*</EndDate>~<EndDate>-1</EndDate>~g' "$CFG_SCSYNC"
        sed -i 's/<feature>boilerMonitoring<\/feature>//g; s/<feature>wasteChecker<\/feature>//g' "$CFG_SCSYNC"
        if [ "$ARCH" = "nxt" ] && ! tr -d ' \t\r\n' < "$CFG_SCSYNC" | grep -q "<feature>displayAutoBrightness"; then
            sed -i 's~</features>~<feature>displayAutoBrightness</feature></features>~' "$CFG_SCSYNC"
        fi
        sync
        killall -9 happ_scsync >/dev/null 2>&1 || true
        grep -q "<activated>1</activated>" "$CFG_SCSYNC" 2>/dev/null && log_msg "Patched config_happ_scsync.xml (activated=1)"
    fi

    TENANT_XML="/HCBv2/etc/qmf_tenant.xml"
    [ -L "$TENANT_XML" ] && TENANT_XML="/qmf/var/tenantdir/qmf_tenant.xml"
    if [ -f "$TENANT_XML" ]; then
        sed -i '/datalab\.toon\.eu/d; /bd\.toon\.eu/d; /quby\.count\.ly/d' "$TENANT_XML"
    fi

    [ -f /HCBv2/etc/qmf_release.xml ] && sed -i 's/<enforceWhitelist>1/<enforceWhitelist>0/' /HCBv2/etc/qmf_release.xml

    TENANT_JSON="/HCBv2/qml/config/TenantSettings.json"
    [ -L "$TENANT_JSON" ] && TENANT_JSON="/qmf/var/tenantdir/TenantSettings.json"
    if [ -f "$TENANT_JSON" ]; then
        cp -L /HCBv2/qml/config/TenantSettings.json "${BACKUP_DIR}/TenantSettings.json.bak" 2>/dev/null
        for key in appBenchmarkEnabled appCustomerServiceEnabled appBoilerMonitorEnabled appWhatIsNewEnabled appWhatIsToonEnabled appStatusUsageEnabled appUpsellEnabled appHeatingOverviewEnabled; do
            sed -i "s/\"${key}\" *: true/\"${key}\": false/g" "$TENANT_JSON"
        done
        sed -i 's/"appWeather" *: "weather\(Int\)\{0,1\}"/"appWeather": ""/g' "$TENANT_JSON"
        sed -i 's/"nl_NL"$/"nl_NL","en_GB"/' "$TENANT_JSON"
    fi

    rm -f /HCBv2/etc/start.d/happ_weather /HCBv2/etc/start.d/happ_kpi /HCBv2/etc/start.d/hcb_log
    if [ -f /HCBv2/etc/qmf_hardware.xml ]; then
        sed -i '/happ_kpi/d; /happ_weather/d' /HCBv2/etc/qmf_hardware.xml
    fi

    if [ "$ARCH" = "qb2" ] && [ -f /etc/init.d/samba ] && ! grep -q "do not start nmbd" /etc/init.d/samba; then
        awk '/CONFIG_FILE/ && !done { print; print ""; print "# do not start nmbd on Toon 1"; print "exit 0"; done=1; next } { print }' /etc/init.d/samba > /etc/init.d/samba.tmp && mv -f /etc/init.d/samba.tmp /etc/init.d/samba
    fi

    if [ "$ARCH" = "nxt" ] && [ -d /etc/udhcpc.d ]; then
        printf '#!/bin/sh\n/sbin/wl PM 0 2>/dev/null\n' > /etc/udhcpc.d/90tsc
        chmod +x /etc/udhcpc.d/90tsc
    fi
}

patch_lighttpd_and_certs() {
    LIGHTTPD_CONF="/qmf/etc/lighttpd/lighttpd.conf"
    if [ -f "$LIGHTTPD_CONF" ] && ! grep -q '"sensors"' "$LIGHTTPD_CONF"; then
        cp "$LIGHTTPD_CONF" "${LIGHTTPD_CONF}.backup" 2>/dev/null
        awk '/\.tar\.bz2/ && !done { print; print "  \".json\" => \"application/json\","; print "  \"sensors\" => \"application/json\","; done=1; next } { print }' "$LIGHTTPD_CONF" > "${LIGHTTPD_CONF}.tmp" && mv -f "${LIGHTTPD_CONF}.tmp" "$LIGHTTPD_CONF"
        if [ ! -s "$LIGHTTPD_CONF" ] || ! grep -q '"sensors"' "$LIGHTTPD_CONF" 2>/dev/null; then
            [ -s "${LIGHTTPD_CONF}.backup" ] && cp "${LIGHTTPD_CONF}.backup" "$LIGHTTPD_CONF"
            log_msg "[WARN] Restored ${LIGHTTPD_CONF} backup after patch verification failed"
        fi
    fi

    if [ -n "$ASSET_BASE_URL" ]; then
        mkdir -p /usr/local/share/ca-certificates
        if curl -fNks --connect-timeout 3 --max-time 15 "${ASSET_BASE_URL}/cacert.pem" -o /tmp/mozilla.crt && [ -s /tmp/mozilla.crt ]; then
            mv -f /tmp/mozilla.crt /usr/local/share/ca-certificates/mozilla.crt
            /usr/sbin/update-ca-certificates >> "$LOG_FILE" 2>&1
            log_msg "Updated CA certificate store from local bundle"
        else
            rm -f /tmp/mozilla.crt
            log_msg "[WARN] Could not download local cacert.pem"
        fi
    fi
}

install_bundled_qml_app() {
    APP="$1"
    OPKG_REMOVE="${2:-0}"
    [ -n "$ASSET_BASE_URL" ] || return 1
    VER=$(curl -fNks --connect-timeout 3 --max-time 20 "${ASSET_BASE_URL}/${APP}-version.txt" | tr -d '\r\n')
    case "$VER" in
        "" | *[!A-Za-z0-9._-]*)
            log_msg "[WARN] Invalid version string for ${APP}"
            return 1
            ;;
    esac

    TMP_APP_DIR="/tmp/${APP}-install"
    rm -rf "$TMP_APP_DIR"
    mkdir -p "$TMP_APP_DIR" /qmf/qml/apps
    if curl -fNks --connect-timeout 3 --max-time 20 "${ASSET_BASE_URL}/${APP}.tar.gz" -o "${TMP_APP_DIR}/${APP}.tar.gz" && \
       tar -xzf "${TMP_APP_DIR}/${APP}.tar.gz" -C "$TMP_APP_DIR"; then
        rm -f "${TMP_APP_DIR}/${APP}.tar.gz"
        APPDIR=""
        for _d in "${TMP_APP_DIR}"/*; do
            if [ -d "$_d" ]; then
                APPDIR="$_d"
                break
            fi
        done
        HAS_APP_FILES=0
        if [ -n "$APPDIR" ]; then
            for _f in "$APPDIR"/*.qml "$APPDIR"/*.sh; do
                if [ -e "$_f" ]; then
                    HAS_APP_FILES=1
                    break
                fi
            done
        fi
        if [ -n "$APPDIR" ] && [ "$HAS_APP_FILES" = "1" ]; then
            FREE_KB=$(df -k /qmf/qml/apps 2>/dev/null | tail -n 1 | awk '{print $4}')
            if [ -n "$FREE_KB" ] && [ "$FREE_KB" -lt 128 ] 2>/dev/null; then
                log_msg "[WARN] Very little free space on /qmf/qml/apps (${FREE_KB} KB) for ${APP}"
            fi
            if [ "$OPKG_REMOVE" = "1" ] && opkg list-installed "$APP" 2>/dev/null | grep -q "$APP"; then
                opkg remove "$APP" >> "$LOG_FILE" 2>&1
            fi
            rm -rf "/qmf/qml/apps/${APP}"*
            if mv "$APPDIR" "/qmf/qml/apps/${APP}-${VER}"; then
                chmod +x "/qmf/qml/apps/${APP}-${VER}"/*.sh 2>/dev/null || true
                ln -s "/qmf/qml/apps/${APP}-${VER}" "/qmf/qml/apps/${APP}"
                rm -rf "$TMP_APP_DIR"
                log_msg "Installed ${APP} (${VER})"
                return 0
            fi
            log_msg "[WARN] Failed to move ${APP} into /qmf/qml/apps"
        else
            log_msg "[WARN] Extracted ${APP} archive appears incomplete"
        fi
    else
        log_msg "[WARN] Download or extraction failed for ${APP}"
    fi
    rm -rf "$TMP_APP_DIR"
    return 1
}

install_ui_mods_and_toonstore() {
    if [ "$VERS_MAJOR" -gt 4 ] || { [ "$VERS_MAJOR" -eq 4 ] && [ "$VERS_MINOR" -ge 16 ]; }; then
        if [ -n "$ASSET_BASE_URL" ] && [ -n "$RUNNINGVERSION" ]; then
            ZIP_NAME="resources-${ARCH}-${RUNNINGVERSION}.zip"
            log_msg "Checking firmware UI mod ${ZIP_NAME}..."
            if curl -fNks --connect-timeout 3 --max-time 25 "${ASSET_BASE_URL}/${ZIP_NAME}" -o "/tmp/${ZIP_NAME}" && unzip -tq "/tmp/${ZIP_NAME}" >/dev/null 2>&1; then
                [ -f /qmf/qml/resources-static-base.rcc ] && cp /qmf/qml/resources-static-base.rcc /qmf/qml/resources-static-base.rcc.backup
                [ -f /qmf/qml/resources-static-ebl.rcc ] && cp /qmf/qml/resources-static-ebl.rcc /qmf/qml/resources-static-ebl.rcc.backup
                unzip -oq "/tmp/${ZIP_NAME}" -d /qmf/qml >> "$LOG_FILE" 2>&1
                rm -f "/tmp/${ZIP_NAME}"
                log_msg "Installed UI mod ${ZIP_NAME}"
            else
                rm -f "/tmp/${ZIP_NAME}"
                log_msg "[INFO] No UI mod zip available for ${ARCH}-${RUNNINGVERSION} (SSH/root still works)"
            fi
        fi
    else
        INET_QML="/HCBv2/qml/apps/internetSettings/InternetSettingsApp.qml"
        if [ -f "$INET_QML" ] && ! grep -q "smStatus = _ST_TUNNEL;" "$INET_QML"; then
            sed -i '/smStatus = parseInt(statemachine)/a\  if ( smStatus == _ST_INTERNET ) { smStatus = _ST_TUNNEL; }' "$INET_QML"
        fi
        NOTIF_QML="/qmf/qml/qb/notifications/NotificationBar.qml"
        if [ -f "$NOTIF_QML" ] && ! grep -q "removeByTypeSubType(\"error\",\"network\")" "$NOTIF_QML"; then
            sed -i '/function show/a\ // hide network errors on rooted toon\nnotifications.removeByTypeSubType("error","network");' "$NOTIF_QML"
        fi
    fi

    if [ "$ARCH" = "nxt" ] || [ "$VERS_MAJOR" -gt 4 ] || { [ "$VERS_MAJOR" -eq 4 ] && [ "$VERS_MINOR" -ge 16 ]; }; then
        install_bundled_qml_app toonstore 1 || log_msg "[WARN] Could not install bundled ToonStore"
    fi
}

install_extra_ui_app() {
    case "$EXTRA_UI" in
        freetoon|retoon)
            if [ "$VERS_MAJOR" -lt 4 ] || { [ "$VERS_MAJOR" -eq 4 ] && [ "$VERS_MINOR" -lt 16 ]; }; then
                log_msg "[INFO] Firmware ${RUNNINGVERSION:-unknown} (<4.16) may use Qt4; preparing ${EXTRA_UI} scripts safely"
            fi
            install_bundled_qml_app "$EXTRA_UI" 0 || log_msg "[WARN] Could not install ${EXTRA_UI} app (SSH/stock Toon still works)"
            ;;
        *)
            return 0
            ;;
    esac
}

trigger_extra_ui_switch() {
    [ "$AUTO_SWITCH_UI" = "1" ] || return 0
    case "$EXTRA_UI" in
        freetoon)
            SCRIPT="/qmf/qml/apps/freetoon/freetoon.sh"
            if [ ! -s "$SCRIPT" ]; then
                log_msg "[WARN] FreeToon launcher script missing; keeping stock Toon GUI"
                return 0
            fi
            log_msg "Scheduling FreeToon download & UI switch (runs detached in 8s)..."
            (
                LOCK="/tmp/freetoon_setup.lock"
                mkdir "$LOCK" 2>/dev/null || exit 0
                trap 'rm -rf "$LOCK"' EXIT
                sleep 8
                if ! /bin/sh "$SCRIPT" >/var/log/freetoon-setup.log 2>&1; then
                    notify_ui "FreeToon install failed (check internet or /var/log/freetoon-setup.log)"
                    init q >/dev/null 2>&1 || true
                fi
            ) </dev/null >/dev/null 2>&1 &
            ;;
        retoon)
            SCRIPT="/qmf/qml/apps/retoon/retoon.sh"
            if [ ! -s "$SCRIPT" ]; then
                log_msg "[WARN] ReToon launcher script missing; keeping stock Toon GUI"
                return 0
            fi
            log_msg "Scheduling ReToon download & setup (runs detached in 8s)..."
            (
                LOCK="/tmp/retoon_setup.lock"
                mkdir "$LOCK" 2>/dev/null || exit 0
                trap 'rm -rf "$LOCK"' EXIT
                sleep 8
                printf '%s' "$([ "$ARCH" = "nxt" ] && echo toon2 || echo toon1)" > /tmp/retoon.board
                if [ "$ARCH" = "qb2" ]; then
                    DATA_FREE_KB=$(df -k /mnt/data 2>/dev/null | tail -n 1 | awk '{print $4}')
                    if [ -n "$DATA_FREE_KB" ] && [ "$DATA_FREE_KB" -lt 18000 ] 2>/dev/null; then
                        /bin/sh "$SCRIPT" cleanup >/var/log/retoon-setup.log 2>&1 || true
                    fi
                fi
                if ! /bin/sh "$SCRIPT" install >>/var/log/retoon-setup.log 2>&1; then
                    notify_ui "ReToon install failed (check space/internet or /var/log/retoon-setup.log)"
                fi
            ) </dev/null >/dev/null 2>&1 &
            ;;
    esac
}

install_tsc_helper() {
    if [ -n "$ASSET_BASE_URL" ]; then
        if curl -fNks --connect-timeout 3 --max-time 15 "${ASSET_BASE_URL}/tsc_helper.sh" -o /usr/bin/tsc.new && [ -s /usr/bin/tsc.new ] && sh -n /usr/bin/tsc.new 2>/dev/null; then
            mv -f /usr/bin/tsc.new /usr/bin/tsc
            chmod +x /usr/bin/tsc
            if [ -f /etc/inittab ] && ! grep -q "^tscs:" /etc/inittab; then
                printf 'tscs:245:respawn:/usr/bin/tsc >/var/log/tsc 2>&1\n' >> /etc/inittab
            fi
            init q >/dev/null 2>&1
            log_msg "Installed rewritten /usr/bin/tsc helper daemon"
        else
            rm -f /usr/bin/tsc.new
            ROOT_ERRORS=$((ROOT_ERRORS + 1))
            log_msg "[FAIL] Could not validate or install /usr/bin/tsc helper"
        fi
    fi
}

# --- Main ---
ROOT_ERRORS=0
ROOT_LOCK="/tmp/toon_root_running.lock"
ROOT_DONE="/tmp/toon_root_done"
if [ -f "$ROOT_DONE" ]; then
    exit 0
fi
if ! mkdir "$ROOT_LOCK" 2>/dev/null; then
    exit 0
fi
trap 'rm -rf "$ROOT_LOCK"' EXIT

mkdir -p "$BACKUP_DIR" /qmf/www/rsrc /mnt/data/tsc/appData
printf 'Rooting your Toon (self-contained)\n' > "$LOG_FILE"
notify_ui "Rooting your Toon - please wait"

detect_arch_and_version
open_initial_firewall
install_dropbear_and_password
patch_timeserver_and_hosts
disable_quby_vpn_and_telemetry
patch_lighttpd_and_certs
install_ui_mods_and_toonstore
install_extra_ui_app
install_tsc_helper

trigger_extra_ui_switch
if [ "$ROOT_ERRORS" -eq 0 ] && ps | grep -q '[d]ropbear' && [ -x /usr/bin/tsc ]; then
    log_msg "Local root script checks passed (Dropbear active, /usr/bin/tsc installed); awaiting live SSH proof"
    touch "$ROOT_DONE" 2>/dev/null || true
else
    ROOT_ERRORS=$((ROOT_ERRORS + 1))
    log_msg "[WARN] Root script finished with ${ROOT_ERRORS} error(s) — verify SSH & /usr/bin/tsc manually!"
fi
log_msg "Finished fixing files!"
log_msg "### Reached End Of Job ###"
sync
killall -9 qt-gui >/dev/null 2>&1
