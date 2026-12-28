#!/bin/bash
# Build app/guacd.tar.gz: guacd with RDP support and the libraries it needs, taken unchanged
# from the official Apache Guacamole image. Docker is needed only here, not on the user's NAS.
set -eu
cd "$(dirname "$0")/.."
IMAGE="guacamole/guacd@sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f"   # 1.6.0
W="$(mktemp -d)"
trap 'rm -rf "${W}"' EXIT
mkdir "${W}/root"
docker run --rm --network none --entrypoint sh "${IMAGE}" -c '
P=/opt/guacamole
{ echo $P/sbin/guacd; ls $P/lib/libguac-client-rdp.so* $P/lib/freerdp2/*.so; } > /tmp/start
{ cat /tmp/start; for f in $(cat /tmp/start); do ldd $f 2>/dev/null; done | grep -oE "/[^ ]+\.so[^ ]*"
  echo /lib/ld-musl-x86_64.so.1; echo /lib/libc.musl-x86_64.so.1; } | sort -u |
while read -r f; do echo "$f"; readlink -f "$f"; done | sort -u | sed "s#^/##" > /tmp/list
cd / && tar cf - -T /tmp/list' | tar xf - -C "${W}/root"
# mount points for the sandbox
mkdir -p "${W}"/root/{proc,sys,dev,run,tmp,var/tmp,data,etc}
for n in $(find "${W}/root" -type f -exec readelf -d {} \; 2>/dev/null | grep -oP 'NEEDED.*\[\K[^]]+' | sort -u); do
    [ -n "$(find "${W}/root" -name "${n}")" ] || { echo "missing library: ${n}" >&2; exit 1; }
done
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=u=rwX,go=rX -cf - -C "${W}/root" . | gzip -9n > app/guacd.tar.gz
ls -l app/guacd.tar.gz
sha256sum app/guacd.tar.gz
