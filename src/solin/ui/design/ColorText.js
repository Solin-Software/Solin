.pragma library

function hex(color) {
    // Qt includes the alpha channel only in translucent colors: #AARRGGBB.
    return "#" + color.toString().slice(-6).toUpperCase()
}

// Read RRGGBB or its short form, with or without the number sign.
function parse(text) {
    const digits = text.trim().replace(/^#/, "")
    if (/^[0-9a-f]{6}$/i.test(digits))
        return "#" + digits
    return /^[0-9a-f]{3}$/i.test(digits) ? "#" + digits.replace(/./g, "$&$&") : ""
}
