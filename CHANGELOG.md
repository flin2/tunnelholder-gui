## 0.1.2 — 2026-12-19

- On macOS, run `th-gui --install-app` to launch TunnelHolder from Spotlight or Finder. Closing the window hides the Dock icon while the menu bar stays available. Minimizing keeps the icon visible.
- Check PyPI for GUI and bundled CLI updates from **Menu** > **Check for Updates...**. Standard uv and pipx installations can update and restart from the dialog. To upgrade from 0.1.1, quit the GUI and use your original tool manager.
- Update older SSH and Lima holders after reviewing the installed and target versions. TunnelHolder checks the result and waits for fresh status before enabling conflicting actions.
- Keep the **Th** icon for idle tunnels and unreachable holders. Distinct icons flag degraded tunnels, version mismatches and failed status checks.
- Enlarge the window and macOS menus, clear selection when switching sidebar tabs and add scalable screenshots to the guides.

## 0.1.1 — 2026-12-19

- Install the Qt libraries needed to run the test suite on GitHub's Ubuntu runners. The desktop app is unchanged from 0.1.0.
- Update the installation guides for the first PyPI release.

## 0.1.0 — 2026-12-19

- Add a desktop window to manage tunnels, Lima holders, shared SSH connections, and keys. The menu bar or tray also lets you toggle supported tunnels and start or stop Lima holders.
- Add a desktop application icon with a navy "Th" and a violet dot.
- Switch between grouped tunnels and a flat list. Use the information icon to view row details or check an unavailable holder without logging in.
- Confirm tunnel disconnects, including from the menu bar or tray, and shared SSH connection closures. **Keep connected** is the default, including when retrying in a terminal.
- Run the macOS menu bar in a separate helper so it stays available in full-screen Spaces. **Show in Dock** adds an optional Dock icon.
- Ignore outdated menu selections after a status timeout or target change. Restore the window if the macOS menu helper stops responding and cannot recover.
- Send interactive actions and retries to a terminal, and show drop and holder reachability notifications when the desktop supports them.
- Clear earlier action failures and their retries on the next accepted action, manual refresh or manual configuration check.
- Add an **Open TunnelHolder** action to Linux notifications when the desktop and `notify-send` support it.
- Click the configuration filename to see and copy its full path, open or create the file, and validate it.
- Add a Diagnose view with copyable advice and an in-memory activity log.
- Add `th-gui --check` for setup checks and installation guides for macOS and Linux.
