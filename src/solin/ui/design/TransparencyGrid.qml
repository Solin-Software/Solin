pragma ComponentBehavior: Bound
import QtQuick

// Backdrop that reveals a translucent color. Software rendering cannot clip an image to round corners.
Rectangle {
    id: grid
    property int cell: 6
    readonly property int columns: Math.ceil(width / cell)
    readonly property int rows: Math.ceil(height / cell)

    color: "#ffffff"

    Repeater {
        model: Math.ceil(grid.columns * grid.rows / 2)
        Rectangle {
            required property int index
            readonly property int row: Math.floor(index * 2 / grid.columns)
            readonly property int column: (index * 2) % grid.columns + (grid.columns % 2 ? 0 : row % 2)
            x: column * grid.cell
            y: row * grid.cell
            width: Math.min(grid.cell, grid.width - x)
            height: Math.min(grid.cell, grid.height - y)
            visible: width > 0 && height > 0
            color: "#c4c4c4"
            topLeftRadius: row === 0 && column === 0 ? grid.radius : 0
            topRightRadius: row === 0 && column === grid.columns - 1 ? grid.radius : 0
            bottomLeftRadius: row === grid.rows - 1 && column === 0 ? grid.radius : 0
            bottomRightRadius: row === grid.rows - 1 && column === grid.columns - 1 ? grid.radius : 0
        }
    }
}
