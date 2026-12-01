.pragma library

// Solin navigation artwork with optional accent fills.
const icons = {
    "meetings": {
        weight: 2,
        artwork: "<rect x=\"3\" y=\"4\" width=\"18\" height=\"18\" rx=\"2\" ry=\"2\" fill=\"accentFill\"/>"
            + "<line x1=\"16\" y1=\"2\" x2=\"16\" y2=\"6\"/>"
            + "<line x1=\"8\" y1=\"2\" x2=\"8\" y2=\"6\"/>"
            + "<line x1=\"3\" y1=\"10\" x2=\"21\" y2=\"10\"/>"
            + "<path d=\"M8 14h.01\"/>"
            + "<path d=\"M12 14h.01\"/>"
            + "<path d=\"M8 18h.01\"/>"
            + "<path d=\"M12 18h.01\"/>"
    },
    "browser": {
        weight: 2,
        artwork: "<circle cx=\"12\" cy=\"12\" r=\"10\" fill=\"accentFill\"/>"
            + "<path d=\"M4 7c4 2 12 2 16 0M4 17c4-2 12-2 16 0\"/>"
            + "<path d=\"M12 2c5 3 5 17 0 20m0-20c-5 3-5 17 0 20\"/>"
    },
    "scenes": {
        weight: 2,
        artwork: "<rect x=\"3\" y=\"10.5\" width=\"18\" height=\"10.5\" rx=\"2\" fill=\"accentFill\"/>"
            + "<line x1=\"7\" y1=\"14.5\" x2=\"12\" y2=\"14.5\"/>"
            + "<line x1=\"7\" y1=\"17.5\" x2=\"15\" y2=\"17.5\"/>"
            + "<g transform=\"rotate(-10 3 10.5)\">"
            + "<rect x=\"3\" y=\"5.5\" width=\"18\" height=\"5\" rx=\"1.5\" fill=\"accentFill\"/>"
            + "<line x1=\"8\" y1=\"5.5\" x2=\"10\" y2=\"10.5\"/>"
            + "<line x1=\"13.5\" y1=\"5.5\" x2=\"15.5\" y2=\"10.5\"/>"
            + "</g>"
    },
    "timer": {
        weight: 2,
        artwork: "<circle cx=\"12\" cy=\"13\" r=\"8\" fill=\"accentFill\"/>"
            + "<path d=\"M12 9v4l2.5 2.5\"/>"
            + "<path d=\"M9 3h6\"/>"
            + "<path d=\"M20 5.27 18.73 4\"/>"
    },
    "playlists": {
        weight: 2.4,
        artwork: "<path d=\"M2.93 4.35C2.43 4.05 1.8 4.41 1.8 5V9C1.8 9.59 2.43 9.95 2.93 9.65L6.44 7.65C6.95 7.36 6.95 6.64 6.44 6.35L2.93 4.35Z\" fill=\"currentColor\" stroke=\"none\"/>"
            + "<line x1=\"9.3\" y1=\"7\" x2=\"21\" y2=\"7\"/>"
            + "<line x1=\"3\" y1=\"13\" x2=\"21\" y2=\"13\"/>"
            + "<line x1=\"3\" y1=\"19\" x2=\"21\" y2=\"19\"/>"
    },
    "library": {
        weight: 1.8,
        artwork: "<rect x=\"2.5\" y=\"5\" width=\"5\" height=\"15\" rx=\"1\" fill=\"accentFill\"/>"
            + "<path d=\"M4.2 8h1.6M4.2 17h1.6\"/>"
            + "<rect x=\"9\" y=\"3.5\" width=\"5\" height=\"16.5\" rx=\"1\" fill=\"accentFill\"/>"
            + "<path d=\"M10.7 7h1.6M10.7 17h1.6\"/>"
            + "<g transform=\"rotate(-10 18 12)\">"
            + "<rect x=\"15.5\" y=\"3.5\" width=\"5\" height=\"16.5\" rx=\"1\" fill=\"accentFill\"/>"
            + "<path d=\"M17.2 7h1.6M17.2 17h1.6\"/>"
            + "</g>"
    },
    "talk-theme": {
        weight: 2,
        artwork: "<rect x=\"2\" y=\"3\" width=\"20\" height=\"14\" rx=\"2\" fill=\"accentFill\"/>"
            + "<path d=\"M7 8h5\"/>"
            + "<path d=\"M7 12h8\"/>"
            + "<path d=\"M7 16h3\"/>"
            + "<line x1=\"8\" y1=\"21\" x2=\"16\" y2=\"21\"/>"
            + "<line x1=\"12\" y1=\"17\" x2=\"12\" y2=\"21\"/>"
    },
    "wifi": {
        weight: 2,
        artwork: "<path d=\"M5 12.55a11 11 0 0 1 14.08 0\"/>"
            + "<path d=\"M1.42 9a16 16 0 0 1 21.16 0\"/>"
            + "<path d=\"M8.53 16.11a6 6 0 0 1 6.95 0\"/>"
            + "<line x1=\"12\" y1=\"20\" x2=\"12.01\" y2=\"20\" stroke-width=\"3\" stroke-linecap=\"round\"/>"
    },
    "settings": {
        weight: 2,
        artwork: "<path d=\"M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z\" fill=\"accentFill\"/>"
            + "<circle cx=\"12\" cy=\"12\" r=\"3\"/>"
    },
    "profile": {
        weight: 2,
        artwork: '<circle cx="12" cy="8" r="3.5"/><path d="M4 21v-2a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v2"/>'
    },
    "menu": { weight: 2, artwork: '<path d="M4 6h16M4 12h16M4 18h16"/>' },
    "back": { weight: 2, artwork: '<path d="m12 5-7 7 7 7M5 12h14"/>' }
}

function source(glyph, ink, fill) {
    const icon = icons[glyph]
    const artwork = icon.artwork.replace(/currentColor/g, ink).replace(/accentFill/g, fill)
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"'
        + ' stroke="' + ink + '" stroke-width="' + icon.weight + '"'
        + ' stroke-linecap="round" stroke-linejoin="round">' + artwork + '</svg>'
    return "data:image/svg+xml," + encodeURIComponent(svg)
}
