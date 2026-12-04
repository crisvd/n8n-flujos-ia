#!/bin/sh
# Imports every workflow file, then publishes (activates) those marked "active": true.
# n8n 3.x only supports --activeState in queue mode, so activation is a separate, explicit step.
set -eu
n8n import:workflow --separate --input=/workflows
for f in /workflows/*.json; do
  if grep -q "\"active\": true" "$f"; then
    id=$(sed -n 's/^  "id": "\(.*\)",$/\1/p' "$f")
    echo "publishing $id"
    n8n publish:workflow --id="$id"
  fi
done
