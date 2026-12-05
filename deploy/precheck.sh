#!/usr/bin/env bash
# ExecStartPre: refuse to start while another program (e.g. a manual test session) draws on the screen.
# Boot splash players are expected: they hand the screen over to Nexus Screen themselves. Recognised players
# (keep in sync with PLAYER_MARKERS in nexus/splash.py): Nexus Screen's splash/player.py and Nexus Video's
# nexus-video/player.py. Only the first was listed before, so Nexus Video's player counted as a foreign client.
#
# Holders come from fuser (psmisc) when installed, otherwise from /proc/<pid>/fd. Without the fallback a
# system lacking psmisc reported no holders at all and the check silently let a second display client start.
FB="${NEXUS_FB:-/dev/fb0}"

fb_holders() {
    if command -v fuser >/dev/null 2>&1; then
        fuser "$FB" 2>/dev/null
        return
    fi
    local target fd pid
    target="$(readlink -f "$FB" 2>/dev/null || printf '%s' "$FB")"
    for fd in /proc/[0-9]*/fd/*; do
        [ "$(readlink -f "$fd" 2>/dev/null)" = "$target" ] || continue
        pid="${fd#/proc/}"
        printf '%s\n' "${pid%%/*}"
    done | sort -un
}

holders=""
for pid in $(fb_holders); do
    [ "$pid" = "$$" ] && continue
    tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -qE "(splash|nexus-video)/player\.py" && continue
    holders="$holders $pid"
done
if [ -n "${holders// /}" ]; then
    echo "nexus-screen: $FB in use by pid(s):$holders — not starting a second display client" >&2
    exit 1
fi
exit 0
