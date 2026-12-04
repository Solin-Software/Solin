export function setupPwa({ scope, onInstallAvailable, onInstalled, onError }) {
  let installPrompt = null;

  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    installPrompt = event;
    onInstallAvailable(true);
  });

  window.addEventListener("appinstalled", () => {
    installPrompt = null;
    onInstallAvailable(false);
    onInstalled();
  });

  const install = async () => {
    if (!installPrompt) return;
    const prompt = installPrompt;
    installPrompt = null;
    onInstallAvailable(false);
    try {
      await prompt.prompt();
    } catch (error) {
      onError(error);
    }
  };

  if ("serviceWorker" in navigator && isSecureContext) {
    const replacingController = Boolean(navigator.serviceWorker.controller);
    let reloadingForUpdate = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (!replacingController || reloadingForUpdate) return;
      reloadingForUpdate = true;
      window.location.reload();
    });
    navigator.serviceWorker
      .register("./service-worker.js", {
        scope,
        updateViaCache: "none",
      })
      .then((registration) => registration.update())
      .catch(onError);
  }

  return { install };
}
