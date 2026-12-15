#!/bin/sh
set -eu
cd "$(dirname "$0")"
./sim start
open http://127.0.0.1:8765/
