.pragma library
.import QtQml 2.15 as Qml

// A wall-clock value never needs a date, time zone or daylight-saving conversion.
function valid(value) {
    return typeof value === "string" && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value)
}

function digits(number) {
    return String(number).padStart(2, "0")
}

function encode(hour, minute) {
    return digits(hour) + ":" + digits(minute)
}

function usesPeriod(locale) {
    return /ap/i.test(locale.timeFormat(Qml.Locale.ShortFormat))
}

function hourNumber(hour, twelveHour) {
    return twelveHour ? hour % 12 || 12 : hour
}

function withPeriod(hour, pm) {
    return hour % 12 + (pm ? 12 : 0)
}

function display(value, locale, twelveHour) {
    if (!twelveHour)
        return value
    const hour = Number(value.slice(0, 2))
    const clock = hourNumber(hour, true) + value.slice(2)
    const period = hour < 12 ? locale.amText : locale.pmText
    const periodFirst = /^\W*ap/i.test(locale.timeFormat(Qml.Locale.ShortFormat))
    return periodFirst ? period + " " + clock : clock + " " + period
}
