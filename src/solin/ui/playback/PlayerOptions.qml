pragma Singleton
import QtQml

QtObject {
    enum Order { Off, Next, Random }

    readonly property string orderTitle: qsTr("Playback order")
    readonly property string speedTitle: qsTr("Playback speed")
    readonly property var orders: [
        { value: PlayerOptions.Off, label: qsTr("None"), glyph: "stop-after" },
        { value: PlayerOptions.Next, label: qsTr("Next track"), glyph: "in-order" },
        { value: PlayerOptions.Random, label: qsTr("Random"), glyph: "shuffle" }
    ]

    function speeds(rates: var, locale: var): var {
        return rates.map(value => ({
            value, label: value.toLocaleString(locale, "g", 3) + "×"
        }))
    }

    function loopTitle(order: int): string {
        return order === PlayerOptions.Off ? qsTr("Repeat track") : qsTr("Repeat queue")
    }
}
