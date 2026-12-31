#!/usr/bin/env bash
# Sets up this Raspberry Pi as the external camera of a box (EXTERNAL_CAMERA
# setting): see the documentation of the external camera.
#
#     bash setup_external_camera.sh <address of the box Raspberry Pi> [options]
#
# The options are passed to server.py (--camera, --port, --stream-port,
# --directory). Run it as the user of this Raspberry Pi, without sudo: it asks
# for sudo itself. It can be run again, for example with the address of
# another box. It:
#
#   1. installs what is missing: picamera2, OpenCV, ffmpeg, rsync, chrony and
#      the SSH server (nothing, on a Raspberry Pi with the Training Village
#      image);
#   2. turns on SSH, so the box Raspberry Pi can take the videos;
#   3. makes chrony take the time only from the box Raspberry Pi;
#   4. creates and starts the external_camera service, which runs server.py of
#      this copy of Training Village every time the Raspberry Pi starts.

set -euo pipefail

CHRONY_CONF=/etc/chrony/chrony.conf
SERVICE_FILE=/etc/systemd/system/external_camera.service
PACKAGES="python3-picamera2 python3-opencv ffmpeg rsync chrony openssh-server"
BLOCK_START="# >>> external camera (setup_external_camera.sh) >>>"
BLOCK_END="# <<< external camera <<<"
COMMENTED="#(external camera) "
TMP_FILE=""

chrony_client_conf() {
    # The chrony configuration of stdin, written to stdout, changed to take
    # the time only from the box at $1: the lines of other time sources are
    # commented out, and the server line is added (with maxslewrate, if the
    # file has none) between BLOCK_START and BLOCK_END, replacing the ones of
    # an earlier run. The rest is kept: the allow and local lines of a box are
    # harmless here.
    awk -v box="$1" -v start="$BLOCK_START" -v end="$BLOCK_END" \
        -v commented="$COMMENTED" '
        $0 == start { skip = 1; next }
        skip { if ($0 == end) skip = 0; next }
        $1 ~ /^(pool|server|peer|sourcedir)$/ { print commented $0; next }
        $1 == "maxslewrate" { slew = 1 }
        { print }
        END {
            print start
            print "# the time is taken only from the box Raspberry Pi"
            print "server " box " iburst minpoll 2 maxpoll 4 prefer"
            if (!slew) print "maxslewrate 500"
            print end
        }
    '
}

service_unit() {
    # The systemd unit that runs server.py ($3) with python ($2) as the user
    # $1, with the folder of Training Village ($4) in PYTHONPATH (for the web
    # view, village/scripts/camera_stream.py); the rest are server.py options.
    local user="$1" python="$2" server="$3" repo="$4"
    shift 4
    local options=""
    if [ "$#" -gt 0 ]; then
        options=" $*"
    fi
    cat <<EOF
[Unit]
Description=Training Village external camera
Wants=network-online.target
After=network-online.target

[Service]
User=$user
Environment=PYTHONPATH=$repo
Environment=PYTHONUNBUFFERED=1
ExecStart=$python $server$options
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
}

option_value() {
    # The value of the server.py option $1 in the rest of the arguments
    # ("--port 8001" or "--port=8001"), or $2 if it is not there.
    local name="$1" value="$2"
    shift 2
    while [ "$#" -gt 0 ]; do
        case "$1" in
            "$name="*) value="${1#*=}" ;;
            "$name") if [ "$#" -gt 1 ]; then value="$2"; shift; fi ;;
        esac
        shift
    done
    echo "$value"
}

fail() {
    echo "ERROR: $*" >&2
    exit 1
}

main() {
    if [ "$#" -lt 1 ] || [ -z "$1" ] || [ "${1#-}" != "$1" ]; then
        fail "usage: bash $(basename "$0") <address of the box Raspberry Pi> [options of server.py]"
    fi
    if [ "$(id -u)" -eq 0 ]; then
        fail "run it as the user of this Raspberry Pi, without sudo (it asks for sudo itself)"
    fi
    local box="$1"
    shift

    local here repo server python user
    here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    repo="$(cd "$here/../.." && pwd)"
    server="$here/server.py"
    python=/usr/bin/python3
    user="$(id -un)"
    [ -f "$server" ] || fail "$server not found"
    local addresses
    addresses="$(hostname -I 2>/dev/null || true)"
    case " $addresses " in
        *" $box "*) fail "$box is this Raspberry Pi: give the address of the box Raspberry Pi" ;;
    esac
    if pgrep -f "village/main.py" >/dev/null 2>&1; then
        echo "WARNING: Training Village is running on this Raspberry Pi: close it, it would take the camera."
    fi

    echo "== 1. Packages"
    local missing="" package
    for package in $PACKAGES; do
        if ! dpkg -s "$package" 2>/dev/null | grep -q "^Status: install ok installed"; then
            missing="$missing $package"
        fi
    done
    if [ -n "$missing" ]; then
        echo "Installing:$missing"
        sudo apt-get update
        # shellcheck disable=SC2086  # one argument per package
        sudo apt-get install -y --no-install-recommends $missing
    else
        echo "All installed."
    fi
    PYTHONPATH="$repo" "$python" -c "import picamera2" \
        || fail "picamera2 cannot be imported with $python"
    if ! PYTHONPATH="$repo" "$python" -c "import village.scripts.camera_stream" 2>/dev/null; then
        echo "WARNING: there will be no web view (OpenCV cannot be imported with $python)."
    fi

    echo "== 2. SSH"
    sudo ssh-keygen -A  # only the host keys that are missing
    sudo systemctl enable --now ssh
    echo "SSH is on."

    echo "== 3. Clock (chrony): the time of $box"
    if ! ping -c 1 -W 2 "$box" >/dev/null 2>&1; then
        echo "WARNING: $box does not answer now; the clock will follow it when it does."
    fi
    if [ ! -e "$CHRONY_CONF.before-external-camera" ]; then
        sudo cp "$CHRONY_CONF" "$CHRONY_CONF.before-external-camera"
    fi
    TMP_FILE="$(mktemp)"
    trap 'rm -f "$TMP_FILE"' EXIT
    chrony_client_conf "$box" <"$CHRONY_CONF" >"$TMP_FILE"
    sudo install -m 644 "$TMP_FILE" "$CHRONY_CONF"
    sudo systemctl restart chrony
    echo "chrony takes the time from $box (the original file: $CHRONY_CONF.before-external-camera)."

    echo "== 4. The external_camera service"
    service_unit "$user" "$python" "$server" "$repo" "$@" >"$TMP_FILE"
    sudo install -m 644 "$TMP_FILE" "$SERVICE_FILE"
    sudo systemctl daemon-reload
    sudo systemctl enable external_camera
    sudo systemctl restart external_camera

    local port stream_port address status=""
    port="$(option_value --port 8001 "$@")"
    stream_port="$(option_value --stream-port 8002 "$@")"
    address="$(echo "$addresses" | awk '{print $1}')"
    address="${address:-$(hostname)}"
    local waited=0
    while [ "$waited" -lt 20 ]; do  # it answers once the camera is opened
        sleep 1
        waited=$((waited + 1))
        status="$("$python" -c "
import json, urllib.request
s = json.load(urllib.request.urlopen('http://localhost:$port/status', timeout=2))
print(('camera: ' + (s['camera_model'] or 'open')) if s['camera_ok']
      else 'NO CAMERA: ' + (s['camera_error'] or 'it could not be opened'))
" 2>/dev/null)" && break
        status=""
    done
    if [ -z "$status" ]; then
        fail "the service does not answer: see its messages with journalctl -u external_camera"
    fi
    echo "The service is running ($status)."

    local web="http://$address:$stream_port" port_setting=""
    if [ "$stream_port" = 0 ]; then
        web="none (--stream-port 0)"
    fi
    if [ "$port" != 8001 ]; then
        port_setting=", EXTERNAL_CAMERA_PORT $port"
    fi
    cat <<EOF

Done: this Raspberry Pi is the external camera of $box.
  Web view, to aim and focus the camera: $web
  Its messages: journalctl -u external_camera
  Clock: in a minute, chronyc sources must show $box marked with ^*

Still to do:
  - Change the password of $user (passwd): SSH is on now.
  - Do not open Training Village on this Raspberry Pi: it would take the camera.
  - On the box Raspberry Pi ($box):
      * chrony must serve the time (allow line): see the documentation;
      * ssh-copy-id $user@$address
      * SETTINGS -> CAMERA SETTINGS: EXTERNAL_CAMERA ON,
        EXTERNAL_CAMERA_HOST $address, EXTERNAL_CAMERA_USER $user$port_setting
EOF
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    main "$@"
fi
