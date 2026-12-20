// MeetingConsoleView.qml — the Live meeting console for meetings Solin hosts itself.
// Bound to the `meeting` context property (MeetingConsoleBridge).
import QtQuick 2.15
import QtQuick.Layouts 1.15
import QtQuick.Controls 2.15

Rectangle {
    id: root
    // Docked it is window chrome, so it matches the bottom bar (#StatusBar).
    color: docked ? appTheme.surfaceChrome : appTheme.bg

    readonly property bool docked: meeting ? meeting.docked : false

    readonly property var info: meeting ? meeting.info : ({})
    readonly property var snap: meeting ? meeting.snapshot : ({})
    readonly property bool componentsAvailable: meeting ? meeting.available : false
    readonly property string state_: info.state || "idle"
    readonly property bool live: state_ === "live"
    readonly property bool busy: state_ === "starting" || state_ === "ending"
    property string renameDevice: ""
    // Thin (docked as the main window's right panel, or a narrowed window): everything stacks.
    readonly property bool compact: width < 560

    // Stacked, the lobby and hands fit their rows (up to three, then they scroll), so
    // the attendee list keeps the remaining height.
    function statusText(key, value) {
        const labels = {
            idle: qsTr("Off"), starting: qsTr("Starting"), live: qsTr("Live"), reconnecting: qsTr("Reconnecting"),
            failed: qsTr("Failed"), off: qsTr("Off"), connecting: qsTr("Connecting"), online: qsTr("Online"),
            stopped: qsTr("Stopped"), running: qsTr("Running"), restarting: qsTr("Restarting"),
            refused: qsTr("Refused")
        }
        return labels[value] || value || "—"
    }
    // One colour for the meeting's parts together: red if one failed, amber while one is
    // starting or there is a warning, green when all run.
    function overallStatus() {
        const values = [info.output || "idle", info.tunnel || "off", info.galene || "stopped", info.commenterAudio || "stopped"]
        if (values.indexOf("failed") >= 0 || values.indexOf("refused") >= 0 || root.state_ === "failed") return appTheme.danger
        const amber = ["starting", "connecting", "reconnecting", "restarting"]
        if (values.some(function(v) { return amber.indexOf(v) >= 0 }) || (info.warnings || []).length > 0) return "#c9a227"
        return root.live ? "#2e9e5b" : appTheme.textMuted
    }
    function statusColor(value) {
        if (value === "live" || value === "online" || value === "running") return "#2e9e5b"
        if (value === "failed" || value === "refused") return appTheme.danger
        if (value === "starting" || value === "connecting" || value === "reconnecting" || value === "restarting") return "#c9a227"
        return appTheme.textMuted
    }

    // The meeting information card (links, password, meetings ahead, approved devices) folds
    // away: open between meetings, closed during one so the people lists keep the room.
    property bool infoExpanded: true
    onLiveChanged: infoExpanded = !live
    readonly property bool perMeeting: info.linkMode === "per_meeting"
    readonly property var upcoming: info.upcoming || []
    readonly property var devicesList: (live && snap.approvedDevices) ? snap.approvedDevices : (info.devices || [])

    function meetingDate(iso) {
        return iso ? Qt.locale().toString(new Date(iso), "ddd dd/MM HH:mm") : ""
    }
    function kindText(kind) {
        return kind === "midweek" ? qsTr("Midweek meeting") : kind === "weekend" ? qsTr("Weekend meeting")
             : kind === "unscheduled" ? qsTr("Unscheduled meeting") : qsTr("Special meeting")
    }
    function roleText(role) {
        return role === "moderator" ? qsTr("Moderator") : role === "remote" ? qsTr("Remote control") : qsTr("Stage")
    }
    function countText(count) { return count === 0 ? qsTr("already counted") : String(count) }
    // The text to paste in the congregation's group: one line per meeting.
    function shareLine(m) {
        return qsTr("%1 · %2 · Password: %3").arg(meetingDate(m.startsAt)).arg(m.url).arg(m.password)
    }
    function shareMonth() {
        const lines = []
        for (let i = 0; i < upcoming.length; i++)
            if (!upcoming[i].cancelled && upcoming[i].url) lines.push(shareLine(upcoming[i]))
        return lines.join("\n")
    }
    // The password after '#' fills in the join page; browsers never send it to a server.
    function linkWithPassword(url, password) {
        return url && password ? url + "#" + encodeURIComponent(password) : (url || "")
    }
    function iconSource(name, color) {
        const shapes = {
            mic: '<path fill="none" stroke="%C%" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3"/>',
            hand: '<path fill="none" stroke="%C%" stroke-width="1.4" stroke-linejoin="round" d="M23 5.5V20c0 2.2-1.8 4-4 4h-7.3c-1.08 0-2.1-.43-2.85-1.19L1 14.83s1.26-1.23 1.3-1.25c.22-.19.49-.29.79-.29.22 0 .42.06.6.16.04.01 4.31 2.46 4.31 2.46V4c0-.83.67-1.5 1.5-1.5S11 3.17 11 4v7h1V1.5c0-.83.67-1.5 1.5-1.5S15 .67 15 1.5V11h1V2.5c0-.83.67-1.5 1.5-1.5s1.5.67 1.5 1.5V11h1V5.5c0-.83.67-1.5 1.5-1.5s1.5.67 1.5 1.5z"/>',
            info: '<g fill="none" stroke="%C%" stroke-width="1.7" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v6"/></g><circle cx="12" cy="7.6" r="1.2" fill="%C%"/>',
            copy: '<g fill="none" stroke="%C%" stroke-width="1.7" stroke-linejoin="round"><rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6.5a2 2 0 0 0-2-2h-7a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h2"/></g>',
            qr: '<g fill="none" stroke="%C%" stroke-width="1.6" stroke-linejoin="round"><rect x="3.5" y="3.5" width="6.5" height="6.5" rx="1"/><rect x="14" y="3.5" width="6.5" height="6.5" rx="1"/><rect x="3.5" y="14" width="6.5" height="6.5" rx="1"/></g><g fill="%C%"><rect x="6" y="6" width="1.6" height="1.6"/><rect x="16.5" y="6" width="1.6" height="1.6"/><rect x="6" y="16.5" width="1.6" height="1.6"/><rect x="14" y="14" width="2.6" height="2.6"/><rect x="17.9" y="17.9" width="2.6" height="2.6"/><rect x="14" y="17.9" width="2.6" height="2.6"/><rect x="17.9" y="14" width="2.6" height="2.6"/></g>',
            dots: '<g fill="%C%"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></g>'
        }
        const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-1 -1 26 26">' + (shapes[name] || "").split("%C%").join(color) + '</svg>'
        return "data:image/svg+xml;utf8," + encodeURIComponent(svg)
    }
    component Badge: Rectangle {
        property string role
        implicitWidth: badgeText.implicitWidth + 12; implicitHeight: 18; radius: 9
        color: role === "moderator" ? appTheme.accent : role === "remote" ? "#a855f7" : "#2e9e5b"
        Text { id: badgeText; anchors.centerIn: parent; text: root.roleText(parent.role); color: "white"; font.pixelSize: 11; font.bold: true }
    }

    component ActionButton: Button {
        id: control
        property bool primary: false
        property bool danger: false
        implicitHeight: 32
        padding: 10
        font.pixelSize: 13
        contentItem: Text {
            text: control.text
            font: control.font
            color: control.primary || control.danger ? "white" : appTheme.textPrimary
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        background: Rectangle {
            radius: 7
            opacity: control.enabled ? 1 : 0.45
            color: control.danger ? appTheme.danger : control.primary ? appTheme.accent
                 : control.hovered ? appTheme.hover : appTheme.surfaceAlt
            border.color: control.primary || control.danger ? "transparent" : appTheme.border_
        }
    }

    // The console's dialogs: themed, and as wide as the panel allows (it may be docked narrow).
    component ConsoleDialog: Dialog {
        id: dialogControl
        property string okText: qsTr("OK")
        property bool okEnabled: true
        property bool okDanger: false
        property bool cancelVisible: true
        default property alias body: dialogBody.data
        modal: true
        anchors.centerIn: parent
        width: Math.min(400, root.width - 24)
        padding: 16; topPadding: 0
        standardButtons: Dialog.NoButton
        Overlay.modal: Rectangle { color: "#80000000" }
        background: Rectangle { color: appTheme.surface; radius: 12; border.color: appTheme.border_ }
        header: Text {
            text: dialogControl.title; padding: 16; bottomPadding: 10
            color: appTheme.textPrimary; font.pixelSize: 15; font.bold: true; elide: Text.ElideRight
        }
        contentItem: ColumnLayout { id: dialogBody; spacing: 8 }
        footer: RowLayout {
            spacing: 8
            Item { Layout.fillWidth: true }
            ActionButton { text: qsTr("Cancel"); visible: dialogControl.cancelVisible; onClicked: dialogControl.reject() }
            ActionButton {
                text: dialogControl.okText; primary: !dialogControl.okDanger; danger: dialogControl.okDanger
                enabled: dialogControl.okEnabled; onClicked: dialogControl.accept()
                Layout.rightMargin: 16; Layout.bottomMargin: 16
            }
        }
    }

    component ConsoleField: TextField {
        Layout.fillWidth: true
        Layout.preferredWidth: 10       // fill the dialog, never push it wider
        selectByMouse: true
        font.pixelSize: 13; color: appTheme.textPrimary
        placeholderTextColor: appTheme.textMuted
        background: Rectangle { color: appTheme.surfaceAlt; radius: 6; border.color: parent.activeFocus ? appTheme.accent : appTheme.border_ }
    }

    // Toggles between a floating window and the main window's right panel.
    component DockButton: Button {
        id: dockControl
        implicitWidth: 32; implicitHeight: 32
        padding: 0
        hoverEnabled: true
        readonly property string description: meeting && meeting.docked
            ? qsTr("Attached to the right of the window. Click to detach.")
            : qsTr("Attach this panel to the right of the window.")
        Accessible.name: description
        ToolTip.visible: hovered
        ToolTip.text: description
        ToolTip.delay: 500
        contentItem: Item {
            Rectangle {
                anchors.centerIn: parent
                width: 16; height: 14; radius: 2; color: "transparent"; border.width: 1.5
                border.color: meeting && meeting.docked ? appTheme.accent : appTheme.textMuted
                Rectangle {
                    anchors { top: parent.top; bottom: parent.bottom; right: parent.right }
                    width: 6; radius: 2; color: parent.border.color
                }
            }
        }
        background: Rectangle { radius: 7; color: dockControl.hovered ? appTheme.hover : "transparent" }
    }

    // Opens (down) or folds (up) the meeting information.
    component FoldButton: Button {
        id: foldControl
        property bool up: false
        implicitWidth: up ? 48 : 30; implicitHeight: up ? 22 : 30  // ▴ a pill, (i) a circle
        padding: 0
        hoverEnabled: true
        Accessible.name: up ? qsTr("Hide meeting information") : qsTr("Show meeting information")
        ToolTip.visible: hovered
        ToolTip.text: Accessible.name
        ToolTip.delay: 500
        // Folded, an (i): the meeting information is behind it.
        contentItem: Item {
            Text {
                anchors.centerIn: parent
                visible: foldControl.up
                text: "\u25B4"; color: appTheme.textMuted; font.pixelSize: 14
            }
            Image {
                anchors.centerIn: parent
                visible: !foldControl.up
                width: 20; height: 20; sourceSize: Qt.size(40, 40)
                source: root.iconSource("info", String(appTheme.textMuted))
            }
        }
        background: Rectangle {
            radius: height / 2; border.color: appTheme.border_
            color: foldControl.hovered ? appTheme.hover : appTheme.surface
        }
    }

    // Section labels in the app's own style (as the meeting pill of the meeting view).
    component Eyebrow: Text {
        color: appTheme.accent; font.pixelSize: 9; font.weight: Font.ExtraBold
        font.letterSpacing: 1.0; font.capitalization: Font.AllUppercase
    }

    // A line of the lists: name (and a part-holder tag), its buttons, how many watch there.
    component PersonRow: Item {
        id: personRow
        property string name
        property color nameColor: appTheme.textPrimary
        property bool bold: false
        property bool partHolder: false
        property string tag: partHolder ? qsTr("Part") : ""   // the badge after the name
        property color tagColor: appTheme.textMuted
        property int count: -1          // -1: no count column; 0: "already counted", left blank
        property bool last: false
        default property alias actions: personActions.data
        implicitWidth: personLine.implicitWidth
        implicitHeight: 48
        Layout.fillWidth: true
        RowLayout {
            id: personLine
            anchors { fill: parent; leftMargin: 4; rightMargin: 4 }
            spacing: 6
            Text {
                Layout.fillWidth: true; elide: Text.ElideRight
                text: personRow.name; color: personRow.nameColor; font.pixelSize: 14; font.bold: personRow.bold
            }
            Rectangle {
                visible: personRow.tag !== ""
                implicitWidth: partText.implicitWidth + 12; implicitHeight: 18; radius: 9
                color: Qt.rgba(1, 1, 1, 0.1)
                Text { id: partText; anchors.centerIn: parent; text: personRow.tag; color: personRow.tagColor; font.pixelSize: 11; font.bold: true }
            }
            RowLayout { id: personActions; spacing: 6 }
            Text {
                visible: personRow.count >= 0
                Layout.preferredWidth: 22
                horizontalAlignment: Text.AlignRight
                text: personRow.count > 0 ? String(personRow.count) : ""
                color: appTheme.textMuted; font.pixelSize: 12
            }
        }
        Rectangle {
            visible: !personRow.last
            anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
            height: 1; color: appTheme.border_
        }
    }

    // An icon-only round button: mic, hand (lower) or dots (more).
    component IconButton: Button {
        id: iconControl
        property string glyph
        property bool filled: false
        property bool outlined: false
        property bool faded: false
        property bool round: true
        property string tip
        implicitWidth: 34; implicitHeight: 34
        padding: 0
        hoverEnabled: true
        Accessible.name: tip
        ToolTip.visible: hovered && tip.length > 0
        ToolTip.text: tip
        ToolTip.delay: 500
        opacity: !enabled ? 0.35 : faded && !hovered ? 0.55 : 1
        contentItem: Item {
            Image {
                anchors.centerIn: parent
                width: 18; height: 18
                sourceSize: Qt.size(36, 36)
                source: root.iconSource(iconControl.glyph, iconControl.filled ? "#0b1220" : String(appTheme.textPrimary))
            }
        }
        background: Rectangle {
            radius: iconControl.round ? 17 : 5
            color: iconControl.filled ? (iconControl.hovered ? "#ffffff" : "#f3f6fa")
                 : iconControl.hovered ? appTheme.hover : "transparent"
            border.width: iconControl.outlined ? 1 : 0
            border.color: appTheme.border_
        }
    }

    // A thin level meter (dBFS, -60..0): green, amber near the top, red at the top.
    component LevelMeter: RowLayout {
        property string label
        property real db: -120
        property string extra
        spacing: 6
        Text { text: parent.label; color: appTheme.textMuted; font.pixelSize: 11; Layout.preferredWidth: 52; elide: Text.ElideRight }
        Rectangle {
            id: meterTrack
            implicitWidth: 72; implicitHeight: 6; radius: 3
            color: appTheme.border_
            Rectangle {
                readonly property real db: parent.parent.db
                height: parent.height; radius: 3
                width: parent.width * Math.max(0, Math.min(1, (db + 60) / 60))
                color: db > -3 ? appTheme.danger : db > -9 ? "#c9a227" : "#2e9e5b"
                Behavior on width { NumberAnimation { duration: 120 } }
            }
        }
        Text { visible: parent.extra.length > 0; text: parent.extra; color: appTheme.textMuted; font.pixelSize: 10 }
    }

    component Chip: RowLayout {
        property string label
        property string value
        spacing: 6
        Rectangle { width: 8; height: 8; radius: 4; color: root.statusColor(parent.value) }
        Text { text: parent.label + ": " + root.statusText("", parent.value); color: appTheme.textSecondary; font.pixelSize: 12 }
    }

    ColumnLayout {
        // Above the lobby, which takes the bottom of the panel while someone waits.
        anchors { left: parent.left; right: parent.right; top: parent.top; bottom: lobbySheet.top }
        anchors.margins: root.compact ? 10 : 16
        spacing: root.compact ? 8 : 12

        // ── Header ────────────────────────────────────────────────────────
        Item {
        Layout.fillWidth: true
        implicitHeight: headerGrid.implicitHeight + (root.compact && openInfo.visible ? openInfo.height + 6 : 0)
        // Folded, the meeting information is just this button in the middle of the top bar
        // (under it in a narrow docked panel, where the middle is taken).
        // Under the header, the ▾ sits on a line across the panel (as ▴ does when open).
        Rectangle {
            visible: root.compact && openInfo.visible
            x: -(root.compact ? 10 : 16); width: parent.width + 2 * (root.compact ? 10 : 16)
            y: openInfo.y + openInfo.height / 2
            height: 1; color: appTheme.border_
        }
        FoldButton {
            id: openInfo
            objectName: "openInfo"
            anchors.horizontalCenter: parent.horizontalCenter
            y: root.compact ? headerGrid.height + 6 : 6
            visible: infoSection.available && !root.infoExpanded
            onClicked: root.infoExpanded = true
        }
        GridLayout {
            id: headerGrid
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            columns: 3  // the meeting button stays beside the dock button, even docked
            columnSpacing: 12; rowSpacing: 10
            ColumnLayout {
                Layout.row: 0; Layout.column: 0
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignVCenter
                spacing: 2
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    Text { text: qsTr("Live meeting"); color: appTheme.textPrimary; font.pixelSize: root.compact ? 16 : 20; font.bold: true; elide: Text.ElideRight; Layout.maximumWidth: implicitWidth }
                    // The meeting's parts at a glance; hover for the details.
                    Rectangle {
                        objectName: "statusDot"
                        visible: root.live || root.busy || (info.warnings || []).length > 0
                        implicitWidth: 10; implicitHeight: 10; radius: 5
                        color: root.overallStatus()
                        MouseArea {
                            anchors.fill: parent; anchors.margins: -8
                            hoverEnabled: true
                            onEntered: statusCard.open()
                            onExited: statusCard.close()
                        }
                        Popup {
                            id: statusCard
                            objectName: "statusCard"
                            y: parent.height + 10; x: -12
                            width: Math.min(420, root.width - 24)
                            padding: 12
                            closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
                            background: Rectangle { color: appTheme.surface; radius: 10; border.color: appTheme.border_ }
                            contentItem: ColumnLayout {
                                spacing: 8
                                Flow {
                                    Layout.fillWidth: true; spacing: 14
                                    Chip { label: qsTr("Program"); value: info.output || "idle" }
                                    Chip { label: qsTr("Hub"); value: info.tunnel || "off" }
                                    Chip { label: qsTr("Media server"); value: info.galene || "stopped" }
                                    Chip { label: qsTr("Commenters' audio"); value: info.commenterAudio || "stopped" }
                                }
                                Text {
                                    // Which remote part-holder is in each scene video slot ("Remote participant N").
                                    readonly property var slots: info.participantVideo || ({})
                                    Layout.fillWidth: true
                                    visible: Object.keys(slots).length > 0
                                    text: Object.keys(slots).sort().map(function(slot) {
                                        return qsTr("Remote participant %1: %2").arg(slot).arg(slots[slot] || qsTr("unnamed"))
                                    }).join("   ·   ")
                                    color: appTheme.textSecondary; font.pixelSize: 12; wrapMode: Text.Wrap
                                }
                                Repeater {
                                    model: info.warnings || []
                                    Text { Layout.fillWidth: true; text: "⚠ " + modelData; color: "#c9a227"; font.pixelSize: 12; wrapMode: Text.Wrap }
                                }
                            }
                        }
                    }
                    Item { Layout.fillWidth: true }
                }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    text: !root.componentsAvailable ? qsTr("Meeting components are not installed.")
                        : root.live ? qsTr("Meeting in progress")
                        : root.busy ? qsTr("Please wait…") : qsTr("Not started")
                    color: appTheme.textMuted; font.pixelSize: 13
                }
            }
            GridLayout {
                Layout.row: 0; Layout.column: 1
                Layout.alignment: Qt.AlignVCenter
                columns: 1
                columnSpacing: 12; rowSpacing: 6
                ActionButton {
                    text: root.live || root.busy ? qsTr("End meeting") : qsTr("Open meeting now")
                    primary: !root.live && !root.busy
                    danger: root.live
                    enabled: root.componentsAvailable && !root.busy
                    onClicked: root.live ? meeting.end() : meeting.start()
                }
            }
            DockButton {
                Layout.row: 0; Layout.column: 2
                Layout.alignment: Qt.AlignVCenter
                visible: meeting && meeting.dockable
                onClicked: meeting.requestDock(!meeting.docked)
            }
        }
        }

        // ── Official count (scheduled meetings, at 0.75 of the meeting) ──
        Rectangle {
            Layout.fillWidth: true
            visible: root.live && !!snap.officialCount
            color: appTheme.accent; radius: 10
            implicitHeight: countRow.implicitHeight + 20
            RowLayout {
                id: countRow
                anchors.fill: parent; anchors.margins: 10; spacing: 10
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; color: "white"; font.pixelSize: 14; font.bold: true
                    text: snap.officialCount ? qsTr("Attendance: %1 people on %2 devices")
                        .arg(snap.officialCount.people).arg(snap.officialCount.devices) : ""
                }
                ActionButton { text: qsTr("Copy"); onClicked: meeting.copy(String(snap.officialCount.people)) }
            }
        }

        // ── Stage, moderator and remote-control devices asking to join (operator approval) ──
        Rectangle {
            Layout.fillWidth: true
            readonly property var requests: snap.staffRequests || []
            visible: root.live && requests.length > 0
            color: appTheme.surface; radius: 10; border.color: "#c9a227"; border.width: 2
            implicitHeight: requestColumn.implicitHeight + 20
            ColumnLayout {
                id: requestColumn
                anchors.fill: parent; anchors.margins: 10; spacing: 6
                Repeater {
                    model: parent.parent.requests
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        Text {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; color: appTheme.textPrimary; font.pixelSize: 14
                            textFormat: Text.StyledText
                            text: (modelData.role === "moderator" ? qsTr("<b>Wants to be moderator</b>: %1")
                                   : modelData.role === "remote" ? qsTr("<b>Wants remote control</b>: %1")
                                   : qsTr("<b>Stage device waiting</b>: %1"))
                                  .arg(modelData.name.replace(/&/g, "&amp;").replace(/</g, "&lt;"))
                        }
                        ActionButton { text: qsTr("Allow"); primary: true; onClicked: meeting.approveStaff(modelData.device) }
                        ActionButton { text: qsTr("Refuse"); onClicked: meeting.refuseStaff(modelData.device) }
                    }
                }
            }
        }

        // ── Meeting information: links, password, meetings ahead, devices ──
        // Open, it sits in the panel itself between two lines; folded, only the button
        // in the top bar is left.
        Rectangle {
            id: infoSection
            readonly property bool available: !!info.invitationUrl || root.perMeeting
            // Edge to edge across the panel, on a slightly different background.
            readonly property real bleed: root.compact ? 10 : 16
            Layout.fillWidth: true
            Layout.leftMargin: -bleed; Layout.rightMargin: -bleed
            // As tall as its content when there is room; otherwise it scrolls between the lines.
            Layout.fillHeight: true
            Layout.maximumHeight: implicitHeight
            implicitHeight: infoLayout.implicitHeight
            visible: available && root.infoExpanded
            color: "transparent"
            // The different background ends at the bottom line (where ▴ sits), not below it.
            Rectangle {
                anchors { left: parent.left; right: parent.right; top: parent.top }
                height: infoBottom.y + infoBottom.height / 2
                color: appTheme.surface
            }
            ColumnLayout {
            id: infoLayout
            anchors.fill: parent
            spacing: 8
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: appTheme.border_ }
            Flickable {
                id: infoFlick
                objectName: "infoFlick"
                Layout.fillWidth: true
                Layout.leftMargin: infoSection.bleed; Layout.rightMargin: infoSection.bleed
                Layout.fillHeight: true
                Layout.preferredHeight: infoContent.implicitHeight + 4
                Layout.maximumHeight: infoContent.implicitHeight + 4
                Layout.minimumHeight: Math.min(infoContent.implicitHeight + 4, 120)
                clip: true
                contentWidth: width
                contentHeight: infoContent.implicitHeight + 4
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar { policy: infoFlick.contentHeight > infoFlick.height ? ScrollBar.AlwaysOn : ScrollBar.AsNeeded }
                ColumnLayout {
                    id: infoContent
                    objectName: "infoContent"
                    x: 4; y: 4
                    // The scrollbar's room is always kept. Keeping it only while the content overflows
                    // made the width depend on the height it produces: at some widths each answer
                    // flipped the other and the layout never settled, freezing the console.
                    width: infoFlick.width - 18
                    spacing: 8

                    Text {
                        Layout.fillWidth: true
                        visible: root.perMeeting && !root.live && !root.busy
                        text: qsTr("Each meeting has its own link and password.")
                        color: appTheme.textSecondary; font.pixelSize: 13; wrapMode: Text.Wrap
                    }
                    Repeater {
                        // The link in use (live) or the permanent one; per-meeting mode lists them below.
                        model: (!root.perMeeting || root.live || root.busy) && info.invitationUrl ? [
                            // The invitation carries the password (after '#'): it fills in the join page.
                            { label: qsTr("Invitation"), value: root.linkWithPassword(info.invitationUrl, info.password) },
                            { label: qsTr("Password"), value: info.password || "" },
                            { label: qsTr("Stage"), value: info.stageUrl || "" },
                            { label: qsTr("Moderator"), value: info.moderatorUrl || "" },
                            { label: qsTr("Remote control"), value: info.remoteUrl || "" }
                        ] : []
                        RowLayout {
                            Layout.fillWidth: true; spacing: 8
                            Text { text: modelData.label; color: appTheme.textMuted; font.pixelSize: 12; Layout.preferredWidth: root.compact ? 62 : 90; elide: Text.ElideRight }
                            // The value and its copy button as one field.
                            Rectangle {
                                Layout.fillWidth: true
                                implicitHeight: 34
                                color: appTheme.surfaceAlt; radius: 6; border.color: appTheme.border_
                                RowLayout {
                                    anchors.fill: parent; anchors.leftMargin: 2; anchors.rightMargin: 2
                                    spacing: 0
                                    TextField {
                                        Layout.fillWidth: true; readOnly: true; selectByMouse: true
                                        text: modelData.value; font.pixelSize: 13; color: appTheme.textPrimary
                                        background: null
                                    }
                                    IconButton {
                                        implicitWidth: 30; implicitHeight: 30
                                        glyph: "copy"; tip: qsTr("Copy"); faded: true; round: false
                                        enabled: !!modelData.value
                                        onClicked: meeting.copy(modelData.value)
                                    }
                                    // Links only: a phone scans it instead of typing the address.
                                    IconButton {
                                        implicitWidth: 30; implicitHeight: 30
                                        visible: /^https?:\/\//.test(modelData.value)
                                        objectName: "qrButton"
                                        glyph: "qr"; tip: qsTr("Show QR code"); faded: true; round: false
                                        onClicked: root.showQr(modelData.label, modelData.value)
                                    }
                                }
                            }
                        }
                    }
                    Flow {
                        Layout.fillWidth: true; spacing: 8
                        visible: !root.perMeeting && !!info.invitationUrl
                        ActionButton { text: qsTr("Change password…"); visible: !root.perMeeting; onClicked: { passwordDialog.meetingId = ""; passwordField.text = info.password || ""; passwordDialog.open() } }
                        ActionButton { text: qsTr("New link"); visible: !root.perMeeting && !root.live && !root.busy; onClicked: { newLinkDialog.meetingId = ""; newLinkDialog.open() } }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: !root.live && !root.busy && !root.perMeeting
                        text: info.linkScope === "hub"
                            ? qsTr("This link and password stay the same for every meeting, so you can share them in advance.")
                            : info.linkScope === "pending"
                            ? qsTr("Getting the public link from %1… Until then this link only works on this network.").arg(info.server || "")
                            : qsTr("Without a meeting server this link only works on this network, while a meeting is open, and it changes if this computer's network address changes.")
                        color: appTheme.textMuted; font.pixelSize: 12; wrapMode: Text.Wrap
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: !!info.lowOnCodes
                        text: "⚠ " + qsTr("Fewer than two weeks of meeting links are prepared. Open Solin while it is online to prepare more.")
                        color: "#c9a227"; font.pixelSize: 12; wrapMode: Text.Wrap
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: !!info.hubError
                        text: "⚠ " + qsTr("No public links for now: %1. Solin keeps trying; meanwhile links work on this network only.").arg(info.hubError || "")
                        color: "#c9a227"; font.pixelSize: 12; wrapMode: Text.Wrap
                    }

                    // Upcoming meetings: the schedule (both modes), with links in per-meeting mode.
                    Text {
                        visible: root.upcoming.length > 0
                        text: qsTr("Upcoming meetings")
                        color: appTheme.textPrimary; font.pixelSize: 13; font.bold: true
                    }
                    Repeater {
                        model: root.upcoming
                        // One card per meeting.
                        Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: upcomingRow.implicitHeight + 16
                        radius: 8; color: appTheme.surfaceAlt; border.color: appTheme.border_
                        opacity: modelData.cancelled ? 0.5 : 1
                        RowLayout {
                            id: upcomingRow
                            anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 8
                            anchors.topMargin: 8; anchors.bottomMargin: 8
                            spacing: 8
                            Text {
                                Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 13
                                font.strikeout: modelData.cancelled
                                color: modelData.running ? "#2e9e5b" : appTheme.textPrimary
                                text: root.meetingDate(modelData.startsAt) + "  ·  " + root.kindText(modelData.kind)
                                      + (root.perMeeting && modelData.code ? "  ·  " + modelData.code + "  ·  " + qsTr("password %1").arg(modelData.password) : "")
                            }
                            ActionButton {
                                visible: root.perMeeting && !modelData.cancelled && !!modelData.url
                                text: qsTr("Copy"); onClicked: meeting.copy(root.shareLine(modelData))
                            }
                            ActionButton { text: "⋯"; onClicked: rowMenu.popup() }
                            Menu {
                                id: rowMenu
                                MenuItem {
                                    // Ahead of its time, with this meeting's own link and password.
                                    text: qsTr("Open this meeting now")
                                    visible: !root.live && !root.busy && !modelData.cancelled && !modelData.running
                                    height: visible ? implicitHeight : 0
                                    onTriggered: meeting.startUpcoming(modelData.id)
                                }
                                MenuItem {
                                    text: qsTr("Copy link with password")
                                    visible: root.perMeeting && !modelData.cancelled && !!modelData.url; height: visible ? implicitHeight : 0
                                    onTriggered: meeting.copy(root.linkWithPassword(modelData.url, modelData.password))
                                }
                                MenuItem {
                                    text: qsTr("Change password…"); visible: root.perMeeting; height: visible ? implicitHeight : 0
                                    onTriggered: { passwordDialog.meetingId = modelData.id; passwordField.text = modelData.password; passwordDialog.open() }
                                }
                                MenuItem {
                                    text: qsTr("New link"); visible: root.perMeeting && !modelData.running; height: visible ? implicitHeight : 0
                                    onTriggered: { newLinkDialog.meetingId = modelData.id; newLinkDialog.open() }
                                }
                                MenuItem {
                                    text: qsTr("Change time…"); enabled: !modelData.running
                                    onTriggered: { timeDialog.meetingId = modelData.id; dateField.text = Qt.locale().toString(new Date(modelData.startsAt), "dd/MM/yyyy"); timeField.text = Qt.locale().toString(new Date(modelData.startsAt), "HH:mm"); timeDialog.open() }
                                }
                                MenuItem {
                                    text: modelData.cancelled ? qsTr("Restore meeting") : qsTr("Cancel meeting"); enabled: !modelData.running
                                    visible: modelData.kind === "midweek" || modelData.kind === "weekend"; height: visible ? implicitHeight : 0
                                    onTriggered: meeting.setMeetingCancelled(modelData.id, !modelData.cancelled)
                                }
                                MenuItem {
                                    text: qsTr("Remove meeting"); enabled: !modelData.running
                                    visible: modelData.kind !== "midweek" && modelData.kind !== "weekend"; height: visible ? implicitHeight : 0
                                    onTriggered: meeting.removeMeeting(modelData.id)
                                }
                            }
                        }
                        }
                    }
                    Flow {
                        Layout.fillWidth: true; spacing: 8
                        ActionButton { text: qsTr("Share the month"); visible: root.perMeeting && root.upcoming.length > 0; onClicked: meeting.copy(root.shareMonth()) }
                        ActionButton { text: qsTr("Renew all upcoming meetings"); visible: root.perMeeting && root.upcoming.length > 0; onClicked: { newLinkDialog.meetingId = "*"; newLinkDialog.open() } }
                        ActionButton { text: qsTr("Add meeting…"); onClicked: { timeDialog.meetingId = ""; dateField.text = ""; timeField.text = ""; timeDialog.open() } }
                    }

                    // Approved stage devices and moderators (remembered across meetings).
                    Text {
                        visible: root.devicesList.length > 0
                        text: qsTr("Approved devices")
                        color: appTheme.textPrimary; font.pixelSize: 13; font.bold: true
                    }
                    Repeater {
                        model: root.devicesList
                        RowLayout {
                            Layout.fillWidth: true; spacing: 8
                            Badge { role: modelData.role }
                            Text {
                                Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 13; color: appTheme.textPrimary
                                text: modelData.name + (modelData.online ? "  ·  " + qsTr("online")
                                      : modelData.lastSeen ? "  ·  " + qsTr("last seen %1").arg(Qt.locale().toString(new Date(modelData.lastSeen * 1000), "dd/MM HH:mm")) : "")
                            }
                            ActionButton { text: qsTr("Remove"); onClicked: meeting.removeDevice(modelData.device) }
                        }
                    }
                }
            }
            Item {
                id: infoBottom
                Layout.fillWidth: true; implicitHeight: 24
                Rectangle {
                    anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    height: 1; color: appTheme.border_
                }
                FoldButton { anchors.centerIn: parent; up: true; onClicked: root.infoExpanded = false }
            }
            }
        }

        Text {
            id: root_failed
            Layout.fillWidth: true
            visible: root.state_ === "failed"
            text: qsTr("The meeting could not start: %1").arg(info.error || "")
            color: appTheme.danger; wrapMode: Text.Wrap; font.pixelSize: 13
        }

        // ── During the meeting: as on the moderator page ─────────────────
        // A card on top while someone has the floor or a hand is up; the attendance as a
        // plain list (offline people, then stage and moderator devices, last); the lobby
        // slides up from the bottom; the count and the rarer actions sit at the bottom.
        // Stable list models (MeetingRowsModel): a snapshot updates rows in place, so
        // delegates, a pressed button and an open ⋯ menu survive it.
        Rectangle {
            id: commentingCard
            readonly property var speakers: snap.speakers || []
            readonly property var nextUp: snap.next || []   // next participants (two at most)
            Layout.fillWidth: true
            visible: root.live && (speakers.length > 0 || nextUp.length > 0 || (meeting && meeting.hands.count > 0))
            color: appTheme.surface; radius: 12; border.color: appTheme.border_
            implicitHeight: cardColumn.implicitHeight + 24
            ColumnLayout {
                id: cardColumn
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 12 }
                spacing: 0
                Eyebrow { Layout.alignment: Qt.AlignHCenter; Layout.bottomMargin: 6; text: commentingCard.speakers.length > 0 ? qsTr("Commenting")
                                                                               : commentingCard.nextUp.length > 0 ? qsTr("Part")
                                                                               : qsTr("Raised hands") }
                // The next participants: their camera is open (in the scene's participant slot
                // 1 or 2); "On air" while that scene is shown, and then their microphone too.
                Repeater {
                    model: commentingCard.nextUp
                    PersonRow {
                        name: modelData.name
                        bold: !!modelData.onStage
                        tag: modelData.onStage ? qsTr("On air") : qsTr("Next")
                        tagColor: modelData.onStage ? "#3fae62" : appTheme.textMuted
                        count: modelData.count
                        last: index === commentingCard.nextUp.length - 1
                        IconButton { glyph: "dots"; faded: true; tip: qsTr("More"); onClicked: nextMenu.popup() }
                        Menu {
                            id: nextMenu
                            MenuItem { text: qsTr("Not next"); onTriggered: meeting.setNext(modelData.device, false) }
                        }
                    }
                }
                // Show part: the scene with one or two participant boxes (matching how many are
                // next) on the projection and the virtual camera. End part: back to before.
                RowLayout {
                    Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 8; Layout.bottomMargin: 8
                    visible: commentingCard.nextUp.length > 0
                    spacing: 8
                    ActionButton {
                        visible: !snap.nextOnAir
                        text: qsTr("Show part"); primary: true
                        onClicked: meeting.showPart()
                    }
                    ActionButton { text: qsTr("End part"); danger: true; onClicked: meeting.endPart() }
                }
                // Several people may have the floor at once.
                Repeater {
                    model: commentingCard.speakers
                    PersonRow {
                        name: modelData.name
                        nameColor: "#3fae62"; bold: true
                        partHolder: !!modelData.partHolder
                        count: modelData.count
                        last: index === commentingCard.speakers.length - 1 && (!meeting || meeting.hands.count === 0)
                        ActionButton {
                            text: qsTr("Done"); danger: true
                            onClicked: meeting.done(modelData.device)
                        }
                    }
                }
                Repeater {
                    model: meeting ? meeting.hands : null
                    PersonRow {
                        name: model.name; count: model.count
                        last: index === (meeting ? meeting.hands.count - 1 : 0)
                        IconButton { glyph: "mic"; filled: true; enabled: model.connected; tip: qsTr("Call on"); onClicked: meeting.callOn(model.device) }
                        IconButton { glyph: "hand"; tip: qsTr("Lower"); onClicked: meeting.lowerHand(model.device) }
                    }
                }
                ActionButton {
                    Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 8
                    visible: meeting && meeting.hands.count > 1
                    text: qsTr("Lower all")
                    onClicked: meeting.lowerAllHands()
                }
            }
        }

        Eyebrow {
            Layout.alignment: Qt.AlignHCenter; Layout.topMargin: commentingCard.visible ? 8 : 0
            visible: root.live
            text: qsTr("Attendance")
        }
        Flickable {
            id: attendanceFlick
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: root.live
            clip: true
            contentWidth: width
            contentHeight: attendanceColumn.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { }
            Column {
                id: attendanceColumn
                width: attendanceFlick.width
                // Online first (alphabetical), then offline: two passes over one model.
                Repeater {
                    model: meeting ? meeting.attendees : null
                    PersonRow {
                        width: attendanceColumn.width
                        visible: model.connected && !model.hand && !model.live && !model.nextSlot
                        name: model.name; count: model.count; partHolder: model.partHolder
                        IconButton { glyph: "mic"; outlined: true; tip: qsTr("Call on"); onClicked: meeting.callOn(model.device) }
                        IconButton { glyph: "dots"; faded: true; tip: qsTr("More"); onClicked: personMenu.popup() }
                        Menu {
                            id: personMenu
                            MenuItem { text: model.partHolder ? qsTr("Not a part-holder") : qsTr("Part-holder"); onTriggered: meeting.setPartHolder(model.device, !model.partHolder) }
                            // Two next participants at most: one per participant slot of the scenes.
                            MenuItem {
                                text: qsTr("Next participant (camera on)")
                                visible: model.partHolder; height: visible ? implicitHeight : 0
                                enabled: (snap.nextCount || 0) < 2
                                onTriggered: meeting.setNext(model.device, true)
                            }
                            MenuItem { text: qsTr("Rename…"); onTriggered: { root.renameDevice = model.device; renameField.text = model.name; renameDialog.open() } }
                            MenuItem { text: qsTr("Remove from meeting"); onTriggered: meeting.remove(model.device) }
                        }
                    }
                }
                Repeater {
                    model: meeting ? meeting.attendees : null
                    PersonRow {
                        width: attendanceColumn.width
                        visible: !model.connected && !model.hand && !model.live
                        name: model.name; count: model.count; partHolder: model.partHolder
                        // closed the meeting page, or lost the connection
                        tag: model.partHolder ? qsTr("Part") + " · " + qsTr("Disconnected") : qsTr("Disconnected")
                        nameColor: appTheme.textMuted
                    }
                }
                // Stage devices and moderators: for information, faded at the end.
                Repeater {
                    objectName: "staffOnline"
                    model: snap.staff || []
                    PersonRow {
                        width: attendanceColumn.width
                        opacity: 0.5
                        name: modelData.name + (modelData.networkChanged ? "  · " + qsTr("new network") : "")
                        count: -1
                        Badge { role: modelData.role }
                    }
                }
            }
        }
        GridLayout {
            Layout.fillWidth: true
            visible: root.live
            columns: root.compact ? 1 : 2
            rowSpacing: 6
            // Hall (after the leveler) and the whole meeting sound attendees hear.
            ColumnLayout {
                id: meters
                readonly property var levels: meeting ? meeting.levels : ({})
                visible: meters.levels.hall !== undefined
                Layout.alignment: root.compact ? Qt.AlignHCenter : Qt.AlignLeft | Qt.AlignVCenter
                spacing: 3
                LevelMeter {
                    label: qsTr("Hall"); db: meters.levels.hall !== undefined ? meters.levels.hall : -120
                    extra: (meters.levels.gain || 0) >= 0.5 ? "+" + Math.round(meters.levels.gain) + " dB" : ""
                }
                LevelMeter { label: qsTr("Meeting"); db: meters.levels.program !== undefined ? meters.levels.program : -120 }
            }
            RowLayout {
            Layout.fillWidth: true
            Item { Layout.fillWidth: true }
            Text {
                text: (snap.people || 0) === 1 ? qsTr("1 person watching") : qsTr("%1 people watching").arg(snap.people || 0)
                color: appTheme.textMuted; font.pixelSize: 13
            }
            IconButton {
                glyph: "dots"; outlined: true; tip: qsTr("More options")
                onClicked: moreMenu.popup()
                Menu {
                    id: moreMenu
                    MenuItem { text: qsTr("Copy count"); onTriggered: meeting.copyCount() }
                    MenuItem {
                        text: snap.micsLocked === false ? qsTr("Lock microphones") : qsTr("Unlock microphones")
                        onTriggered: meeting.lockMics(snap.micsLocked === false)
                    }
                }
            }
            // Centred under the meters when narrow; at the right edge when wide.
            Item { Layout.fillWidth: true; visible: root.compact }
            }
        }

        Item { Layout.fillHeight: true; visible: !root.live }
    }

    // ── The lobby during the meeting: grows from the bottom of the panel when someone
    // waits (the lists above shrink, nothing is covered) and goes when nobody is left ──
    Rectangle {
        id: lobbySheet
        objectName: "lobbySheet"
        readonly property bool open: root.live && !!meeting && meeting.lobby.count > 0
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: open ? Math.min(sheetColumn.implicitHeight + 28, parent.height * 0.45) : 0
        Behavior on height { NumberAnimation { duration: 280; easing.type: Easing.OutCubic } }
        visible: height > 0
        clip: true
        color: appTheme.surface
        Rectangle { anchors { left: parent.left; right: parent.right; top: parent.top } height: 1; color: appTheme.border_ }
        Flickable {
            anchors { fill: parent; topMargin: 14; leftMargin: 16; rightMargin: 16; bottomMargin: 14 }
            clip: true
            contentWidth: width; contentHeight: sheetColumn.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            ColumnLayout {
                id: sheetColumn
                width: parent.width
                spacing: 0
                Eyebrow { Layout.alignment: Qt.AlignHCenter; Layout.bottomMargin: 6; text: qsTr("Lobby") }
                Repeater {
                    model: meeting ? meeting.lobby : null
                    PersonRow {
                        name: model.name; count: model.count
                        last: index === (meeting ? meeting.lobby.count - 1 : 0)
                        RowLayout {
                            spacing: 0
                            ActionButton { text: qsTr("Admit"); primary: true; onClicked: meeting.admit(model.device) }
                            ActionButton { text: qsTr("Refuse"); onClicked: meeting.remove(model.device) }
                        }
                    }
                }
            }
        }
    }

    // Docked: the seam against the page content.
    Rectangle {
        objectName: "dockSeam"
        visible: root.docked
        anchors { left: parent.left; top: parent.top; bottom: parent.bottom }
        width: 1; color: appTheme.borderChrome
    }

    function showQr(label, url) {
        qrDialog.label = label
        qrDialog.url = url
        meeting.showQr(url)
        qrDialog.open()
    }

    ConsoleDialog {
        id: qrDialog
        objectName: "qrDialog"
        property string label: ""
        property string url: ""
        title: label
        okText: qsTr("Close"); cancelVisible: false
        onClosed: meeting.clearQr()
        Rectangle {
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: Math.min(240, qrDialog.availableWidth)
            Layout.preferredHeight: Layout.preferredWidth
            radius: 10
            color: "white"     // a white scanning surface in both themes
            Image {
                objectName: "qrImage"
                anchors.fill: parent; anchors.margins: 8
                source: meeting ? meeting.qrImage : ""
                fillMode: Image.PreserveAspectFit
                smooth: false
                visible: status === Image.Ready
                Accessible.name: qsTr("QR code")
            }
            Text {
                anchors.fill: parent; anchors.margins: 14
                visible: !(meeting && meeting.qrImage)
                text: meeting && meeting.qrFailed ? qsTr("Could not make the QR code.") : qsTr("Generating QR code…")
                horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                wrapMode: Text.Wrap; color: "#303740"; font.pixelSize: 13
            }
        }
        Text {
            Layout.fillWidth: true
            text: qsTr("Scan it with the phone's camera to open the link.")
            color: appTheme.textSecondary; font.pixelSize: 12; wrapMode: Text.Wrap
            horizontalAlignment: Text.AlignHCenter
        }
        Text {
            Layout.fillWidth: true
            text: qrDialog.url
            color: appTheme.textMuted; font.pixelSize: 12; wrapMode: Text.WrapAnywhere
            horizontalAlignment: Text.AlignHCenter
        }
    }

    ConsoleDialog {
        id: newLinkDialog
        property string meetingId: ""
        title: meetingId === "*" ? qsTr("Renew every upcoming link?") : qsTr("Replace the link?")
        okText: meetingId === "*" ? qsTr("Renew") : qsTr("Replace"); okDanger: true
        Text {
            Layout.fillWidth: true
            text: qsTr("Everyone will need the new link and password. Moderators, stage devices and remote controls will need to be approved again.")
            color: appTheme.textPrimary; font.pixelSize: 13; wrapMode: Text.Wrap
        }
        onAccepted: meetingId === "*" ? meeting.renewUpcoming() : meeting.newLink(meetingId)
    }

    ConsoleDialog {
        id: passwordDialog
        property string meetingId: ""
        title: qsTr("Meeting password")
        okEnabled: /^\S{4,32}$/.test(passwordField.text.trim())
        onOpened: { passwordField.forceActiveFocus(); passwordField.selectAll() }
        ConsoleField { id: passwordField; maximumLength: 32; onAccepted: if (passwordDialog.okEnabled) passwordDialog.accept() }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; color: appTheme.textMuted; font.pixelSize: 12
            text: qsTr("4 to 32 characters, without spaces. The link stays the same, and approved devices are kept.")
        }
        onAccepted: meeting.setPassword(passwordField.text.trim(), meetingId)
    }

    ConsoleDialog {
        id: timeDialog
        objectName: "timeDialog"
        property string meetingId: ""
        title: meetingId ? qsTr("Change the meeting time") : qsTr("Add a meeting")
        okText: meetingId ? qsTr("Change") : qsTr("Add")
        okEnabled: dateField.text.trim().length > 0 && timeField.text.trim().length > 0
        onOpened: dateField.forceActiveFocus()
        GridLayout {
            Layout.fillWidth: true; columns: 2; columnSpacing: 10; rowSpacing: 8
            Text { text: qsTr("Date"); color: appTheme.textSecondary; font.pixelSize: 13 }
            ConsoleField { id: dateField; objectName: "dateField"; placeholderText: qsTr("DD/MM/YYYY"); inputMethodHints: Qt.ImhDate }
            Text { text: qsTr("Time"); color: appTheme.textSecondary; font.pixelSize: 13 }
            ConsoleField { id: timeField; placeholderText: "HH:MM"; inputMethodHints: Qt.ImhTime; onAccepted: if (timeDialog.okEnabled) timeDialog.accept() }
        }
        onAccepted: timeDialog.meetingId ? meeting.moveMeeting(timeDialog.meetingId, dateField.text, timeField.text)
                                         : meeting.addMeeting(dateField.text, timeField.text)
    }

    ConsoleDialog {
        id: renameDialog
        title: qsTr("Rename attendee")
        okEnabled: renameField.text.trim().length > 0
        onOpened: { renameField.forceActiveFocus(); renameField.selectAll() }
        ConsoleField { id: renameField; onAccepted: if (renameDialog.okEnabled) renameDialog.accept() }
        onAccepted: if (renameField.text.trim().length > 0) meeting.rename(root.renameDevice, renameField.text.trim())
    }
}
