# Whether the station is free: no call, no session, no playback.
#
# Sourced by ram-install.bash and put in front of HA's display scripts, so it
# stays POSIX sh. PROC may point at a test root.

# The answering machine's call state, 0 when idle. The request *#8**35## on
# mqttlcm.rawFrame is answered with *#8**35*<state>*..## on mqttlcm. When
# another frame comes first, it asks again, three times at most.
call_state() {
    local id reply state
    for _ in 1 2 3; do
        read -r id < "${PROC:-/proc}/sys/kernel/random/uuid" || return 1
        reply=$(timeout 5 mosquitto_rr -h 127.0.0.1 -p 60000 -t mqttlcm.rawFrame -e mqttlcm \
            -W 4 -m "{\"id\":\"c3x2-state-$id\",\"jsonrpc\":\"2.0\",\"method\":\"mqttlcm.rawFrame\",\"rawFrame\":\"*#8**35##\"}") ||
            continue
        case "$reply" in
        *'"rawFrame"'*'"*#8**35*'[0-9]*) ;;
        *) continue ;;
        esac
        state=${reply#*\"\*#8\*\*35\*}
        reply=${state#"${state%%[!0-9]*}"}
        state=${state%%[!0-9]*}
        case "$reply" in
        \**) printf '%s\n' "$state"; return 0 ;;
        esac
    done
    return 1
}

# No playback stream is open on either sound card.
sound_closed() {
    local name
    for name in tas scs; do
        grep -qx closed "${PROC:-/proc}/asound/$name/pcm0p/sub0/status" 2>/dev/null || return 1
    done
}

# 0: no call, no session. 1: busy. 2: the state cannot be read.
station_idle() {
    local state
    state=$(call_state) || return 2
    [ "$state" = 0 ] && sound_closed || return 1
    # A call that is just ending is confirmed on the bus a moment later.
    sleep 1
    state=$(call_state) || return 2
    [ "$state" = 0 ] || return 1
}
