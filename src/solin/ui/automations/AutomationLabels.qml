import QtQuick

QtObject {
    required property var keys

    // Keep the full label for the closed picker, screen readers and saved bindings.
    function section(group, items, context = group) {
        return items.map(([code, shortLabel]) => ({
            code, group, shortLabel, label: qsTr("%1 · %2").arg(context).arg(shortLabel)
        }))
    }

    function actions(codes: var, scenes: var): var {
        const playback = [], timer = [], screens = [], projection = [], camera = []
        for (const code of codes) {
            switch (code) {
            case "media.toggle": playback.push([code, qsTr("Play or pause")]); break
            case "media.previous": playback.push([code, qsTr("Previous track")]); break
            case "media.next": playback.push([code, qsTr("Next track")]); break
            case "media.stop": playback.push([code, qsTr("Stop")]); break
            case "media.mute": playback.push([code, qsTr("Mute or unmute")]); break
            case "media.up": playback.push([code, qsTr("Volume up")]); break
            case "media.down": playback.push([code, qsTr("Volume down")]); break
            case "timer.start_next": timer.push([code, qsTr("Start the next part")]); break
            case "timer.stop": timer.push([code, qsTr("Stop the current part")]); break
            case "projection.screens_toggle": screens.push([code, qsTr("Show or hide screens")]); break
            case "scene.previous:projection": projection.push([code, qsTr("Previous scene")]); break
            case "scene.next:projection": projection.push([code, qsTr("Next scene")]); break
            case "scene.previous:program": camera.push([code, qsTr("Previous scene")]); break
            case "scene.next:program": camera.push([code, qsTr("Next scene")]); break
            }
        }
        for (const scene of scenes) {
            const output = scene.output === "projection" ? projection : camera
            output.push([scene.id, scene.title])
        }
        return [
            ...section(qsTr("Playback"), playback),
            ...section(qsTr("Timer"), timer),
            ...section(qsTr("Projection"), screens),
            ...section(qsTr("Scenes · Projection"), projection, qsTr("Projection")),
            ...section(qsTr("Scenes · Virtual camera"), camera, qsTr("Virtual camera"))
        ]
    }

    function events(codes: var): var {
        const media = [], video = [], zoom = []
        for (const code of codes) {
            switch (code) {
            case "media_started": media.push([code, qsTr("Projection starts")]); break
            case "media_ended": media.push([code, qsTr("Projection ends")]); break
            case "video_started": video.push([code, qsTr("Starts")]); break
            case "video_ended": video.push([code, qsTr("Ends")]); break
            case "media_paused": video.push([code, qsTr("Pauses")]); break
            case "media_resumed": video.push([code, qsTr("Resumes")]); break
            case "zoom_before_meeting": zoom.push([code, qsTr("Before the meeting")]); break
            case "zoom_meeting_started": zoom.push([code, qsTr("Meeting starts")]); break
            case "zoom_after_meeting": zoom.push([code, qsTr("After the meeting")]); break
            }
        }
        return [
            ...section(qsTr("Media"), media),
            ...section(qsTr("Video"), video),
            ...section(qsTr("Zoom"), zoom)
        ]
    }

    function chord(sequence: string): string {
        if (!sequence.startsWith("gamepad:"))
            // Key names come from Qt, so the binding follows the language explicitly.
            return Qt.uiLanguage && keys.display(sequence)
        switch (sequence.slice(8)) {
        case "left": return qsTr("Controller · Left")
        case "right": return qsTr("Controller · Right")
        case "up": return qsTr("Controller · Up")
        case "down": return qsTr("Controller · Down")
        default: return qsTr("Controller · Button %1").arg(sequence.split(":").pop())
        }
    }

    function label(row: var): string {
        if (row.kind !== "usb_relay")
            return chord(row.sequence)
        const port = row.relay_port || qsTr("Automatic")
        return row.relay_on ? qsTr("Turn relay on · %1").arg(port) : qsTr("Turn relay off · %1").arg(port)
    }

    function issue(code: string): string {
        switch (code) {
        case "": case "focused": case "background": case "controller": return ""
        case "loop": return qsTr("Use different shortcuts to send and receive.")
        case "reserved": case "invalid": return qsTr("This shortcut is reserved. Try another one.")
        case "conflict": return qsTr("Could not register the global shortcut. Another app may be using it.")
        case "unavailable": return qsTr("Scene or controller unavailable.")
        case "unsupported": return qsTr("This shortcut cannot be sent on this system.")
        case "not_found": return qsTr("No compatible relay found. Check the connection or select a port.")
        case "several_found": return qsTr("More than one relay found. Select a port.")
        case "port_missing": return qsTr("The selected port is unavailable.")
        case "discovery_failed": return qsTr("Could not list USB ports.")
        case "open_failed": return qsTr("Could not open the port. Check whether another app is using it.")
        case "write_failed": return qsTr("Could not send the relay command.")
        case "permission": return qsTr("Permission denied. Check system permissions.")
        case "duplicate": return qsTr("This shortcut or port is already assigned.")
        default: return qsTr("Could not send the command. Try again.")
        }
    }
}
