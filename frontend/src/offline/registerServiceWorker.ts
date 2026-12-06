/**
 * Registers the service worker (public/sw.js) so the app opens with no network. Production only: in development a
 * worker would keep serving old files. A failure is ignored: the app works the same, it only cannot open offline.
 */
export function registerServiceWorker(): void {
  if (!import.meta.env.PROD || !("serviceWorker" in navigator)) {
    return;
  }
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => undefined);
  });
}
