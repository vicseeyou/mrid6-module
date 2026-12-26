#!/usr/bin/env bash
set -Eeuo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
kernel_release="${1:-$(uname -r)}"
kernel_build="/lib/modules/${kernel_release}/build"

if [[ ! -e "$kernel_build/Makefile" ]]; then
  printf 'Missing kernel headers/build tree for %s: %s\n' "$kernel_release" "$kernel_build" >&2
  printf 'Install the matching CachyOS kernel headers, then run this script again.\n' >&2
  exit 1
fi

compiler_args=()
if grep -q '^CONFIG_CC_IS_CLANG=y$' "$kernel_build/.config"; then
  compiler_args=(LLVM=1)
fi
make -C "$kernel_build" M="$source_dir" "${compiler_args[@]}" modules
printf '\nBuilt module: %s/bitland-mifs-wmi.ko\n' "$source_dir"
