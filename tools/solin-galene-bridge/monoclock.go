package main

// monoNow returns libobs' os_gettime_ns(): the clock that stamps the program
// audio Solin writes to `publish`. The echo reference sent by `receive` is
// stamped with it too, so the two line up without any calibration.
func monoNow() int64 { return monoClockNs() }
