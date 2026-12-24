#!/bin/sh
# Compile the decoder for compressed SACD images and the sound effects. Compiled copies for this
# kind of computer may already be here; without a C compiler those are kept.
set -eu
cd "$(dirname "$0")/../liner"
command -v cc >/dev/null || exit 0
for name in dst effects; do
  lib="_$name-$(uname -m).so"
  [ -e "$lib" ] && [ "$lib" -nt "$name.c" ] && continue
  cc -O3 -fno-math-errno -fno-trapping-math -fPIC -shared -Wall -Wextra -o "$lib.new" "$name.c"
  mv "$lib.new" "$lib"
done
