#!/bin/sh
# Compile the decoder for compressed SACD images. A compiled copy for this kind of
# computer may already be here; without a C compiler that one is kept.
set -eu
cd "$(dirname "$0")/../liner"
command -v cc >/dev/null || exit 0
[ -e "_dst-$(uname -m).so" ] && [ "_dst-$(uname -m).so" -nt dst.c ] && exit 0
cc -O3 -fPIC -shared -Wall -Wextra -o "_dst-$(uname -m).so.new" dst.c
mv "_dst-$(uname -m).so.new" "_dst-$(uname -m).so"
