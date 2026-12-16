package main

import "golang.org/x/sys/unix"

// libobs' os_gettime_ns() on this OS: clock_gettime(CLOCK_MONOTONIC).
func monoClockNs() int64 {
	var ts unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts); err != nil {
		return 0
	}
	return ts.Nano()
}
