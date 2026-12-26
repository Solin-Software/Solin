import QtQuick
import QtQuick.Layouts

StackLayout {
    id: panels
    transform: IndexSlide {
        currentIndex: panels.currentIndex
        viewVisible: panels.visible
    }
}
