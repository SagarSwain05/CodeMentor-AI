#!/bin/sh
set -eu
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
git apply --check "$script_dir/fix.patch"
git apply "$script_dir/fix.patch"
mkdir -p /logs/artifacts
cp "$script_dir/fix.patch" /logs/artifacts/solution.patch
