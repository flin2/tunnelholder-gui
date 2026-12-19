# Security

Use TunnelHolder GUI only with accounts, systems, and networks that you are authorized to use. The [TunnelHolder safety rules](https://github.com/flin2/tunnelholder/blob/main/SECURITY.md#safety-rules) apply to CLI operations started from the GUI.

## Safety rules

- The GUI itself opens no network listener. It runs the TunnelHolder CLI as your user in the GUI's Python environment. Automatic status checks can contact hosts over SSH. Review the selected configuration's targets before starting the GUI or saving changes.
- **Check for Updates** requests public package metadata from PyPI for `tunnelholder-gui` and `tunnelholder`. The requests contain no holder names or configuration. **Update and Restart** explicitly authorizes the detected uv or pipx installer to upgrade the GUI environment and its dependencies using the configured package sources. The checker never executes commands from release metadata. **Update** on a holder runs the bundled CLI after confirmation and can install software on that machine.
- Interactive handoffs launch a terminal, using `osascript` on macOS. **SSH in terminal** runs the system `ssh` in that terminal.
- The GUI never asks for, stores, or forwards passwords, key passphrases, or MFA codes. Background CLI calls have closed input and SSH askpass disabled. Enter interactive prompts in the terminal, and enter VPN credentials in the sign-in window provided by TunnelHolder's login helper when it opens.
- **Open configuration** asks the desktop to open the selected file in its associated application. **Create configuration** asks the CLI to write the starter file and immediately triggers status checks, including an SSH attempt to `office-vm`. To [edit the sample targets first](docs/install.md#start-and-configure), quit the GUI and create the file with the CLI.
- Opening an HTTP or HTTPS link in **Log** hands it to your desktop. Review links and suggested commands before opening or using them.
- The GUI saves Qt preferences for the poll interval, terminal, notifications and Dock icon. The activity log stays in memory. On macOS, `th-gui --install-app` creates a launcher in your Applications folder. Actions can change files, processes or routes through TunnelHolder, subject to its safety rules.
- Notification details are limited to tunnel and holder names, their new state, and a count when there are more changes than fit.

## Report a vulnerability

Use [private vulnerability reporting](https://github.com/flin2/tunnelholder-gui/security/advisories/new). Include the GUI version from `th-gui --version`, the affected platform, and steps to reproduce. Remove credentials, cookies, private keys, and identifying configuration details from any example or diagnostic output you include.
