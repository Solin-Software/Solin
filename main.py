"""Standalone entry point for the desktop and its supervised workers."""

import sys

if __name__ == "__main__":
    if sys.platform == "win32":
        import msvcrt
        import os

        # Nuitka attaches with _O_U8TEXT. _O_BINARY alone leaves the UCRT
        # Unicode flag set, so odd-sized Qt/libobs byte writes can fail fast.
        # Reset the text mode only on terminals, never on binary worker pipes.
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and stream.isatty():
                msvcrt.setmode(stream.fileno(), os.O_TEXT)

    from solin.bootstrap import main

    raise SystemExit(main())
