.pragma library

// Positions and extents are fractions of the output. Distances and angles use
// viewport pixels so rotation and snapping are independent of the aspect ratio.
const minimum = 0.02
const maxSize = 4
const maxPosition = 2
const maxCrop = 0.99
const epsilon = 1e-9
const fullCanvas = {x: 0, y: 0, width: 1, height: 1, fit: "cover"}
const edges = ["left", "top", "right", "bottom"]

function clamp(value, low, high) {
    return Math.min(high, Math.max(low, value))
}

function sameEdges(a, b) {
    return edges.every(key => Math.abs(a[key] - b[key]) < epsilon)
}

function patch(before, after) {
    const result = {id: before.id}
    for (const key of ["x", "y", "width", "height", "rotation"]) {
        if (Math.abs(after[key] - before[key]) > epsilon)
            result[key] = after[key]
    }
    if (after.mirror !== before.mirror)
        result.mirror = after.mirror
    if (after.fit !== before.fit)
        result.fit = after.fit
    if (!sameEdges(before.crop, after.crop)
            || !sameEdges(before.crop.beforeFit ?? before.crop, after.crop.beforeFit ?? after.crop))
        result.crop = after.crop
    return Object.keys(result).length > 1 ? result : null
}

function moveAxis(start, size, delta, viewport, margin, guide) {
    const overlap = Math.min(minimum, size)
    const low = Math.min(start, Math.max(-maxPosition, overlap - size))
    const high = Math.max(start, 1 - overlap)
    const pos = clamp(start + delta, low, high)
    if (!viewport)
        return {pos, guide: -1}

    // Keep the current guide out to 14 px before acquiring a new one at 8 px.
    const safe = margin / viewport
    const anchors = [[safe, 0], [0.5, 0], [0.5, size / 2], [0.5, size], [1 - safe, size]]
    for (const retain of [true, false]) {
        let best = null
        for (const [target, offset] of anchors) {
            if (retain && target !== guide)
                continue
            const candidate = target - offset
            const distance = Math.abs(candidate - pos) * viewport
            if (candidate >= low && candidate <= high && distance <= (retain ? 14 : 8)
                    && (!best || distance < best.distance))
                best = {pos: candidate, guide: target, distance}
        }
        if (best)
            return best
    }
    return {pos, guide: -1}
}

function move(layer, dx, dy, width = 0, height = 0, guides = {}) {
    const margin = 0.05 * Math.min(width, height)
    const x = moveAxis(layer.x, layer.width, dx, width, margin, guides.x)
    const y = moveAxis(layer.y, layer.height, dy, height, margin, guides.y)
    return {layer: Object.assign({}, layer, {x: x.pos, y: y.pos}), guides: {x: x.guide, y: y.guide}}
}

function limits(start, size, direction) {
    const overlap = Math.max(0, Math.min(minimum, size, start + size, 1 - start))
    const anchor = (1 - direction) / 2
    const fixed = start + size * anchor
    let low = Math.min(size, minimum)
    let high = maxSize
    if (anchor > 0) {
        low = Math.max(low, (fixed - (overlap ? 1 - overlap : maxPosition)) / anchor)
        high = Math.min(high, (fixed - Math.min(0, start)) / anchor)
    }
    if (anchor < 1) {
        if (overlap)
            low = Math.max(low, (overlap - fixed) / (1 - anchor))
        high = Math.min(high, (Math.max(1, start + size) - fixed) / (1 - anchor))
    }
    return {low: Math.min(size, low), high: Math.max(size, high)}
}

function cropped(size, range, delta, crop, edge, opposite, picture) {
    if (!delta)
        return size
    const visible = 1 - crop[edge] - crop[opposite]
    const source = size / visible
    const upper = Math.min(maxCrop, Math.max(crop[edge], maxCrop - crop[opposite]))
    // Keep a usable part of the picture, even if the fixed edge is in a margin.
    const low = Math.min(size, Math.max(range.low, minimum + (picture[opposite] ?? 0)))
    const desired = clamp(size + delta, low, range.high)
    const next = clamp(crop[edge] + (size - desired) / source, 0, upper)
    // An almost fully cropped source may not represent the requested change.
    const result = size - (next - crop[edge]) * source
    if (result < range.low - epsilon || result > range.high + epsilon
            || Math.abs(result - (1 - next - crop[opposite]) * source) > epsilon)
        return size
    crop[edge] = next
    return clamp(result, range.low, range.high)
}

// Handle coordinates are signs (-1, 0, +1) in the layer's local axes.
function resize(layer, handle, dx, dy, aspect, free, cropping, picture) {
    const radians = layer.rotation * Math.PI / 180
    const c = Math.cos(radians)
    const s = Math.sin(radians)
    const dw = handle.x * (c * dx + s * dy / aspect)
    const dh = handle.y * (c * dy - s * dx * aspect)
    const w = layer.width
    const h = layer.height
    const horizontal = limits(layer.x, w, handle.x)
    const vertical = limits(layer.y, h, handle.y)
    let crop = layer.crop
    let width, height
    if (cropping) {
        crop = Object.assign({}, layer.crop)
        const left = (handle.x < 0) !== layer.mirror
        width = cropped(w, horizontal, dw, crop, left ? "left" : "right", left ? "right" : "left", picture)
        height = cropped(h, vertical, dh, crop, handle.y < 0 ? "top" : "bottom",
                         handle.y < 0 ? "bottom" : "top", picture)
        // Alt trims the fitted layer. Keep the original source crop across
        // gestures so the renderer can reconstruct its fit at any resolution.
        const basis = layer.crop.beforeFit ?? layer.crop
        if (sameEdges(crop, basis))
            crop = basis
        else
            crop.beforeFit = basis
    } else if (free) {
        width = clamp(w + dw, horizontal.low, horizontal.high)
        height = clamp(h + dh, vertical.low, vertical.high)
    } else {
        const delta = Math.abs(dw / w) >= Math.abs(dh / h) ? dw / w : dh / h
        const scale = clamp(1 + delta, Math.max(horizontal.low / w, vertical.low / h),
                            Math.min(horizontal.high / w, vertical.high / h))
        width = clamp(w * scale, horizontal.low, horizontal.high)
        height = clamp(h * scale, vertical.low, vertical.high)
    }
    // Rotate the center displacement back to output axes to keep the opposite handle fixed.
    const u = handle.x * (width - w) / 2
    const v = handle.y * (height - h) / 2
    const x = layer.x + (w - width) / 2 + c * u - s * v / aspect
    const y = layer.y + (h - height) / 2 + s * u * aspect + c * v
    if (Math.abs(x) > maxPosition + epsilon || Math.abs(y) > maxPosition + epsilon)
        return layer
    return Object.assign({}, layer, {
        x: clamp(x, -maxPosition, maxPosition), y: clamp(y, -maxPosition, maxPosition),
        width, height, crop
    })
}

function rotate(layer, start, point, width, height, snap) {
    const cx = (layer.x + layer.width / 2) * width
    const cy = (layer.y + layer.height / 2) * height
    const angle = p => Math.atan2(p.y - cy, p.x - cx)
    let rotation = layer.rotation + (angle(point) - angle(start)) * 180 / Math.PI
    if (snap)
        rotation = Math.round(rotation / 15) * 15
    return Object.assign({}, layer, {rotation: (rotation + 900) % 360 - 180})
}

function inscribe(rect, aspect) {
    const width = Math.min(rect.width, rect.height * aspect)
    const height = width / aspect
    return {x: rect.x + (rect.width - width) / 2, y: rect.y + (rect.height - height) / 2,
            width, height}
}

function fillFromCrop(layer, picture) {
    // Resolve a visual trim to input pixels when available. Offline, the
    // authored dimensions still describe the focus in canvas fractions.
    const {width, height, crop} = layer.crop.beforeFit && picture.crop ? picture : layer
    const sourceWidth = width / (1 - (crop.left + crop.right))
    const sourceHeight = height / (1 - (crop.top + crop.bottom))
    const size = Math.min(Math.max(width, height),
                          width + 2 * Math.min(crop.left, crop.right) * sourceWidth,
                          height + 2 * Math.min(crop.top, crop.bottom) * sourceHeight)

    // Equal changes on opposite edges preserve the focus even when mirrored.
    // Leave any tightening beyond the crop limits to cover.
    function adjust(start, end, extent, source) {
        const delta = clamp((extent - size) / (2 * source), -Math.min(start, end),
                            maxCrop - Math.max(start, end))
        const a = clamp(start + delta, 0, maxCrop)
        const b = clamp(end + delta, 0, maxCrop)
        return a + b < 1 ? [a, b] : [start, end]
    }
    const [left, right] = adjust(crop.left, crop.right, width, sourceWidth)
    const [top, bottom] = adjust(crop.top, crop.bottom, height, sourceHeight)
    return patch(layer, Object.assign({}, layer, fullCanvas, {crop: {left, right, top, bottom}}))
}

function openFrame(layer, size, aspect, picture) {
    const bounds = inscribe({x: 0, y: 0, width: 1, height: 1}, size.width / size.height / aspect)
    const resolved = layer.crop.beforeFit && picture.crop
    const crop = resolved || layer.crop
    let focus = {
        x: bounds.x + (layer.mirror ? crop.right : crop.left) * bounds.width,
        y: bounds.y + crop.top * bounds.height,
        width: (1 - crop.left - crop.right) * bounds.width,
        height: (1 - crop.top - crop.bottom) * bounds.height
    }
    if (!resolved && layer.fit === "cover")
        focus = inscribe(focus, layer.width / layer.height)
    const authored = inscribe(focus, 1)
    return {bounds, authored, rect: placeFrame(bounds, authored.width, authored.x, authored.y)}
}

function placeFrame(bounds, size, x, y) {
    // Even a tiny authored focus must leave both source edges representable.
    function position(value, start, extent) {
        return start + clamp(value - start, Math.max(0, (1 - maxCrop) * extent - size),
                             Math.min(extent - size, maxCrop * extent))
    }
    return {x: position(x, bounds.x, bounds.width), y: position(y, bounds.y, bounds.height),
            width: size, height: size}
}

function adjustFrame(bounds, rect, handle, dx, dy) {
    if (!handle)
        return placeFrame(bounds, rect.width, rect.x + dx, rect.y + dy)
    const fixedX = rect.x + (handle.x < 0 ? rect.width : 0)
    const fixedY = rect.y + (handle.y < 0 ? rect.height : 0)
    const limit = Math.min(handle.x < 0 ? fixedX - bounds.x : bounds.x + bounds.width - fixedX,
                           handle.y < 0 ? fixedY - bounds.y : bounds.y + bounds.height - fixedY)
    const delta = Math.abs(dx) >= Math.abs(dy) ? dx * handle.x : dy * handle.y
    const size = clamp(rect.width + delta, minimum, limit)
    return placeFrame(bounds, size, fixedX - (handle.x < 0 ? size : 0),
                      fixedY - (handle.y < 0 ? size : 0))
}

function zoomFrame(bounds, rect, factor, x, y) {
    const size = clamp(rect.width * factor, minimum, Math.min(bounds.width, bounds.height))
    return placeFrame(bounds, size, x - (x - rect.x) * size / rect.width,
                      y - (y - rect.y) * size / rect.height)
}

function framePatch(layer, session, rect) {
    const {bounds, authored} = session
    const updated = Object.assign({}, layer, fullCanvas)
    if (!patch(layer, updated) && ["x", "y", "width"].every(k => Math.abs(rect[k] - authored[k]) < epsilon))
        return null
    const start = clamp((rect.x - bounds.x) / bounds.width, 0, maxCrop)
    const end = clamp((bounds.x + bounds.width - rect.x - rect.width) / bounds.width, 0, maxCrop)
    updated.crop = {
        left: layer.mirror ? end : start, right: layer.mirror ? start : end,
        top: clamp((rect.y - bounds.y) / bounds.height, 0, maxCrop),
        bottom: clamp((bounds.y + bounds.height - rect.y - rect.height) / bounds.height, 0, maxCrop)
    }
    return patch(layer, updated)
}
