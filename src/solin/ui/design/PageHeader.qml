pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: heading
    required property string title
    required property real horizontalInset
    property alias titleBadge: badge.text
    property string subtitle
    property Component titleContent
    property list<Action> actions
    property list<Action> secondaryActions
    property alias leadingControls: leading.data
    property alias controls: controls.data
    property alias subheader: secondary.data
    spacing: 0

    Item {
        Layout.fillWidth: true
        Layout.preferredHeight: Theme.pageHeaderHeight

        RowLayout {
            id: primary
            anchors.fill: parent
            anchors.leftMargin: heading.horizontalInset
            anchors.rightMargin: heading.horizontalInset
            anchors.bottomMargin: divider.height
            spacing: 12

            RowLayout {
                id: leading
                visible: implicitWidth > 0
                spacing: 8
            }
            Loader {
                active: !!heading.titleContent
                visible: active
                sourceComponent: heading.titleContent
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredHeight: primary.height
            }
            ColumnLayout {
                id: titles
                visible: !heading.titleContent
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                // Keep the title row's width cap local so trailing controls stay at the edge.
                Layout.maximumWidth: Infinity
                spacing: 4
                RowLayout {
                    Layout.alignment: Qt.AlignLeft
                    Layout.minimumWidth: 0
                    Layout.maximumWidth: implicitWidth
                    spacing: 8
                    Label {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: heading.title
                        color: Theme.text
                        font: Typography.pageTitle
                        elide: Text.ElideRight
                        Accessible.role: Accessible.Heading
                    }
                    Label {
                        id: badge
                        visible: text.length > 0
                        padding: 2
                        leftPadding: 8
                        rightPadding: 8
                        font: Typography.captionStrong
                        color: Theme.accent
                        background: Rectangle {
                            radius: height / 2
                            color: Theme.tint
                        }
                    }
                }
                Label {
                    Layout.fillWidth: true
                    visible: text.length > 0
                    text: heading.subtitle
                    color: Theme.muted
                    font: Typography.pageSubtitle
                    elide: Text.ElideRight
                }
            }

            RowLayout {
                id: controls
                visible: implicitWidth > 0
                Layout.fillWidth: false
                Layout.maximumWidth: primary.width * 0.6
                spacing: 8
            }
            Loader {
                active: heading.actions.length > 0 || heading.secondaryActions.length > 0
                visible: active
                sourceComponent: HeaderActions {
                    actions: heading.actions
                    secondaryActions: heading.secondaryActions
                    availableSpace: primary.width - (titles.visible ? Math.min(titles.implicitWidth, primary.width * 0.4) : 0)
                                    - (leading.visible ? leading.width + primary.spacing : 0)
                                    - (controls.visible ? controls.width + primary.spacing : 0) - primary.spacing
                }
            }
        }
        Rectangle {
            id: divider
            anchors.bottom: parent.bottom
            width: parent.width
            height: 1
            color: Theme.line
        }
    }

    ColumnLayout {
        id: secondary
        Layout.fillWidth: true
        Layout.alignment: Qt.AlignHCenter
        Layout.leftMargin: heading.horizontalInset
        Layout.rightMargin: heading.horizontalInset
        spacing: 8
    }

    Rectangle {
        visible: secondary.implicitHeight > 0
        Layout.fillWidth: true
        implicitHeight: 1
        color: Theme.line
        opacity: 0.5
    }
}
