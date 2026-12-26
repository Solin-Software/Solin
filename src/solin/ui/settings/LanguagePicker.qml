import QtQuick
import Solin.I18n
import "../design"

SearchableComboBox {
    required property string language

    implicitWidth: 198
    Accessible.name: qsTr("Language")
    currentValue: language
    model: Languages.choices
}
