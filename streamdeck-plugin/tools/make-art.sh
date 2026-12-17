#!/bin/sh
# Regenerates every image the plugin uses from the ChaosQueue button art. Needs ImageMagick (magick).
# Key pictures 72x72 (+@2x 144x144); "-off" is the dimmed picture for "not available right now".
set -e
cd "$(dirname "$0")/.."
SRC=../app/static/img
OUT=com.angelwreck.chaosqueue.sdPlugin/imgs
mkdir -p "$OUT/actions"

key() {  # key <name> <source png>
  magick "$2" -resize 144x144 -background none -gravity center -extent 144x144 PNG32:"$OUT/actions/$1@2x.png"
  magick "$OUT/actions/$1@2x.png" -resize 72x72 PNG32:"$OUT/actions/$1.png"
  magick "$OUT/actions/$1@2x.png" -channel RGB -modulate 40,25 +channel PNG32:"$OUT/actions/$1-off@2x.png"
  magick "$OUT/actions/$1-off@2x.png" -resize 72x72 PNG32:"$OUT/actions/$1-off.png"
}
key previous "$SRC/previous.png"
key play     "$SRC/play.png"
key next     "$SRC/next_track.png"

# Kill Video: a static eye with a slash through it (no animation)
magick -size 144x144 xc:'#2a1030' -fill none -stroke '#ffffff' -strokewidth 7 \
  -draw "ellipse 72,72 52,32 0,360" -fill '#ffffff' -stroke none -draw "circle 72,72 72,86" \
  -stroke '#ff4d6d' -strokewidth 9 -draw "line 28,118 116,26" PNG32:"$OUT/actions/kill@2x.png"
magick "$OUT/actions/kill@2x.png" -resize 72x72 PNG32:"$OUT/actions/kill.png"

# Neo infobar picture (list + state)
magick -size 144x144 xc:'#1b1230' -fill none -stroke '#ffffff' -strokewidth 6 -draw "roundrectangle 16,46 128,98 8,8" \
  -fill '#ffffff' -stroke none -draw "rectangle 28,58 100,64" -draw "rectangle 28,76 76,82" PNG32:"$OUT/actions/infobar@2x.png"
magick "$OUT/actions/infobar@2x.png" -resize 72x72 PNG32:"$OUT/actions/infobar.png"

# Action-list icons: white on transparent, 20x20 and 40x40
icon() {  # icon <name> <draw commands on a 40x40 canvas>
  name=$1; shift
  magick -size 40x40 xc:none -fill white -stroke none "$@" PNG32:"$OUT/actions/$name-icon@2x.png"
  magick "$OUT/actions/$name-icon@2x.png" -resize 20x20 PNG32:"$OUT/actions/$name-icon.png"
}
icon previous -draw "rectangle 8,10 12,30" -draw "polygon 32,10 32,30 14,20"
icon next     -draw "rectangle 28,10 32,30" -draw "polygon 8,10 8,30 26,20"
icon play     -draw "polygon 12,8 12,32 32,20"
magick -size 40x40 xc:none -fill none -stroke white -strokewidth 3 -draw "ellipse 20,20 15,9 0,360" -draw "line 6,35 34,5" PNG32:"$OUT/actions/kill-icon@2x.png"
magick "$OUT/actions/kill-icon@2x.png" -resize 20x20 PNG32:"$OUT/actions/kill-icon.png"
magick -size 40x40 xc:none -fill none -stroke white -strokewidth 3 -draw "roundrectangle 4,12 36,28 3,3" PNG32:"$OUT/actions/infobar-icon@2x.png"
magick "$OUT/actions/infobar-icon@2x.png" -resize 20x20 PNG32:"$OUT/actions/infobar-icon.png"

# Plugin and category icons
magick "$SRC/icon-192.png" -resize 512x512 -background none -gravity center -extent 512x512 PNG32:"$OUT/plugin@2x.png"
magick "$OUT/plugin@2x.png" -resize 256x256 PNG32:"$OUT/plugin.png"
magick "$SRC/icon-192.png" -resize 56x56 -background none -gravity center -extent 56x56 PNG32:"$OUT/category@2x.png"
magick "$OUT/category@2x.png" -resize 28x28 PNG32:"$OUT/category.png"
echo "art written to $OUT"
