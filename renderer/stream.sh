#!/bin/bash
# Nimmt den X-Bildschirm auf und schickt ihn als H.264 an go2rtc.
set -u

BREITE="${BREITE:-1920}"
HOEHE="${HOEHE:-1080}"
FPS="${FPS:-30}"
BITRATE="${BITRATE:-5M}"
ENCODER="${ENCODER:-auto}"               # auto | nvenc | x264
ZIEL="${STREAM_ZIEL:-rtsp://go2rtc:8554/hermes-tv}"

log() { echo "[encoder] $*"; }

if [ "$ENCODER" = "auto" ]; then
    if nvidia-smi >/dev/null 2>&1 && ffmpeg -hide_banner -encoders 2>/dev/null | grep -q h264_nvenc; then
        ENCODER=nvenc
    else
        ENCODER=x264
    fi
fi

if [ "$ENCODER" = "nvenc" ]; then
    VIDEO=(-c:v h264_nvenc -preset p1 -tune ll -rc cbr -b:v "$BITRATE" -maxrate "$BITRATE" -bufsize "$BITRATE"
           -profile:v high -bf 0 -g "$FPS" -forced-idr 1)
else
    VIDEO=(-c:v libx264 -preset veryfast -tune zerolatency -b:v "$BITRATE" -maxrate "$BITRATE" -bufsize "$BITRATE"
           -profile:v high -bf 0 -g "$FPS" -x264-params "keyint=$FPS:min-keyint=$FPS:scenecut=0")
fi

log "Encoder: $ENCODER, ${BREITE}x${HOEHE} @ ${FPS} fps, $BITRATE → $ZIEL"
while true; do
    ffmpeg -hide_banner -loglevel warning -nostdin \
        -f x11grab -draw_mouse 0 -framerate "$FPS" -video_size "${BREITE}x${HOEHE}" -i "${DISPLAY:-:0}.0" \
        -pix_fmt yuv420p "${VIDEO[@]}" -bsf:v dump_extra=freq=keyframe \
        -an -f rtsp -rtsp_transport tcp "$ZIEL"
    log "ffmpeg beendet (Code $?), Neustart in 2 s"
    sleep 2
done
