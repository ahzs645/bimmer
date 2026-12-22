#!/bin/sh
# Put the browser game under the page: CLIENT=folder client.sh world.zip site
#
# CLIENT is an unpacked self-host.zip of minecraft-web-client (its dist/ inside).
set -e
world="$1"; site="$2"; play="$2/play"
rm -rf "$play" && mkdir -p "$play" && cp -r "$CLIENT"/dist/* "$play/"
cp "$world" "$play/world.zip"
cp "$(dirname "$0")/../../renderers/mcweb/unbc_world.zip" "$play/ifc.zip"      # the earlier model, from the IFC

# Its mesher asks for /wasm_mesher_bg.wasm at the root of the host. Under a
# subpath that is a 404 and every chunk stays empty: ask next to the worker.
sed -i 's|"/wasm_mesher_bg.wasm"|"wasm_mesher_bg.wasm"|g' "$play/mesherWasm.js"
! grep -rl '"/wasm_mesher_bg.wasm"' "$play/"

# GitHub serves .zip as application/x-zip-compressed, and the client only takes
# application/zip without complaint.
sed -i 's|startsWith("application/zip")|startsWith("application/")|g' "$play"/static/js/index.*.js
grep -q 'startsWith("application/")' "$play"/static/js/index.*.js

# Open the campus straight away unless the address asks for another world.
sed -i 's|<head>|<head><script>if(!location.search)location.replace(location.pathname+"?map=world.zip\&setting=renderDebug:%22none%22"+location.hash)</script>|' "$play/index.html"
grep -q 'map=world.zip&setting=renderDebug' "$play/index.html"

# The game used to live at the root and left a service worker there, which would
# go on answering with the old page. This one takes its place and leaves. Caches
# are shared by every site on the host, so it drops only its own.
cat > "$site/service-worker.js" <<'JS'
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.endsWith(self.registration.scope)) await caches.delete(k)
  await self.registration.unregister()
  for (const c of await self.clients.matchAll({ type: 'window' })) if (!c.url.includes('/play/')) c.navigate(c.url)
})()))
JS
