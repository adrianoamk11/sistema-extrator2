const VERSION=26;
const CACHE='bartie-pwa-v'+VERSION;
const ASSETS=['/','/index.html','/manifest.webmanifest','/icon-192.png','/icon-512.png'];
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(ASSETS.map(url=>new Request(url,{cache:'reload'})))).then(()=>self.skipWaiting())));
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(key=>key.startsWith('bartie-pwa-')&&key!==CACHE).map(key=>caches.delete(key)))).then(()=>self.clients.claim()).then(()=>self.clients.matchAll({type:'window',includeUncontrolled:true})).then(clients=>{for(const client of clients)client.postMessage({type:'BARTIE_VERSION',version:VERSION})})));
self.addEventListener('fetch',event=>{
 const req=event.request;
 if(req.method!=='GET'||new URL(req.url).origin!==self.location.origin)return;
 if(req.mode==='navigate'){
 event.respondWith(fetch(req,{cache:'no-store'}).then(response=>{if(response.ok){const copy=response.clone();event.waitUntil(caches.open(CACHE).then(cache=>cache.put('/index.html',copy)));}return response;}).catch(async()=>await caches.match('/index.html')||Response.error()));
 }else if(ASSETS.includes(new URL(req.url).pathname)){
 event.respondWith(caches.match(req,{ignoreSearch:true}).then(cached=>cached||fetch(req)));
 }
});
self.addEventListener('message',event=>{if(event.data?.type==='BARTIE_GET_VERSION'){event.source?.postMessage({type:'BARTIE_VERSION',version:VERSION})}else if(event.data?.type==='BARTIE_ACTIVATE'){event.waitUntil(self.skipWaiting())}});
