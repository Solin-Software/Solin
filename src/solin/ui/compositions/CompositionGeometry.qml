import QtQuick

QtObject {
    function clamp(value: real, high: real): real {
        return Math.max(0, Math.min(value, high))
    }

    // Precompute legal starts once per drag. Only peer guides align any pair of edges.
    function targets(size: real, peers: var, axis: string, extent: string): var {
        const result = []
        function add(guide, offset) {
            const start = guide - offset
            if (start >= 0 && start + size <= 1)
                result.push({start, guide})
        }
        add(0, 0)
        add(0.05, 0)
        add(1 / 3, size / 2)
        add(0.5, size / 2)
        add(2 / 3, size / 2)
        add(0.95, size)
        add(1, size)
        for (const peer of peers) {
            for (const fraction of [0, 0.5, 1]) {
                const guide = peer[axis] + peer[extent] * fraction
                add(guide, 0)
                add(guide, size / 2)
                add(guide, size)
            }
        }
        return result
    }

    function snap(value: real, pixels: real, candidates: var, previous: var): var {
        if (previous?.guide >= 0 && Math.abs(value - previous.start) * pixels <= 12)
            return previous
        let distance = 8
        let result = {start: value, guide: -1}
        for (const candidate of candidates) {
            const delta = Math.abs(value - candidate.start) * pixels
            if (delta < distance) {
                result = candidate
                distance = delta
            }
        }
        return result
    }

    function move(value: real, size: real, delta: real): real {
        return delta ? clamp(value + delta, 1 - size) : value
    }

    function limit(start: real, size: real, direction: int): real {
        if (direction < 0)
            return start + size
        if (direction > 0)
            return 1 - start
        return size + 2 * Math.min(start, 1 - start - size)
    }

    // Text side handles reflow. Vertical and corner handles scale the type and its box together.
    function resize(box: var, handle: var, dx: real, dy: real, free: bool): var {
        const text = box.kind === "text"
        const dw = dx * handle.x
        const dh = dy * handle.y
        const maxWidth = limit(box.x, box.width, handle.x)
        const maxHeight = limit(box.y, box.height, handle.y)
        let width, height
        if (text ? !handle.y : free) {
            width = Math.max(Math.min(0.02, box.width), Math.min(box.width + dw, maxWidth))
            height = Math.max(Math.min(0.02, box.height), Math.min(box.height + dh, maxHeight))
            if (text)
                height = box.height
        } else {
            const delta = Math.abs(dw / box.width) > Math.abs(dh / box.height)
                ? dw / box.width : dh / box.height
            const low = Math.min(1, Math.max(0.02 / box.width, 0.02 / box.height))
            const high = Math.max(1, Math.min(maxWidth / box.width, maxHeight / box.height,
                                              text ? 1 / box.font_size : Infinity))
            const factor = Math.min(high, Math.max(low, 1 + delta))
            width = box.width * factor
            height = box.height * factor
        }
        const x = clamp(box.x + (box.width - width) * (1 - handle.x) / 2, 1 - width)
        const y = clamp(box.y + (box.height - height) * (1 - handle.y) / 2, 1 - height)
        if (text && !handle.y)
            return {x, width}
        return text ? {x, y, width, font_size: box.font_size * width / box.width}
                    : {x, y, width, height}
    }
}
