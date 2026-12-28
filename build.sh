#!/bin/bash
# Run the tests, then build an unsigned package. Needs python3 and fnpack (part of fnOS).
set -eu
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
for t in tests/test_*.py; do
    echo "== ${t}"
    (cd tests && python3 -W ignore "$(basename "${t}")")
done
[ -f app/guacd.tar.gz ] || bash tools/make-guacd.sh
VERSION="$(sed -n 's/^version *= *//p' manifest)"
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT
cp -r app cmd config manifest ICON.PNG ICON_256.PNG "${STAGE}/"
mkdir "${STAGE}/wizard"
chmod 755 "${STAGE}"/cmd/*
fnpack build --nosign -d "${STAGE}"
mv vmtune.fpk "vmtune-${VERSION}.fpk"
sha256sum "vmtune-${VERSION}.fpk"
