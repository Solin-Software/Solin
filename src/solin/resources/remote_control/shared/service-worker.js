const SHELL_REVISION = "__SOLIN_REMOTE_SHELL_REVISION__";
const SCOPE_URL = new URL(self.registration.scope);
const MODULE = SCOPE_URL.pathname.split("/")[2];
const CACHE_PREFIX = `solin-remote-${MODULE}-shell-`;
const CACHE_NAME = `${CACHE_PREFIX}${SHELL_REVISION}`;
const SHELL_RESOURCES = __SOLIN_REMOTE_SHELL_RESOURCES__;
const SHELL_URLS = new Set(
  SHELL_RESOURCES.map((path) => new URL(path, SCOPE_URL).href),
);

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) =>
        cache.addAll(
          SHELL_RESOURCES.map(
            (path) =>
              new Request(new URL(path, SCOPE_URL), {
                cache: "reload",
              }),
          ),
        ),
      )
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(
          names
            .filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME)
            .map((name) => caches.delete(name)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  // Let the browser handle document navigation, including TLS errors.
  if (
    request.method !== "GET" ||
    request.mode === "navigate" ||
    !SHELL_URLS.has(request.url)
  ) {
    return;
  }
  event.respondWith(cacheFirstShellResource(request));
});

async function cacheFirstShellResource(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  if (cached) return cached;

  const response = await fetch(request, { cache: "reload" });
  if (response.ok && response.type === "basic") {
    await cache.put(request, response.clone());
  }
  return response;
}
