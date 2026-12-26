import QtQml

QtObject {
    property string query
    readonly property list<string> terms: normalize(query).split(/\s+/).filter(Boolean)
    readonly property bool active: terms.length > 0

    function normalize(value: string): string {
        return value.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").trim()
    }

    function matches(text: string): bool {
        const normalized = normalize(text)
        return terms.every(term => normalized.includes(term))
    }
}
