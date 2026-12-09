package main

import "golang.org/x/sys/unix"

// libobs' os_gettime_ns() on this OS: mach_absolute_time() in ns, which is CLOCK_UPTIME_RAW.
func monoClockNs() int64 {
	var ts unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_UPTIME_RAW, &ts); err != nil {
		return 0
	}
	return ts.Nano()
}
