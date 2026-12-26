import QtQml

// Combines the sections of the app with the order saved by the user. Only the menu follows it,
// since the position of a section in the list also identifies its page.
QtObject {
    id: layout
    required property list<Section> sections
    // Keys in menu order. A section inside a group is written as "group/section".
    property list<string> saved

    // Groups come before their sections. Includes the groups that were left empty.
    readonly property var entries: arrange(saved)
    readonly property list<string> tokens: write(entries)
    readonly property bool customized: tokens.join(" ") !== write(arrange([])).join(" ")
    readonly property list<QtObject> rows: entries.filter(entry => !entry.group || entry.count).map(entry => entry.item)
    readonly property Section first: entries.find(entry => !entry.group)?.item ?? null
    readonly property var owners: new Map(entries.filter(entry => entry.parent).map(entry => [entry.key, entry.owner]))

    function groupOf(section: Section): SectionGroup {
        return owners.get(section?.key) ?? null
    }

    function members(group: SectionGroup): list<Section> {
        return entries.filter(entry => entry.owner === group).map(entry => entry.item)
    }

    function write(entries: var): list<string> {
        return entries.map(entry => entry.parent ? entry.parent + "/" + entry.key : entry.key)
    }

    function arrange(order: list<string>): var {
        const known = new Map()
        const contents = new Map([["", []]])
        for (const section of sections) {
            if (section.bottom)
                continue
            const group = section.defaultGroup
            if (group && !known.has(group.key)) {
                known.set(group.key, { item: group, parent: "" })
                contents.set(group.key, [])
            }
            known.set(section.key, { item: section, parent: group?.key ?? "" })
        }

        const placed = new Set()
        for (const token of order) {
            const [key, parent] = token.split("/").reverse()
            if (!known.has(key) || placed.has(key))
                continue
            // A section stays in the menu when its group no longer exists.
            contents.get(!contents.has(key) && contents.has(parent) ? parent : "").push(key)
            placed.add(key)
        }
        // A section that was never placed follows its nearest default neighbor.
        const earlier = []
        for (const [key, { parent }] of known) {
            if (!placed.has(key)) {
                const peers = contents.get(parent)
                const neighbor = earlier.find(other => peers.includes(other))
                peers.splice(neighbor ? peers.indexOf(neighbor) + 1 : 0, 0, key)
            }
            earlier.unshift(key)
        }

        const result = []
        const add = (key, parent, offset, last) => result.push({
            key, parent, offset, last,
            item: known.get(key).item,
            owner: known.get(parent)?.item ?? null,
            group: contents.has(key),
            count: contents.get(key)?.length ?? 0
        })
        for (const key of contents.get("")) {
            add(key, "", 0, false)
            const inside = contents.get(key) ?? []
            inside.forEach((child, index) => add(child, key, index + 1, index === inside.length - 1))
        }
        return result
    }
}
