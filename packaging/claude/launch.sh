#!/bin/sh
set -eu
harmony_root=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd -P)
harmony_executable=$(/bin/sh "$harmony_root/server/install-runtime")
exec "$harmony_executable" "$@"
