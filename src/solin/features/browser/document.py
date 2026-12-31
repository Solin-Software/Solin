"""Page-local pointer effects and untrusted media hit tests for native controls."""

import json

from . import downloads

_TITLE_LIMIT = 256


def parse_targets(message: str) -> dict[str, object]:
    """Accept geometry and media descriptions only. The document cannot issue commands."""
    if not isinstance(message, str) or len(message) > 32768:
        return {}
    try:
        payload = json.loads(message)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(payload, dict) or payload.keys() != {"type", "items", "x", "y"}:
        return {}
    if payload["type"] not in ("solin.media.hover", "solin.media.menu"):
        return {}
    x, y = payload["x"], payload["y"]
    if not all(type(n) in (int, float) and 0 <= n <= 1 for n in (x, y)):
        return {}
    items = payload["items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 2:
        return {}
    targets: dict[str, dict[str, str]] = {}
    for item in items:
        if not isinstance(item, dict) or item.keys() != {"url", "title", "kind"}:
            return {}
        url, title, kind = item["url"], item["title"], item["kind"]
        if kind not in ("image", "video") or kind in targets:
            return {}
        if (
            not isinstance(url, str)
            or not isinstance(title, str)
            or len(title) > _TITLE_LIMIT
            or not title.isprintable()
        ):
            return {}
        if downloads.parse_offer(url, title, kind):
            targets[kind] = dict(url=url, title=title.strip(), kind=kind)
    if not targets:
        return {}
    return dict(menu=payload["type"] == "solin.media.menu", items=list(targets.values()), x=x, y=y)


def page_script(highlight: bool, casting: bool, *, spotlight: bool = False) -> str:
    """Install once per document and update presentation state on subsequent calls."""
    options = dict(
        highlight=highlight,
        spotlight=spotlight,
        casting=casting,
        titleLimit=_TITLE_LIMIT,
        urlLimit=downloads.URL_LIMIT,
        offerKinds=downloads.OFFER_KINDS,
    )
    return _SCRIPT.replace("__OPTIONS__", json.dumps(options))


_SCRIPT = r"""
(() => {
    if (!(document.documentElement instanceof HTMLElement)) return false;
    const options = __OPTIONS__;
    const key = Symbol.for("solin.document");
    if (window[key]) return window[key](options);

    const host = document.createElement("div");
    host.style.cssText = "all:initial;position:fixed;inset:0;pointer-events:none;z-index:2147483647";
    const root = host.attachShadow({mode: "open"});
    const style = document.createElement("style");
    style.textContent = `
        #pointer {
            position: absolute; width: 90px; height: 90px; translate: -50% -50%;
            visibility: hidden;
        }
        #pointer.active { visibility: visible }
        #spot { position: absolute; inset: 0 }
        #spot::before {
            content: ""; position: absolute; inset: 0; border-radius: 50%;
            border: 1px solid #fff4; box-sizing: border-box;
            background: rgba(56,189,248,.38); box-shadow: 0 0 0 2px #38bdf847, 0 0 26px #38bdf833;
        }
        #spot.link::before { scale: 1.32 }
        #spot.left::before, #spot.right::before { scale: .8; background: #388bfda6; box-shadow: 0 0 0 3px #388bfd73, 0 0 34px #388bfd60 }
        #spot.right::before { background: #a78bfa94; box-shadow: 0 0 0 3px #a78bfa73, 0 0 32px #a78bfa52 }
        #pointer::after {
            /* Feather only the light's edge. The page stays sharp underneath. */
            --dim: rgba(0,0,0,.62);
            content: ""; position: absolute; inset: calc(50% - 132px);
            opacity: 0; scale: .8;
            background: radial-gradient(circle, transparent 108px, rgba(0,0,0,.09) 114px,
                                        rgba(0,0,0,.53) 126px, var(--dim) 132px);
            box-shadow: 0 0 0 180vmax var(--dim);
        }
        #pointer.focus #spot { opacity: 0 }
        #pointer.focus::after { opacity: 1; scale: 1 }
        @keyframes breathe { from {transform: scale(.95)} to {transform: scale(1.05)} }
        @media (prefers-reduced-motion: no-preference) {
            /* Keep the pulse independent of the interactive scale transition. */
            #spot { transition: opacity .16s }
            #spot::before {
                transition: scale .18s ease-out, background .2s, box-shadow .2s;
                animation: breathe 1.2s ease-in-out infinite alternate;
            }
            #spot:is(.link,.left,.right)::before, #pointer.focus #spot::before, #pointer:not(.active) #spot::before {
                animation-play-state: paused;
            }
            #pointer::after { transition: opacity .2s ease, scale .22s ease-out }
        }
    `;
    const pointer = document.createElement("div");
    pointer.id = "pointer";
    const spot = document.createElement("div");
    spot.id = "spot";
    pointer.append(spot);
    root.append(style, pointer);
    document.documentElement.append(host);

    let state;
    let pointerX, pointerY;
    let frame = null;
    let current = [];
    let previous = "";
    function hideActions() {
        if (frame !== null) cancelAnimationFrame(frame);
        frame = null;
        if (previous) window.nativeWebView?.postMessage("solin.media.leave");
        previous = "";
    }
    window[key] = next => {
        if (next.casting) {
            hideActions();
            current = [];
        }
        state = next;
        spot.hidden = !state.highlight;
        pointer.classList.toggle("focus", state.spotlight);
        if (pointerX !== undefined && (state.spotlight || state.highlight))
            positionSpot(document.elementFromPoint(pointerX, pointerY), 0);
        return true;
    };

    function remote(value) {
        if (!value?.trim()) return "";
        try {
            const url = new URL(value, document.baseURI);
            if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password &&
                url.port !== "0" && url.href.length <= state.urlLimit && !/%(?![0-9a-f]{2})/i.test(url.href))
                return url.href;
        } catch {}
        return "";
    }

    function mediaUrl(element, kind) {
        if (kind === "video") {
            const sources = Array.from(element.querySelectorAll("source[src]"));
            return remote(element.currentSrc) || remote(element.getAttribute("src")) ||
                sources.map(source => remote(source.getAttribute("src"))).find(Boolean) ||
                remote(element.dataset.src) || remote(element.dataset.url);
        }
        if (element.tagName === "IMG") {
            const responsive = element.srcset || element.parentElement?.tagName === "PICTURE";
            return (responsive && remote(element.currentSrc)) || remote(element.getAttribute("src")) ||
                remote(element.dataset.src);
        }
        const background = element.style?.backgroundImage;
        return remote(background?.match(/^url\(["']?(.*?)["']?\)$/)?.[1]);
    }

    function eligible(element, kind) {
        const url = mediaUrl(element, kind);
        if (!url) return false;
        try {
            // Decode only the filename for classification. Preserve signed URLs verbatim.
            const path = new URL(url).pathname;
            const name = decodeURIComponent(path.slice(path.lastIndexOf("/") + 1)).split("/").pop();
            const dot = name.lastIndexOf(".");
            const suffix = dot > 0 ? name.slice(dot).toLowerCase() : "";
            return (state.offerKinds[suffix] ?? kind) === kind;
        } catch {
            return false;
        }
    }

    function target(element, kind) {
        const url = mediaUrl(element, kind);
        const source = element.getAttribute("src");
        const name = element.alt || element.title || element.getAttribute("aria-label") || document.title;
        const title = name.replace(/\s+/g, " ").replace(/\p{C}/gu, "").replace(/</g, "‹").trim()
            .slice(0, state.titleLimit).replace(/[\ud800-\udbff]$/, "");
        return {
            item: {url, title, kind},
            matches: () => element.isConnected && source === element.getAttribute("src") &&
                url === mediaUrl(element, kind)
        };
    }

    // A native click can only use the URL already shown, never a replacement from the page.
    window[key].check = kind => {
        const entry = current.find(t => t.item.kind === kind);
        return entry?.matches() ? entry.item.url : "";
    };

    function showActions(x = pointerX, y = pointerY, menu = false) {
        if (state.casting || !window.nativeWebView?.postMessage) return false;
        const stack = document.elementsFromPoint(x, y);
        const image = stack.find(el => (el.tagName !== "IMG" ||
            ((el.naturalWidth || el.width) > 80 && (el.naturalHeight || el.height) > 80)) &&
            eligible(el, "image"));
        const video = stack.find(el => el.tagName === "VIDEO" && eligible(el, "video"));
        const box = (video || image)?.getBoundingClientRect();
        if (!box || box.width < 40 || box.height < 40) {
            current = [];
            hideActions();
            return false;
        }
        current = [];
        if (image) current.push(target(image, "image"));
        if (video) current.push(target(video, "video"));
        const clamp = n => Math.max(0, Math.min(1, n));
        const hit = {
            type: menu ? "solin.media.menu" : "solin.media.hover",
            items: current.map(t => t.item),
            x: clamp((menu ? x : box.right) / innerWidth),
            y: clamp((menu ? y : box.top) / innerHeight)
        };
        const signature = JSON.stringify(hit);
        if (menu || signature !== previous) window.nativeWebView.postMessage(hit);
        previous = menu ? "" : signature;
        return true;
    }

    window.addEventListener("contextmenu", event => {
        const rect = event.target instanceof Element && event.target.getBoundingClientRect();
        const keyboard = !event.clientX && !event.clientY && rect;
        const x = keyboard ? rect.left + rect.width / 2 : event.clientX;
        const y = keyboard ? rect.top + rect.height / 2 : event.clientY;
        if (!showActions(x, y, true)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
    }, true);

    // Scrolling can change the hit target without delivering a new mouseover.
    function recheck() {
        if (frame !== null || pointerX === undefined || (state.casting && !showHighlight())) return;
        frame = requestAnimationFrame(() => {
            frame = null;
            showActions();
            if (showHighlight()) positionSpot(document.elementFromPoint(pointerX, pointerY), 0);
        });
    }

    function showHighlight() {
        return state.highlight && !state.spotlight;
    }
    function positionSpot(target, buttons) {
        if (showHighlight()) {
            const link = target === host || (target instanceof Element &&
                (target.closest("a[href],button,[role=button]") || getComputedStyle(target).cursor === "pointer"));
            const mode = buttons & 1 ? "left" : buttons & 2 ? "right" : link ? "link" : "";
            if (spot.className !== mode) spot.className = mode;
        }
        pointer.style.transform = `translate(${pointerX}px, ${pointerY}px)`;
        pointer.classList.add("active");
    }
    function track(event) {
        pointerX = event.clientX;
        pointerY = event.clientY;
        if (event.type === "mouseover" && !state.casting) showActions();
        if (state.highlight || state.spotlight) positionSpot(event.target, event.buttons);
    }

    function leave() {
        pointerX = pointerY = undefined;
        pointer.classList.remove("active");
        hideActions();
    }
    const passive = {capture: true, passive: true};
    // The native browser owns keyboard focus inside the document. Report
    // only isolated Control taps, never the contents of a key combination.
    let controlDown = false, previousTap = false;
    function cancelControl() {
        controlDown = false;
        if (previousTap) window.nativeWebView?.postMessage("solin.pointer.cancel");
        previousTap = false;
    }
    window.addEventListener("keydown", event => {
        if (!event.isTrusted || event.repeat) return;
        if (event.key === "Control" && !event.altKey && !event.metaKey && !event.shiftKey)
            controlDown = true;
        else
            cancelControl();
    }, passive);
    window.addEventListener("keyup", event => {
        if (!event.isTrusted) return;
        if (controlDown && event.key === "Control") {
            previousTap = true;
            window.nativeWebView?.postMessage("solin.pointer.control");
        }
        controlDown = false;
    }, passive);
    for (const name of ["mousedown", "wheel", "blur"])
        window.addEventListener(name, cancelControl, passive);
    for (const name of ["mouseover", "mousemove", "mousedown", "mouseup"])
        window.addEventListener(name, track, passive);
    window.addEventListener("scroll", recheck, passive);
    window.addEventListener("resize", () => {
        // A resized element can keep the same relative position in a new viewport.
        previous = "";
        recheck();
    }, passive);
    document.documentElement.addEventListener("mouseleave", leave);
    window.addEventListener("blur", leave);
    return window[key](options);
})()
"""
