#!/bin/sh
set -eu
harmony_root=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd -P)
exec /bin/sh "$harmony_root/server/install-runtime" --launch "$@"
