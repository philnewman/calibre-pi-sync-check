#!/bin/sh
# Builds pi-sync-check.zip, ready for Calibre's "Load plugin from file".
set -e
cd "$(dirname "$0")"
rm -f pi-sync-check.zip
cd plugin
zip -q -X ../pi-sync-check.zip plugin-import-name-pi_sync_check.txt __init__.py engine.py ui.py
