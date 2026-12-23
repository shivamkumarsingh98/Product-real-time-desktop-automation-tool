"""Top-level PyInstaller entrypoint so deskpilot_win package relative imports work when frozen."""

from deskpilot_win.deskpilot_cli import main

if __name__ == "__main__":
    raise SystemExit(main())
