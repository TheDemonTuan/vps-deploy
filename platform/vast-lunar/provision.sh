#!/bin/bash
# First boot of a lunar-rewind Vast.ai instance (vastai/linux-desktop; platform/vast-lunar/vast-lunar
# sets this as its PROVISIONING_SCRIPT): Lunar Client and shader packs for the desktop user, so Rewind
# can render recordings with shaders.
set -euo pipefail
U=user
H=/home/$U
MC=$H/.minecraft

# Lunar's official Linux build is an AppImage; containers have no FUSE, so run it extracted.
curl -fsSL -o /tmp/lunar.AppImage "https://api.lunarclientprod.com/site/download?os=linux"
chmod +x /tmp/lunar.AppImage
(cd /tmp && ./lunar.AppImage --appimage-extract >/dev/null)
rm -rf /opt/lunar /tmp/lunar.AppImage
mv /tmp/squashfs-root /opt/lunar

# Ultralight (Lunar's in-game UI, Rewind editor included) segfaults in CompositeWithMaskParallel
# when it sizes its thread pool from a many-core host (72 threads seen); report 8 CPUs to it.
cc -shared -fPIC -O2 -o /opt/lunar/nprocs.so -x c - <<'EOF'
int get_nprocs(void) { return 8; }
int get_nprocs_conf(void) { return 8; }
EOF

# vglrun: hardware OpenGL on the virtual display, inherited by the game the launcher starts;
# --no-sandbox: containers have no user namespaces for Electron's sandbox.
for f in /usr/share/applications/lunarclient.desktop "$H/Desktop/Lunar Client.desktop"; do
  mkdir -p "$(dirname "$f")"
  cat >"$f" <<'EOF'
[Desktop Entry]
Type=Application
Name=Lunar Client
Exec=env LD_PRELOAD=/opt/lunar/nprocs.so vglrun /opt/lunar/AppRun --no-sandbox %U
Icon=/opt/lunar/lunarclient.png
Terminal=false
Categories=Game;
EOF
  chmod +x "$f"
done

# `vast-lunar music`: YouTube refuses yt-dlp from datacenter IPs such as the bot's node, not from Vast hosts.
curl -fsSL -o /usr/local/bin/yt-dlp https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux
chmod +x /usr/local/bin/yt-dlp

# Shader packs (Iris, built into Lunar for 1.16+), newest Iris build of each from Modrinth.
mkdir -p "$MC/shaderpacks" "$MC/resourcepacks"
for slug in complementary-reimagined complementary-unbound photon-shader bliss-shader bsl-shaders; do
  read -r url name < <(curl -fsSL "https://api.modrinth.com/v2/project/$slug/version?loaders=%5B%22iris%22%5D" | jq -r '.[0].files[0] | "\(.url) \(.filename)"')
  if [ "$slug" = complementary-unbound ]; then unbound=$name; fi
  curl -fsSL -o "$MC/shaderpacks/$name" "$url"
done

# Render defaults: Complementary Unbound always on, brightened for night footage (moonlight,
# night sky, ambient, caves, block light), long sharp shadows, less fog; far, sharp view.
mkdir -p "$MC/config"
printf 'enableShaders=true\nshaderPack=%s\n' "$unbound" >"$MC/config/iris.properties"
cat >"$MC/shaderpacks/$unbound.txt" <<'EOF'
LIGHT_COLOR_MULTS=true
LIGHT_NIGHT_I=1.80
ATM_COLOR_MULTS=true
ATM_NIGHT_I=1.50
AMBIENT_MULT=150
CAVE_LIGHTING=200
XLIGHT_I=1.20
XLIGHT_CURVE=0.80
shadowDistance=256.0
SHADOW_QUALITY=3
SSAO_QUALI_DEFINE=3
LIGHTSHAFT_QUALI_DEFINE=3
ANISOTROPIC_FILTER=16
IMAGE_SHARPENING=7
ATM_FOG_DISTANCE=200
EOF
cat >"$MC/options.txt" <<'EOF'
renderDistance:32
entityDistanceScaling:5.0
gamma:1.0
biomeBlendRadius:5
EOF
# No KWallet: its first-use dialog (Lunar asks for a wallet) would cover the launcher.
mkdir -p "$H/.config"
printf '[Wallet]\nEnabled=false\nFirst Use=false\n' >"$H/.config/kwalletrc"

chown -R "$U" "$H/Desktop" "$H/.config" "$MC"
mkdir -p /workspace
# `vast-lunar pull` only picks up videos newer than this marker.
touch /workspace/.lunar-provisioned
