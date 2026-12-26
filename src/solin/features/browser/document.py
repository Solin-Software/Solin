"""Page-local browser controls and the untrusted media dialog boundary."""

import json

from . import downloads

_OFFER = "solin.media.offer"
_TITLE_LIMIT = 256


def parse_offer(message: str) -> tuple[str, str, str] | None:
    """Return dialog input only. A page message never authorizes a media action."""
    if not isinstance(message, str) or len(message) > 16384:
        return None
    try:
        payload = json.loads(message)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or payload.keys() != {"type", "url", "title", "kind"}:
        return None
    url, title, kind = payload["url"], payload["title"], payload["kind"]
    if payload["type"] != _OFFER or kind not in ("image", "video"):
        return None
    if (
        not isinstance(url, str)
        or not isinstance(title, str)
        or len(title) > _TITLE_LIMIT
        or not title.isprintable()
    ):
        return None
    # Apply the same URL and file-type policy as the native download dialog.
    offer = downloads.parse_offer(url, title, kind)
    if not offer or "<" in offer.title:
        return None
    return url, title.strip(), kind


def page_script(highlight: bool, casting: bool, labels: tuple[str, str], *, spotlight: bool = False) -> str:
    """Install once per document and update presentation state on subsequent calls."""
    options = dict(
        highlight=highlight,
        spotlight=spotlight,
        casting=casting,
        labels=labels,
        type=_OFFER,
        titleLimit=_TITLE_LIMIT,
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
        #actions {
            position: absolute; display: flex; gap: 3px; padding: 4px; pointer-events: auto;
            background: #18191bf5; border: 1px solid #ffffff52; border-radius: 9px;
            box-shadow: 0 2px 10px #0005;
        }
        button {
            font: 600 13px/20px system-ui, sans-serif; color: white; background: transparent;
            border: none; border-radius: 5px; padding: 4px 9px; cursor: pointer;
        }
        button:hover, button:focus-visible { background: #075da8 }
        [hidden] { display: none !important }
    `;
    const pointer = document.createElement("div");
    pointer.id = "pointer";
    const spot = document.createElement("div");
    spot.id = "spot";
    pointer.append(spot);
    const actions = document.createElement("div");
    actions.id = "actions";
    root.append(style, pointer, actions);
    document.documentElement.append(host);

    let state;
    let pointerX, pointerY;
    let frame = null;
    const absent = element => !element;
    let matchesImage = absent, matchesVideo = absent;
    function hideActions() {
        if (frame !== null) cancelAnimationFrame(frame);
        frame = null;
        matchesImage = matchesVideo = absent;
        if (actions.hidden) return;
        actions.hidden = true;
        actions.replaceChildren();
    }
    window[key] = next => {
        if (next.casting || next.labels.some((label, i) => label !== state?.labels[i])) hideActions();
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
            if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password)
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

    function addAction(element, kind, label) {
        const url = mediaUrl(element, kind);
        // A player can replace src before the engine updates currentSrc.
        const source = element.getAttribute("src");
        const matches = candidate => candidate === element &&
            source === element.getAttribute("src") && url === mediaUrl(element, kind);
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label + "…";
        button.onclick = event => {
            event.stopPropagation();
            if (state.casting || !element.isConnected || !actions.contains(button)) return;
            hideActions();
            if (!matches(element)) return;
            const name = element.alt || element.title || element.getAttribute("aria-label") || document.title;
            const title = name.replace(/\s+/g, " ").replace(/</g, "‹").trim()
                .slice(0, state.titleLimit).replace(/[\ud800-\udbff]$/, "");
            window.nativeWebView.postMessage({type: state.type, url, title, kind});
        };
        actions.append(button);
        return matches;
    }

    function showActions() {
        if (state.casting || !window.nativeWebView?.postMessage) return hideActions();
        // Hit-test through video posters and player controls without modifying page containers.
        const stack = document.elementsFromPoint(pointerX, pointerY);
        const image = stack.find(el => (el.tagName !== "IMG" ||
            ((el.naturalWidth || el.width) > 80 && (el.naturalHeight || el.height) > 80)) &&
            mediaUrl(el, "image"));
        const video = stack.find(el => el.tagName === "VIDEO" && mediaUrl(el, "video"));
        const anchor = video || image;
        if (!anchor) return hideActions();
        const box = anchor.getBoundingClientRect();
        if (box.width < 40 || box.height < 40) return hideActions();
        if (!matchesImage(image) || !matchesVideo(video)) {
            hideActions();
            if (image) matchesImage = addAction(image, "image", state.labels[0]);
            if (video) matchesVideo = addAction(video, "video", state.labels[1]);
            actions.hidden = false;
        }
        actions.style.left = Math.max(0, Math.min(innerWidth, box.right) - actions.offsetWidth - 8) + "px";
        actions.style.top = Math.max(0, Math.min(innerHeight - actions.offsetHeight, box.top + 8)) + "px";
    }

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
        if (event.type === "mouseover" && event.target !== host) showActions();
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
    window.addEventListener("resize", recheck, passive);
    document.documentElement.addEventListener("mouseleave", leave);
    window.addEventListener("blur", leave);
    return window[key](options);
})()
"""
