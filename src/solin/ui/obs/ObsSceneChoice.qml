import QtQuick
import QtQuick.Controls

ComboBox {
    id: choice
    required property var obs
    required property string scene
    property bool allowEmpty: true
    property string excludedScene
    signal chosen(string name)

    readonly property var names: {
        const result = allowEmpty ? [""] : []
        for (const name of obs.scenes) {
            if (!excludedScene || name !== excludedScene)
                result.push(name)
        }
        if (scene && scene !== excludedScene && !result.includes(scene))
            result.push(scene)
        return result
    }

    implicitContentWidthPolicy: ComboBox.ContentItemImplicitWidth
    implicitWidth: 164
    model: names.map(name => !name ? qsTr("None")
                           : obs.scenes.includes(name) || !obs.connected ? name
                           : qsTr("%1 (unavailable)").arg(name))
    currentIndex: names.indexOf(scene)
    enabled: obs.writable && (obs.connected || (allowEmpty && scene.length > 0))
    onActivated: index => chosen(names[index])
}
