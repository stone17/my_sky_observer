#!/bin/sh
# Starts as root only long enough to make the volume-backed state directories writable
# by the unprivileged app user, then drops privileges. Volumes created by older images
# (which ran as root) are root-owned, which breaks atomic saves in /app/data.
set -e

APP_UID=10001
APP_GID=10001

if [ "$(id -u)" = "0" ]; then
    for dir in "$MSO_DATA_DIR" "$MSO_CACHE_DIR" "$MSO_SKYSHOT_INDEX"; do
        [ -n "$dir" ] || continue
        mkdir -p "$dir"
        # Only walk the tree when something is actually owned by someone else.
        if [ -n "$(find "$dir" \( ! -uid "$APP_UID" -o ! -gid "$APP_GID" \) -print -quit 2>/dev/null)" ]; then
            echo "Fixing ownership of $dir for uid $APP_UID" >&2
            chown -R "$APP_UID:$APP_GID" "$dir"
        fi
    done
    # setpriv keeps root's environment; point HOME at the app user's home so
    # libraries like astropy don't try to use /root/.astropy.
    export HOME=/home/mso USER=mso LOGNAME=mso
    exec setpriv --reuid="$APP_UID" --regid="$APP_GID" --init-groups -- "$@"
fi

exec "$@"
