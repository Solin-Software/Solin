.pragma library

function mediaTime(milliseconds) {
    return milliseconds > 0 ? format(Math.max(1, Math.round(milliseconds / 1000))) : ""
}

function format(seconds) {
    const hours = Math.floor(seconds / 3600)
    const minutes = Math.floor(seconds / 60) % 60
    const prefix = hours ? hours + ":" + String(minutes).padStart(2, "0") : String(minutes)
    return prefix + ":" + String(seconds % 60).padStart(2, "0")
}
