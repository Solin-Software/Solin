import "../design"

SectionBand {
    function collect(bounds: var, key: string, rowY: real) {
        const top = rowY + y
        const bottom = top + height
        const group = bounds.get(key)
        if (!group) {
            bounds.set(key, { key, level, tone, x, width, top, bottom, first, last })
        } else {
            group.top = Math.min(group.top, top)
            group.bottom = Math.max(group.bottom, bottom)
            group.first = group.first || first
            group.last = group.last || last
        }
    }
}
