// MeetingDetailView.qml - meeting detail shell hosting PlaylistTreeView.
import QtQuick 2.15
import QtQuick.Layouts 1.15
import QtQuick.Controls 2.15

Rectangle {
    id: root
    color: appTheme.bg

    readonly property int contentLeftInset: 16
    readonly property int contentRightInset: 12
    readonly property int scrollbarGutter: 12
    readonly property int scrollbarContentGap: 8
    readonly property color bg: appTheme.bg
    readonly property color surface: appTheme.surface
    readonly property color hover: appTheme.hover
    readonly property color hoverStrong: appTheme.hoverStrong
    readonly property color border_: appTheme.border_
    readonly property color borderStrong: appTheme.borderStrong
    readonly property color textPrimary: appTheme.textPrimary
    readonly property color textSecondary: appTheme.textSecondary
    readonly property color textMuted: appTheme.textMuted
    readonly property color textDim: appTheme.textDim
    readonly property color accent: typeof pillColor !== "undefined" ? pillColor : appTheme.accent
    readonly property color accentTint: appTheme.accentTint
    readonly property color previewBg: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.12)
    readonly property color previewBorder: appTheme.accent
    readonly property color success: appTheme.success
    readonly property color danger: appTheme.danger
    readonly property color dangerSubtle: appTheme.dangerSubtle

    readonly property bool hasController: typeof controller !== "undefined" && controller !== null
    readonly property bool hasItems: hasController && controller.hasItems

    property string externalDropListId: "root"
    property int externalDropIndex: -1
    property string externalDropTreeId: ""
    property int externalDropStructureRevision: -1
    property int dropIndicatorIndex: -1

    function picon(name, size, colorHex) {
        return "image://playlisticons/" + name + "/" + size + "/" + colorHex
    }

    function iconHex(colorValue) {
        return String(colorValue).replace("#", "")
    }

    function pointerEntered() {
        if (root.hasController)
            controller.pointerEnter()
    }

    function pointerExited() {
        if (root.hasController)
            controller.pointerExit()
    }

    function openLazyModal(loader) {
        if (loader.item) {
            loader.item.open()
            return
        }
        loader.active = true
    }

    function getIndexAt(rootY) {
        var local = meetingTree.mapFromItem(root, 0, rootY)
        var index = meetingTree.getIndexAt(local.y)
        externalDropListId = meetingTree.externalDropListId
        externalDropIndex = meetingTree.externalDropIndex
        externalDropTreeId = meetingTree.externalDropTreeId
        externalDropStructureRevision = meetingTree.externalDropStructureRevision
        return index
    }

    function clearExternalDropPreview() {
        meetingTree.clearExternalDropPreview()
        externalDropListId = "root"
        externalDropIndex = -1
        externalDropTreeId = ""
        externalDropStructureRevision = -1
        dropIndicatorIndex = -1
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Item {
            id: meetingHeader
            objectName: "meetingDetailHeader"
            Layout.fillWidth: true
            Layout.preferredHeight: headerLayout.implicitHeight + 16

            RowLayout {
                id: headerLayout
                anchors.fill: parent
                anchors.margins: 8
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                spacing: 10

                HeaderButton {
                    iconName: "back"
                    iconSize: 15
                    colorHex: root.iconHex(root.textMuted)
                    toolTipText: qsTranslate("_PlaylistEditView", "Back")
                    onClicked: if (root.hasController) controller.backClicked()
                }

                Text {
                    text: typeof meetingPill !== "undefined" ? meetingPill : ""
                    color: root.accent
                    font.pixelSize: 9
                    font.weight: Font.ExtraBold
                    font.letterSpacing: 1.0
                    verticalAlignment: Text.AlignVCenter
                }

                Text {
                    text: "·"
                    color: root.textMuted
                    font.pixelSize: 14
                    font.weight: Font.Bold
                    verticalAlignment: Text.AlignVCenter
                }

                Text {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 100
                    text: typeof meetingDate !== "undefined" ? meetingDate : ""
                    color: root.textSecondary
                    font.pixelSize: 12
                    font.weight: Font.Medium
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                }

                HeaderButton {
                    id: restoreBtn
                    visible: root.hasController && controller.canonicalRestoreAvailable
                    iconName: "refresh"
                    iconSize: 14
                    colorHex: root.iconHex(root.accent)
                    accentButton: true
                    toolTipText: qsTranslate(
                        "MeetingCanonicalRestore",
                        "Restore official meeting content"
                    )
                    onClicked: if (root.hasController) controller.restoreCanonicalContent()
                }

                MeetingFolderControl {
                    id: folderControl
                    visible: root.hasController && controller.folderManagementAvailable
                    bridge: root.hasController ? controller : null
                    accent: root.accent
                }

                HeaderButton {
                    id: plusBtn
                    objectName: "meetingAddMedia"
                    iconName: "plus"
                    iconSize: 14
                    colorHex: root.iconHex(root.accent)
                    accentButton: true
                    toolTipText: qsTranslate("_PlaylistEditView", "Add Media")
                    onClicked: addMenu.open()

                    Menu {
                        id: addMenu
                        y: parent.height + 4
                        width: 244
                        background: MenuPanel {}

                        MenuItem {
                            text: qsTranslate("_PlaylistEditView", "Local File...")
                            icon.source: root.picon("plus", 13, root.iconHex(root.textMuted))
                            onTriggered: if (root.hasController) controller.addClicked()
                            contentItem: MenuLabel { label: parent.text; iconSrc: parent.icon.source }
                            background: MenuBg { hovered: parent.hovered }
                        }

                        MenuItem {
                            text: qsTranslate("JwpubSelectionBridge", "Public talk media…")
                            icon.source: root.picon("public_talk", 13, root.iconHex(root.textMuted))
                            onTriggered: if (root.hasController) controller.publicTalkMediaClicked()
                            contentItem: MenuLabel { label: parent.text; iconSrc: parent.icon.source }
                            background: MenuBg { hovered: parent.hovered }
                        }

                        MenuItem {
                            text: qsTranslate("_PlaylistEditView", "Search JW.org...")
                            icon.source: root.picon("media_video", 13, root.iconHex(root.textMuted))
                            onTriggered: root.openLazyModal(jwCatalogLoader)
                            contentItem: MenuLabel { label: parent.text; iconSrc: parent.icon.source }
                            background: MenuBg { hovered: parent.hovered }
                        }

                        MenuItem {
                            text: qsTranslate("_PlaylistEditView", "Add Song...")
                            icon.source: root.picon("media_audio", 13, root.iconHex(root.textMuted))
                            onTriggered: root.openLazyModal(jwSongsLoader)
                            contentItem: MenuLabel { label: parent.text; iconSrc: parent.icon.source }
                            background: MenuBg { hovered: parent.hovered }
                        }

                        MenuItem {
                            text: qsTranslate("_PlaylistEditView", "Part...")
                            icon.source: root.picon("media_part", 13, root.iconHex(root.textMuted))
                            onTriggered: if (root.hasController) controller.newPartClicked()
                            contentItem: MenuLabel { label: parent.text; iconSrc: parent.icon.source }
                            background: MenuBg { hovered: parent.hovered }
                        }
                    }
                }

                SmallToolButton {
                    iconName: "section"
                    label: qsTranslate("_PlaylistEditView", "Section")
                    toolTipText: qsTranslate("_PlaylistEditView", "Add a new section")
                    onClicked: if (root.hasController) controller.newSectionClicked()
                }
            }
        }

        Rectangle {
            id: headerSeparator
            Layout.fillWidth: true
            Layout.preferredHeight: 1
            color: root.border_
            opacity: 0.75
        }

        PlaylistTreeView {
            id: meetingTree
            Layout.fillWidth: true
            Layout.fillHeight: true
            playlistController: root.hasController ? controller : null
            treeSource: root.hasController ? controller.treeSource : null
            hasItems: root.hasItems
            contentLeftInset: root.contentLeftInset
            contentRightInset: root.contentRightInset
            scrollbarGutter: root.scrollbarGutter
            scrollbarContentGap: root.scrollbarContentGap
            bg: root.bg
            surface: root.surface
            hover: root.hover
            border_: root.border_
            borderStrong: root.borderStrong
            textPrimary: root.textPrimary
            textSecondary: root.textSecondary
            textMuted: root.textMuted
            textDim: root.textDim
            accent: root.accent
            accentTint: root.accentTint
            danger: root.danger
            dangerSubtle: root.dangerSubtle
        }
    }

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: meetingHeader.height + headerSeparator.height
        anchors.bottom: parent.bottom
        z: 900
        visible: root.hasController && controller.syncBusy
        color: Qt.rgba(root.bg.r, root.bg.g, root.bg.b, 0.82)

        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
        }

        Rectangle {
            anchors.centerIn: parent
            width: Math.min(360, parent.width - 48)
            height: 154
            radius: 12
            color: root.surface
            border.width: 1
            border.color: root.borderStrong

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 20
                spacing: 12

                Text {
                    Layout.fillWidth: true
                    text: controller.syncBusyMessage !== ""
                          ? controller.syncBusyMessage
                          : qsTranslate("_PlaylistEditView", "Offline / Syncing")
                    color: root.textSecondary
                    font.pixelSize: 12
                    font.weight: Font.Medium
                    horizontalAlignment: Text.AlignHCenter
                }

                ProgressBar {
                    Layout.fillWidth: true
                    indeterminate: true
                }

                Button {
                    Layout.alignment: Qt.AlignHCenter
                    text: qsTranslate("PlaylistTransferDialog", "Cancel")
                    enabled: root.hasController && controller.modalCancellable
                    onClicked: controller.cancelModalOperation()
                }
            }
        }
    }

    MediaPlacementOverlay {
        placementBridge: root.hasController ? controller.partPlacement : null
        onVisibleChanged: {
            if (!visible && placementBridge && placementBridge.showPlacement)
                placementBridge.cancelSelection()
        }
    }

    Loader {
        id: jwCatalogLoader
        anchors.fill: parent
        z: 1000
        active: false
        onLoaded: item.open()
        sourceComponent: Component {
            JWMediaCatalogModal {
                anchors.fill: parent
            }
        }
    }

    Loader {
        id: jwSongsLoader
        anchors.fill: parent
        z: 1001
        active: false
        onLoaded: item.open()
        sourceComponent: Component {
            JWSongsModal {
                anchors.fill: parent
            }
        }
    }

    component HeaderButton: Rectangle {
        id: hdrBtn
        enabled: !root.hasController || !controller.syncBusy
        property string iconName: ""
        property int iconSize: 14
        property string colorHex: root.iconHex(root.textMuted)
        property string toolTipText: ""
        property bool accentButton: false
        signal clicked()

        implicitWidth: 32
        implicitHeight: 32
        radius: 8
        color: enabled && hdrMa.containsMouse
               ? (accentButton ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.26) : root.hover)
               : (accentButton ? root.accentTint : "transparent")
        border.width: 1
        border.color: enabled && hdrMa.containsMouse
                      ? (accentButton ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.55) : root.borderStrong)
                      : (accentButton ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.35) : root.border_)
        opacity: enabled ? 1.0 : 0.38
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on border.color { ColorAnimation { duration: 120 } }

        Image {
            anchors.centerIn: parent
            width: hdrBtn.iconSize
            height: hdrBtn.iconSize
            source: root.picon(hdrBtn.iconName, hdrBtn.iconSize,
                               hdrMa.containsMouse ? root.iconHex(root.textSecondary) : hdrBtn.colorHex)
        }

        MouseArea {
            id: hdrMa
            anchors.fill: parent
            enabled: hdrBtn.enabled
            hoverEnabled: true
            onEntered: root.pointerEntered()
            onExited: root.pointerExited()
            onClicked: hdrBtn.clicked()
        }

        AppToolTip {
            visible: hdrBtn.enabled && hdrMa.containsMouse && hdrBtn.toolTipText !== ""
            text: hdrBtn.toolTipText
        }
    }

    component SmallToolButton: Rectangle {
        id: stb
        enabled: !root.hasController || !controller.syncBusy
        property string iconName: ""
        property string label: ""
        property string toolTipText: ""
        signal clicked()
        implicitWidth: stbRow.implicitWidth + 14
        implicitHeight: 30
        radius: 7
        color: stbMa.containsMouse ? root.hover : "transparent"
        border.width: 1
        border.color: stbMa.containsMouse ? root.borderStrong : root.border_
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on border.color { ColorAnimation { duration: 120 } }

        Row {
            id: stbRow
            anchors.centerIn: parent
            spacing: 5
            Image {
                anchors.verticalCenter: parent.verticalCenter
                width: 13
                height: 13
                source: root.picon(
                    stb.iconName,
                    13,
                    root.iconHex(stbMa.containsMouse ? root.textSecondary : root.textMuted)
                )
            }
            Text {
                visible: stb.label !== ""
                anchors.verticalCenter: parent.verticalCenter
                text: stb.label
                color: stbMa.containsMouse ? root.textSecondary : root.textMuted
                font.pixelSize: 11
                font.weight: Font.Medium
            }
        }
        MouseArea {
            id: stbMa
            anchors.fill: parent
            hoverEnabled: true
            onEntered: root.pointerEntered()
            onExited: root.pointerExited()
            onClicked: stb.clicked()
        }

        AppToolTip {
            visible: stb.enabled && stbMa.containsMouse && stb.toolTipText !== ""
            text: stb.toolTipText
        }
    }

    component MenuPanel: Rectangle {
        color: root.hoverStrong
        radius: 8
        border.width: 1
        border.color: root.borderStrong
    }

    component MenuLabel: RowLayout {
        property string label: ""
        property string iconSrc: ""
        property bool danger: false
        spacing: 8
        anchors.leftMargin: 8
        Image {
            Layout.preferredWidth: 13
            Layout.preferredHeight: 13
            source: iconSrc
        }
        Text {
            Layout.fillWidth: true
            text: label
            color: danger ? root.danger : root.textSecondary
            font.pixelSize: 12
        }
    }

    component MenuBg: Rectangle {
        property bool hovered: false
        property bool danger: false
        color: hovered ? (danger ? root.dangerSubtle : root.hoverStrong) : "transparent"
        radius: 6
    }
}
