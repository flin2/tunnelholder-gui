# TunnelHolder GUI

Manage [TunnelHolder](https://github.com/flin2/tunnelholder/blob/main/README.md) VPN tunnels and shared SSH connections on macOS and Linux. Check tunnel status from the menu bar or system tray. Open the window to reconnect a VPN, start or stop a Lima VM, manage SSH keys or run diagnostics.

![TunnelHolder showing two active tunnels and one degraded tunnel, grouped by holder](https://raw.githubusercontent.com/flin2/tunnelholder-gui/main/docs/tunnels.svg)

A **holder** is the machine that runs a tunnel. Here, `campus` is degraded on `vm` and up on `office`. You can reconnect just the `vm` tunnel. [View the same tunnels as a list (dark mode)](https://github.com/flin2/tunnelholder-gui/blob/main/docs/tunnels-list.svg).

## Install and check

**The GUI install includes TunnelHolder.** uv installs a compatible command-line interface (CLI) in the GUI's own environment.

Use Python 3.11 through 3.13 and [uv](https://docs.astral.sh/uv/getting-started/installation/). Run these commands in a terminal. Expect a setup report showing the Qt platform, TunnelHolder version and configuration path.

```sh
uv tool install tunnelholder-gui
th-gui --check
```

The setup check runs without contacting holders. If it fails, see [Troubleshooting](https://github.com/flin2/tunnelholder-gui/blob/main/docs/install.md#read-the-setup-report).

## Install the standalone `th` command (optional)

To use `th` in your shell for holder setup, SSH aliases or namespaces, install it separately. Run these commands in a terminal and expect `th --version` to print the installed version.

```sh
uv tool install tunnelholder
th --version
```

Follow the [Mac setup with Lima](https://github.com/flin2/tunnelholder/blob/main/docs/quick-start.md) or [Linux holder setup](https://github.com/flin2/tunnelholder/blob/main/docs/holders.md#linux-workstation-as-its-own-holder). The GUI and `th` use the same configuration by default.

## Open the GUI

[Review your configuration](https://github.com/flin2/tunnelholder-gui/blob/main/docs/install.md#start-and-configure) before launch because automatic status checks can contact hosts over SSH. Run `th-gui` in a terminal to open the window.

On macOS, run `th-gui --install-app` once to add **TunnelHolder** to `~/Applications`. You can then open it from Spotlight or Finder.

The GUI never asks for passwords. Respond to SSH and `sudo` prompts in the terminal and sign in to your VPN in the provider's window.

## Updating TunnelHolder

**Upgrading from 0.1.1?** Quit the GUI and run `uv tool upgrade tunnelholder-gui` or `pipx upgrade tunnelholder-gui` in a terminal, using the tool you installed it with.

1. From 0.1.2 onward, choose **Menu → Check for Updates...** to compare the installed GUI and bundled CLI with PyPI. Choose **Update and Restart** when available. For a manual upgrade, choose **Show Command**, copy the command, quit the GUI and run it in a terminal.
2. If you installed the standalone CLI, run `uv tool upgrade tunnelholder` and `th --version`. Update every client that uses a shared holder before updating that holder.
3. Reopen **Holders**. Click **Update** beside an older, incompatible holder. For an older compatible holder, open its **ⓘ** menu. Review the versions and confirm. The GUI refreshes and verifies the result.

With the standalone CLI, use `th holder update NAME` followed by `th holder status NAME`. Replace `NAME` with the holder name. See [upgrade instructions and troubleshooting](https://github.com/flin2/tunnelholder-gui/blob/main/docs/install.md#upgrade-or-uninstall) for pipx and other setups.

[Installation and usage guide](https://github.com/flin2/tunnelholder-gui/blob/main/docs/install.md) · [Security and vulnerability reporting](https://github.com/flin2/tunnelholder-gui/blob/main/SECURITY.md)
