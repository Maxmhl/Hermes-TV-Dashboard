#!/bin/bash
# Spielt den Dashboard-Stream direkt auf dem HDMI-Ausgang ab (ohne Desktop).
set -u
# shellcheck disable=SC1091
[ -f /etc/hermes-tv/agent.env ] && . /etc/hermes-tv/agent.env

STREAM_URL="${STREAM_URL:-http://server:6789/stream.ts}"

exec mpv \
    --vo=drm --hwdec=v4l2m2m-copy \
    --profile=low-latency --untimed --cache=no \
    --rtsp-transport=tcp --network-timeout=5 \
    --no-audio --osc=no --osd-level=0 --no-input-default-bindings --really-quiet \
    --fullscreen --keepaspect=yes \
    "$STREAM_URL"
