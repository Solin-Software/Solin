import QtQml
import "../shell"

// An unsaved arrangement. Moving a group takes its sections along.
SidebarLayout {
    id: draft

    function place(key: string, parent: string, before: string) {
        const named = token => token.split("/").pop()
        const order = tokens.filter(token => named(token) !== key)
        const index = before ? order.findIndex(token => named(token) === before) : -1
        order.splice(index < 0 ? order.length : index, 0, parent ? parent + "/" + key : key)
        saved = order
    }

    // One visual step. At the edge of a group, a section enters or leaves it.
    function step(index: int, delta: int) {
        const { key, parent, group } = entries[index]
        const inside = owner => entries.filter(entry => entry.parent === owner)
        const peers = inside(parent)
        const at = peers.findIndex(entry => entry.key === key)
        const neighbor = peers[at + delta]
        if (neighbor?.group && !group) {
            place(key, neighbor.key, delta > 0 ? inside(neighbor.key)[0]?.key ?? "" : "")
        } else if (neighbor) {
            place(key, parent, delta < 0 ? neighbor.key : peers[at + 2]?.key ?? "")
        } else if (parent) {
            const roots = inside("")
            place(key, "", delta < 0 ? parent : roots[roots.findIndex(entry => entry.key === parent) + 1]?.key ?? "")
        }
    }

    function canStep(index: int, delta: int): bool {
        const entry = entries[index]
        return !!entry && (!!entry.parent
            || (delta < 0 ? index > 0 : index + entry.count < entries.length - 1))
    }

    // Resolves a pointer, measured in rows, to a gap and the group that owns it.
    function destination(source: int, position: real): var {
        const moving = entries[source]
        const index = Math.max(0, Math.min(entries.length - 1, Math.floor(position)))
        const hit = entries[index]
        const depth = position - index
        let gap = index + (depth >= 0.5 ? 1 : 0)
        let parent = ""
        if (moving.group) {
            const first = index - hit.offset
            const size = 1 + entries[first].count
            gap = position < first + size / 2 ? first : first + size
        } else if (hit.group) {
            if (depth >= 0.5 && (hit.count || depth < 0.75))
                parent = hit.key
        } else if (!hit.last || depth < 0.75) {
            // The lower edge of a group leads back to the menu, even at the end of the list.
            parent = hit.parent
        }
        const span = 1 + moving.count
        const landing = gap >= source + span ? gap - span : gap
        const next = entries[gap === source ? gap + span : gap]
        return {
            index: landing,
            key: moving.key,
            parent,
            before: next?.parent === parent ? next.key : "",
            changed: landing !== source || parent !== moving.parent
        }
    }
}
