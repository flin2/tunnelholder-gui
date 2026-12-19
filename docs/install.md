# Install and use TunnelHolder GUI

TunnelHolder GUI is a desktop companion for the TunnelHolder CLI. Use it on the Mac or Linux desktop where you sign in to VPNs and start SSH sessions.

## Install and check

Use macOS 13 or newer, or a Linux desktop with glibc 2.35 or newer, on x86-64 or ARM64. The supported Python versions are 3.11 through 3.13. Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then open a new terminal so your shell picks up any PATH changes.

On your Mac or Linux desktop, run the following in a terminal. Expect uv to install `th-gui` in an isolated tool environment and the check to print a setup report.

```sh
uv tool install tunnelholder-gui
th-gui --check
```

If uv needs help choosing a supported Python, run the install command with `--python 3.13`. If your shell cannot find `th-gui`, run `uv tool update-shell`, then open a new terminal and retry the check. [uv tool guide](https://docs.astral.sh/uv/guides/tools/)

If you already use [pipx](https://pipx.pypa.io/stable/reference/cli.html), use it with a supported Python on either platform. In a terminal on your desktop, run the following. Expect pipx to install `th-gui` in an isolated environment. If your shell cannot find `th-gui`, run `pipx ensurepath`, then open a new terminal and retry the check.

```sh
pipx install tunnelholder-gui
th-gui --check
```

The install includes the matching TunnelHolder CLI in the GUI's tool environment. On macOS it also brings in the WebKit binding for TunnelHolder's GlobalProtect sign-in window through the `macos` extra. Use the separate [TunnelHolder CLI setup](https://github.com/flin2/tunnelholder/blob/main/README.md#install-on-your-client) to get a `th` command on your PATH for holder setup and other CLI tasks. The GUI and its terminal retries use the CLI from the GUI's environment. Both installations read the same configuration when launched with the same environment.

## Read the setup report

`th-gui --check` reports the Qt and PySide6 versions, Qt platform plugin, tray and notification availability, chosen terminal, CLI version, and configuration path. Exit status 1 means Qt could not start or the bundled CLI could not be started or identified as a supported version. Use the report to identify the problem before starting the GUI.

- **Linux Qt startup failure.** If Qt reports that the `xcb` platform plugin could not load, use your distribution's package manager to install the missing Qt X11 runtime libraries. On Debian 13, one common requirement is `libxcb-cursor0`. The libraries you need depend on the active platform plugin. [Qt Linux platform requirements](https://doc.qt.io/qt-6/linux-requirements.html), [Debian package](https://packages.debian.org/trixie/libxcb-cursor0)
- **TunnelHolder missing or unsupported.** Upgrade or reinstall the GUI with the same tool manager, then check again.
- **System tray unavailable.** The GUI runs as a window only, and closing the window quits. With notifications enabled, status changes can draw attention to the window and highlight a row. On GNOME, you can enable the AppIndicator extension in Extensions if it is installed, then restart the GUI to check for a tray icon. The extension is available from [Debian](https://packages.debian.org/trixie/gnome-shell-extension-appindicator) and [Fedora](https://packages.fedoraproject.org/pkgs/gnome-shell-extension-appindicator/gnome-shell-extension-appindicator/). [Qt system tray support](https://doc.qt.io/qt-6/qsystemtrayicon.html)
- **Terminal unavailable.** You can still use the window. Set up the [terminal handoff](#set-up-terminal-handoff) for interactive actions.
- **Configuration missing.** On a first launch, this is expected. If the path is unexpected or the lookup itself reports an error, check the selected path and its permissions. The configuration lookup is separate from the Qt and CLI version checks. [Configuration paths](https://github.com/flin2/tunnelholder/blob/main/docs/configuration.md)

## Start and configure

If the setup report shows an existing configuration, review its holders and SSH aliases before starting the GUI. The GUI automatically runs CLI status checks that can contact the configured hosts.

Once the check passes, run the following in a terminal on your Mac or Linux desktop. Expect the TunnelHolder window to open.

```sh
th-gui
```

The [application icon](app-icon.png) shows a navy "Th" with a violet dot.

On macOS, run `th-gui --install-app` once to create `~/Applications/TunnelHolder.app`. Search for **TunnelHolder** in Spotlight or open the app in Finder. The launcher uses the installed GUI environment. If you change Python versions or move that environment, move the old app to the Trash and run the command again. Spotlight launches without your shell startup files, so use the terminal if you depend on shell-specific environment variables.

The menu bar or tray shows **Th** during normal use. Tunnels can be disconnected and holders can be unreachable. Open the menu to see individual states. A triangle means a tunnel is degraded, an octagon means a holder version mismatch, and a square with an exclamation mark means the status check failed. A small clock marks an action in progress.

On macOS, TunnelHolder starts in the menu bar by default. A separate helper keeps the menu available over full-screen apps in both Dock modes.

- To add a Dock icon, choose **Menu** > **Settings...**, select **Show in Dock** and click **Apply**. Closing the window hides the Dock icon and keeps TunnelHolder running in the menu bar. Choose **Open TunnelHolder** there or reopen the app from Spotlight to restore the window and Dock icon. Minimizing keeps the icon visible.
- While the menu is open, the window continues refreshing. If a target changes or status becomes unavailable, TunnelHolder ignores the outdated action. Reopen the menu to see the latest status before trying again.
- If the helper repeatedly fails, TunnelHolder restores the window and switches to window-only mode for the session. Your saved Dock preference stays the same.

On Linux, look in the system tray if your desktop provides one. With a tray or menu-bar icon, closing the window hides it. Choose **Open TunnelHolder** from the icon to bring it back or **Quit** to exit.

If an action is running when you quit, **Keep running** leaves it alone. Choose **Cancel it and quit** to request cancellation and wait for cleanup.

**Before creating a configuration**, check whether the sample targets are appropriate. As soon as the GUI creates the starter file, the CLI checks the Lima holder `vm` (instance `th-vm`) and attempts SSH to `office-vm`. If you already use that SSH alias, the check can reach the machine it names.

To avoid contacting the sample targets, choose **Menu** > **Quit** first. In a terminal with the same configuration path selected, run `th config init` using the separately installed matching CLI. Edit the starter file to replace or remove the sample holders and aliases before restarting the GUI.

Click the filename at the bottom of the window, such as `config.toml`. The popup shows the path on one line, using `~` for your home directory. Choose **Copy path** to copy the absolute path.

- Choose **Open configuration** to open an existing file with its associated application. If that fails, use **Copy path** to find the file in your text editor.
- If the file is missing and both sample targets are appropriate, choose **Create configuration** to create a starter file at that path.

Follow the [Mac setup with a Lima holder](https://github.com/flin2/tunnelholder/blob/main/docs/quick-start.md), the [Linux workstation setup](https://github.com/flin2/tunnelholder/blob/main/docs/holders.md#linux-workstation-as-its-own-holder), or the [existing Linux holder setup](https://github.com/flin2/tunnelholder/blob/main/docs/holders.md#existing-linux-holder). Those steps use the separately installed `th`. Keep passwords, cookies, and MFA secrets out of the configuration. [Configuration fields](https://github.com/flin2/tunnelholder/blob/main/docs/configuration.md)

The GUI checks and reloads the file when it sees a save. A save clears earlier **Diagnose** reports and pauses new actions and diagnostic checks until fresh status arrives. You can still cancel an action in progress. To validate an existing file manually, click its filename and choose **Check configuration**. If a check fails, correct the reported problems in the editor and save again.

If you move the file, click **Refresh** and reopen the popup to see the current path and available actions. To resume monitoring the original file, restore it to its original path and click **Refresh**.

## Manage tunnels and connections

In **Tunnels**, use the **Holder** / **List** switch to change views. In the [grouped view](tunnels.svg), click the arrow by a holder to collapse or expand its group. The [list view](tunnels-list.svg) shows the holder beside each tunnel name. The selection bar follows the row when you open its details or use a control. Switching sidebar tabs clears the selection. On macOS the menu bar shows the same status symbols to the left of holder and tunnel names. A circled check means running or up, and a circled minus means stopped or down.

Tunnel controls follow the kind reported by the CLI. AnyConnect and GlobalProtect offer **Connect**, **Disconnect**, and **Reconnect** according to their current state and holder availability. Tailscale has connect and disconnect controls on Lima. Manage Tailscale directly on SSH and local holders. OpenVPN and other kinds outside GUI control are read-only. Stop a running tunnel before changing its kind under the same name, because the CLI reports the newly configured kind even if the old process still runs. [Tunnel commands](https://github.com/flin2/tunnelholder/blob/main/docs/tunnels.md)

When you choose **Disconnect** in the window or toggle off a tunnel in the menu bar or tray, check the tunnel and holder shown in the prompt. Choose **Disconnect** to proceed. **Keep connected** is the default.

In **Connections**, select **Open** to start a shared SSH connection. You may see the informational message "No shared connection configured." If you expected sharing, check your [SSH settings](https://github.com/flin2/tunnelholder/blob/main/docs/ssh.md).

To close a shared SSH connection, select **Close**, check the alias in the prompt and choose **Close connection**. Pressing Enter on the default **Keep connected** leaves it open.

Look just to the left of the status icons for the information column. Select an information icon to see details such as the tunnel type or SSH destination. For an unavailable holder, the icon runs a check without logging in and shows why the holder is unavailable.

If a holder or route is unavailable, open **Diagnose** and select **Run checks**. You can also run diagnostics on first launch without a configuration file. Select **Skip logins** first if you want to skip the login checks. Any suggested commands can be copied for review and the GUI never runs them for you. Use **Log** to see recent command output. [TunnelHolder troubleshooting](https://github.com/flin2/tunnelholder/blob/main/docs/troubleshooting.md)

## Notifications

- **Enable notifications** is on by default in **Menu** > **Settings...**. Alerts tell you when a tunnel goes from up to degraded or down, or a holder goes from running to unreachable.
- On Linux, choose **Open TunnelHolder** in an alert to show its first affected row. The action requires support from both `notify-send` and your desktop. On XFCE, clicking the message body can dismiss the alert without opening the window.
- Linux alerts without an action are informational only. Choose **Open TunnelHolder** from the tray menu to open the window.
- On macOS, clicking an alert opens the first affected row in the latest alert if the desktop reports the click.
- Saving the configuration or removing a row clears its link. Without a tray, the GUI highlights the row and requests attention for the window.
- The first status update after a save is silent. The GUI normally suppresses alerts for drops caused by its own commands. If you save during a command, even to edit a comment, later drops can trigger alerts because the same holder name could now refer to a different host.

## Set up terminal handoff

Use **Run in terminal** when an action fails because it needs a prompt, for example from `sudo` or SSH. The retry uses the same configuration and target, with terminal prompts enabled. Use **SSH in terminal** on a connection to start an interactive SSH session, and **Unlock in terminal** on a key to enter its passphrase. Enter those prompts in the terminal. VPN providers can open a separate sign-in window through TunnelHolder's own login helper. Enter VPN credentials there when prompted. The TunnelHolder GUI never asks for them.

The same confirmation appears when you retry **Disconnect** or **Close** with **Run in terminal**. Previous action failures and their retries clear when the GUI accepts another action or when you choose **Refresh** or **Check configuration**. Other diagnostics stay available. Routine status updates keep the failure visible and retain the retry while the action is still available.

- **macOS.** In **Menu** > **Settings...**, select **Terminal** or **iTerm2** under **Terminal**, then click **Apply**. Use Terminal if iTerm2 is unavailable.
- **Linux.** In **Menu** > **Settings...**, choose **Automatic** or a named terminal such as **gnome-terminal** or **ptyxis**, then click **Apply**. Automatic uses the first supported executable it finds on PATH. If a terminal opens without running the command, select a named terminal directly. The Debian `x-terminal-emulator` alternative must pass the program and its arguments separately after `-e`. [Debian terminal policy](https://www.debian.org/doc/debian-policy/ch-customized-programs.html#packages-providing-a-terminal-emulator)
- **Linux custom terminal.** Select **Custom** and enter a launcher followed by its argument-list flag in **Command prefix**, for example `gnome-terminal --` or `konsole -e`. Use an executable on PATH or its absolute path, with quotes around a path that contains spaces. The launcher must accept the program and each argument separately, since the GUI appends them to the prefix. Click **Apply**.
- **No terminal launcher.** When the GUI offers the command text, use **Copy** and review it before running it in a terminal you open yourself. If your Linux desktop has no terminal, install an argument-list terminal such as GNOME Terminal or Ptyxis with your distribution's package manager.

**Apply** immediately updates the terminal choice, poll interval, and notification preference. It saves per-user Qt settings under `tunnelholder/tunnelholder-gui.conf` in `XDG_CONFIG_HOME` or `$HOME/.config` on Linux, and in your user's `Library/Preferences` on macOS. If the dialog reports that saving failed, the changes apply for the session. [Qt settings locations](https://doc.qt.io/qt-6/qsettings.html)

## Upgrade or uninstall

If you have 0.1.1, start with the [manual upgrade](#manual-upgrade). The update dialog is available from 0.1.2.

Choose **Menu** > **Check for Updates...** to compare the installed GUI and its bundled CLI with stable releases on PyPI. The check filters by Python version and the CLI series the current GUI supports. It runs only when you open the dialog. When a newer version is available for a supported uv or pipx installation, click **Update and Restart**. Finish any running actions first. TunnelHolder closes the window and menu, upgrades its tool environment using the original installer, verifies the versions and setup, then reopens. The standalone CLI, remote holders and established tunnels are left alone.

If the installer fails, TunnelHolder tries to reopen and explain the failure. If it cannot restart, run `th-gui --check` in a terminal and reinstall with the original package manager if needed. Settings and configuration are stored separately.

### Manual upgrade

Choose **Show Command** to reveal the command, then **Copy command**. If the GUI cannot identify its installer, select the tool you used. For pinned or custom installations, review the original installation options before upgrading.

Choose **Menu** > **Quit** before upgrading or uninstalling. Use the same tool manager you used to install the GUI. Upgrade with uv by running the following in a terminal on your desktop. Expect uv to update the GUI and the check to report the resulting setup.

```sh
uv tool upgrade tunnelholder-gui
th-gui --check
```

If you installed with pipx, run the following in a terminal on your desktop. Expect pipx to update the GUI and the check to report the resulting setup.

```sh
pipx upgrade tunnelholder-gui
th-gui --check
```

### Update shared holders

Update every client that uses the holder first. If you installed a standalone CLI separately, run `uv tool upgrade tunnelholder` or `pipx upgrade tunnelholder` and check `th --version`. Compare it with the bundled CLI shown by `th-gui --check`. An older client can reinstall its own version on a shared holder.

In **Holders**, an older SSH or Lima holder with a version mismatch shows **Update** beside the current and target versions. For an older holder that still works, click **ⓘ** to find **Update**. Review the target and confirm. The GUI runs `th holder update NAME` using its bundled CLI. Lima provisioning can also change guest dependencies and Tailscale. The SSH holder executable is separate from any standalone CLI installed on that machine.

After the command, the GUI checks that the holder reports the target version and a running state. Check **Log** for failures. If verification fails, refresh and check the holder's connectivity. The GUI only offers updates for recognized older versions. For a local holder, update the local installation. For a stopped or unreachable holder, restore connectivity first.

Run the standalone CLI in a terminal, substituting your holder name for `office`. Expect the update to report the installed version and the status to show the matching version and interface.

```sh
th holder update office
th holder status office
```

### Uninstall

On macOS, if you used `th-gui --install-app`, quit TunnelHolder and move `~/Applications/TunnelHolder.app` to the Trash. The tool manager does not remove this launcher.

Uninstall the GUI with your original tool manager to remove the `th-gui` executable and its tool environment. Your GUI settings and TunnelHolder configuration and state are retained. Use the separate [TunnelHolder removal guide](https://github.com/flin2/tunnelholder/blob/main/docs/quick-start.md#upgrade-or-remove) if you also want to remove its configuration, aliases, or holders.

With uv, run this in your terminal. Expect uv to remove the GUI.

```sh
uv tool uninstall tunnelholder-gui
```

With pipx, run this in your terminal. Expect pipx to remove the GUI.

```sh
pipx uninstall tunnelholder-gui
```
