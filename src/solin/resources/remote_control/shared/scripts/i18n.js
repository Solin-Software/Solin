let sourceMessages = Object.freeze({});
let activeMessages = Object.freeze({});
let activeLocale = "en";

export async function initializeLocalization({ sourceCatalogUrl, loadRemote }) {
  sourceMessages = Object.freeze(await loadSourceCatalog(sourceCatalogUrl));
  const initialTitle = globalThis.document?.title;
  const initialLocale = globalThis.document?.documentElement.lang ?? "en";
  applyLocalization({
    locale: initialLocale,
    messages: initialTitle ? { "app.title": initialTitle } : {},
  });

  if (typeof loadRemote === "function") {
    try {
      const remote = await loadRemote();
      if (remote) applyLocalization(remote);
    } catch {
      // Cached English shell keeps offline views usable.
    }
  }
}

export function applyLocalization(localization) {
  const locale = normalizeLocale(localization?.locale);
  const messages = isMessageCatalog(localization?.messages)
    ? localization.messages
    : {};
  activeLocale = locale;
  activeMessages = Object.freeze({ ...sourceMessages, ...messages });
  if (typeof document !== "undefined") {
    document.documentElement.lang = activeLocale;
    localizeDocument();
  }
}

export function t(key, parameters = {}) {
  const template = activeMessages[key] ?? sourceMessages[key] ?? key;
  return String(template).replace(/\{([A-Za-z][A-Za-z0-9_]*)\}/g, (match, name) =>
    Object.hasOwn(parameters, name) ? String(parameters[name]) : match,
  );
}

export function tp(baseKey, count, parameters = {}) {
  let category = "other";
  try {
    category = new Intl.PluralRules(activeLocale).select(Number(count));
  } catch {
    category = Number(count) === 1 ? "one" : "other";
  }
  const candidate = `${baseKey}.${category}`;
  const key = Object.hasOwn(activeMessages, candidate) ? candidate : `${baseKey}.other`;
  return t(key, { ...parameters, count });
}

export function currentLocale() {
  return activeLocale;
}

function localizeDocument() {
  const appTitle = t("app.title");
  document.title = appTitle;
  const nameMetadata = document.querySelectorAll(
    'meta[name="application-name"], meta[name="apple-mobile-web-app-title"]',
  );
  for (const node of nameMetadata) {
    node.content = appTitle;
  }
  for (const node of document.querySelectorAll("[data-i18n]")) {
    node.textContent = t(node.dataset.i18n);
  }
  for (const node of document.querySelectorAll("[data-i18n-aria-label]")) {
    node.setAttribute("aria-label", t(node.dataset.i18nAriaLabel));
  }
  for (const node of document.querySelectorAll("[data-i18n-title]")) {
    node.setAttribute("title", t(node.dataset.i18nTitle));
  }
}

async function loadSourceCatalog(sourceCatalogUrl) {
  if (!sourceCatalogUrl || typeof fetch !== "function") return {};
  try {
    const response = await fetch(sourceCatalogUrl, { cache: "force-cache" });
    if (!response.ok) return {};
    const payload = await response.json();
    return isMessageCatalog(payload) ? payload : {};
  } catch {
    return {};
  }
}

function isMessageCatalog(value) {
  return Boolean(
    value &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      Object.entries(value).every(
        ([key, message]) => key.length > 0 && typeof message === "string",
      ),
  );
}

function normalizeLocale(locale) {
  const requested = String(locale || "en").replaceAll("_", "-");
  try {
    return Intl.DateTimeFormat.supportedLocalesOf([requested])[0] || "en";
  } catch {
    return "en";
  }
}
