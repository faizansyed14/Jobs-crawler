#!/bin/sh
# Crawler worker entrypoint.
# Starts a virtual display so the browser fallback can run a *headed* Chrome
# (headed Chrome passes Cloudflare checks far more often than headless),
# then hands PID 1 to Python so `docker stop` cancels the crawl cleanly.
set -e
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 2>/dev/null || true
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/dev/null 2>&1 &
export DISPLAY=:99
exec python main.py worker
