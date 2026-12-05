# Renderer: Xorg (NVIDIA, virtueller Bildschirm) oder Xvfb, Chromium im Kiosk-Modus, ffmpeg-Encoder.
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=all

RUN apt-get update && apt-get install -y --no-install-recommends \
        chromium \
        xserver-xorg-core xserver-xorg-legacy xvfb x11-utils \
        ffmpeg socat procps ca-certificates curl libvulkan1 \
        fonts-dejavu-core fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

COPY xorg-nvidia.conf /etc/hermes-tv/xorg-nvidia.conf
COPY entrypoint.sh stream.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/entrypoint.sh /usr/local/bin/stream.sh

EXPOSE 9223
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
