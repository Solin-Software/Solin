.pragma library

function name(platform) {
    switch (platform) {
    case "windows": return "Windows"
    case "macos": return "macOS"
    case "linux": return "Linux"
    default: return platform || ""
    }
}

function requirement(platform, version) {
    const component = platform === "linux" ? "glibc" : name(platform)
    return [component, version].filter(Boolean).join(" ")
}
