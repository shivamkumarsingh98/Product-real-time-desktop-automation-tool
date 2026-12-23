"""Top-level PyInstaller entrypoint so deskpilot_win package relative imports work when frozen."""

import traceback

from deskpilot_win.deskpilot_cli import main

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nDeskPilot stopped.")
        raise SystemExit(0)
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        try:
            input("\nDeskPilot encountered an error. Press Enter to close...")
        except EOFError:
            pass
        raise SystemExit(1)
