import QtQuick

// Panels with local navigation provide a return target that can follow a recycled delegate.
FocusScope {
    property int placement: WorkspaceTool.Temporary
    property Component headerActions
    property bool canGoBack: false
    property string detailTitle
    property Item entryFocus
    property Item returnFocus
    signal backRequested()
}
