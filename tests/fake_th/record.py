"""Record the sibling CLI in a short test home with its test stand-ins."""

import argparse
import json
import os
import pwd
import re
import shlex
import shutil
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from .script import validate_recording
else:
    from script import validate_recording

_LIMA = '[holder.vm]\nkind = "lima"\n'
_OFFICE = '[holder.office]\nkind = "ssh"\nssh = "alice@office"\n'
_LAB = '[holder.lab]\nkind = "ssh"\nssh = "alice@lab"\n'
_VPN = """[tunnel.campus]
kind = "anyconnect"
server = "vpn.example.edu"
interface = "camp0"
"""
_DEFAULT_VM = 'default_holder = "vm"\n'
_TAILSCALE = '[tunnel.lab]\nkind = "tailscale"\n'
_MASTER = '[destination.cluster]\nhost = "cluster.example.edu"\nmaster = true\n'
_ACTION_VPN = _VPN + 'extra_hosts = ["192.0.2.8"]\n'
_VPN_LOGIN = "HOST=vpn.example.edu\nCOOKIE=fixture\nFINGERPRINT=pin-sha256:abc\n"
_KEY = """
[destination.cluster]
host = "cluster.example.edu"
user = "alice"
key = "alice"

[key.alice]
file = "~/.ssh/alice"

[ssh]
identity_agent = "{HOME}/agent.sock"
"""
_VPN_DESTINATION = """
[destination.cluster]
host = "127.0.0.1"
port = {port}
tunnel = "campus"
routes = [{holder}]
master = true
"""
_ABSOLUTE_PATH = re.compile(r"/(?:home|Users|tmp|var|private)/")


class TestHome:
    def __init__(self, home, real_ssh, configuration, config_override):
        from standins.driver import State, install
        from tunnelholder import paths

        socket_path = home / ".ssh/tunnelholder/cm/000000000000"
        if paths.control_socket_bytes(socket_path) > paths.SOCKET_PATH_MAX:
            raise ValueError(
                "TUNNELHOLDER_TEST_BASE is too long for the SSH socket limit"
            )
        self.home = home
        self.state = State(home)
        (home / ".tunnelholder-test-home").touch()
        (home / "run").mkdir(mode=0o700)
        (home / "tmp").mkdir()
        self.state.initialize(real_ssh)
        install(home)

        # Match the sibling's tests/conftest.py th_env, including its clean PATH.
        self.env = {
            "HOME": str(home),
            "PATH": f"{home / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
            "TMPDIR": str(home / "tmp"),
            "LC_ALL": "C",
            "PYTHONDONTWRITEBYTECODE": "1",
            "XDG_CACHE_HOME": str(home / ".cache"),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_CONFIG_DIRS": str(home / ".config-shared"),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_DATA_DIRS": str(home / ".local/share-shared"),
            "XDG_STATE_HOME": str(home / ".local/state"),
            "XDG_RUNTIME_DIR": str(home / "run"),
            "TUNNELHOLDER_TEST": "1",
            "TUNNELHOLDER_TEST_WAIT": "2",
        }
        self.overrides = {}
        if config_override is not None:
            self.overrides["TUNNELHOLDER_CONFIG"] = str(home / config_override)
        if configuration is not None:
            path = paths.config_path({**self.env, **self.overrides})
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                configuration.replace("{HOME}", str(home)), encoding="utf-8"
            )
        self.calls = []

    def _normalize(self, text, *, wire_json=False):
        paths = {
            str(self.home): "{HOME}",
            str(self.home.resolve()): "{HOME}",
            sys.executable: "{PYTHON}",
            str(Path(sys.executable).resolve()): "{PYTHON}",
        }
        for path in sorted(paths, key=len, reverse=True):
            encoded = json.dumps(path)[1:-1] if wire_json else path
            text = text.replace(encoded, paths[path])
        return text

    def _run(self, argv, overrides):
        return subprocess.run(
            [sys.executable, "-m", "tunnelholder", *argv],
            env={**self.env, **overrides},
            cwd=self.home,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )

    def capture(self, *argv, **overrides):
        env = {**self.overrides, **overrides}
        result = self._run(argv, env)
        stderr = result.stderr.decode("utf-8", errors="surrogateescape")
        lines = stderr.removesuffix("\n").split("\n") if stderr else []
        call = {
            "argv": [self._normalize(arg) for arg in argv],
            "env": {key: self._normalize(value) for key, value in env.items()},
            "exit": result.returncode,
            "stdout": self._normalize(
                result.stdout.decode("utf-8", errors="surrogateescape"),
                wire_json="--json" in argv,
            ),
            "stderr": [self._normalize(line) for line in lines],
        }
        self.calls.append(call)
        return call

    def setup(self, *argv):
        result = self._run(argv, self.overrides)
        if result.returncode:
            detail = self._normalize(result.stderr.decode("utf-8", errors="replace"))
            raise ValueError(f"scenario setup {argv!r} failed: {detail}")

    def loopback(self, alias, *, system="alpine"):
        from standins.driver import install

        # Match the sibling's tests/conftest.py loopback_holder.
        home = self.state.root / "hosts" / alias / "home"
        for directory in ("run", "tmp", "proc", "etc", ".local/bin"):
            (home / directory).mkdir(parents=True, mode=0o700)
        (home / ".tunnelholder-test-home").touch()
        install(home, self.state.root)
        (home / "etc/os-release").write_text(f"ID={system}\n", encoding="utf-8")
        agent = home / ".local/bin/tunnelholder"
        agent.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m tunnelholder "$@"\n',
            encoding="utf-8",
        )
        agent.chmod(0o700)

        def register(data):
            data["hosts"].setdefault(alias, {})
            data["loopback_holders"].append(alias)

        self.state.update(register)
        return home

    def lima(self, status="Running"):
        self.state.update(
            lambda data: data["instances"].update({"th-vm": {"status": status}})
        )

    def lima_tun(self, *, usable):
        from tunnelholder.holder import provision

        # Only the guest device check is simulated. The loopback agent handles the VPN.
        probe = shlex.join(["exec", "/bin/sh", "-c", provision._TUN_PROBE])
        reply = {"code": 0 if usable else provision._TUN_UNUSABLE}
        self.state.update(lambda data: data["hosts"]["vm"].update({probe: reply}))

    def vpn_login(self):
        self.overrides["DISPLAY"] = ":99"
        self.state.update(
            lambda data: data["replies"].update(
                {"openconnect-sso": {"stdout": _VPN_LOGIN}}
            )
        )

    def campus(self, holder, *, hosts=()):
        from standins.driver import State
        from tunnelholder.holder import records

        executable = (holder / "bin/openconnect").resolve()
        pid_file = holder / "campus.pid"
        holder_state = State(self.state.root, holder)
        pid = self.state.update(
            lambda data: holder_state.start_process(
                data,
                [str(executable), "--interface", "camp0", "--pid-file", str(pid_file)],
            )
        )
        env = {
            **self.env,
            "HOME": str(holder),
            "XDG_STATE_HOME": str(holder / ".local/state"),
        }
        record = records.make_record(
            {"name": "campus", "hosts": list(hosts)},
            pid=int(pid),
            executable=executable,
            interface="camp0",
            pid_file=pid_file,
            log=holder / "campus.log",
            user="alice",
            client="vm",
            env=env,
        )
        records.write(record, env)

    @contextmanager
    def key_agent(self):
        # Keep the selected-agent check in the CLI and stand in for ssh-add/ssh-keygen.
        fingerprint = (
            "256 SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA alice (ED25519)"
        )
        key = self.home / ".ssh/alice"
        key.parent.mkdir(exist_ok=True)
        key.with_suffix(".pub").touch()
        entry = self.home / "bin/ssh-keygen"
        entry.write_text(
            f"#!{sys.executable}\nimport sys\n"
            "if sys.argv[1:4] != ['-E', 'sha256', '-lf']:\n    raise SystemExit(2)\n"
            f"print({fingerprint!r})\n",
            encoding="utf-8",
        )
        entry.chmod(0o700)
        entry = self.home / "bin/ssh-add"
        entry.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "socket = Path(os.environ['SSH_AUTH_SOCK'])\n"
            "authorized = socket.with_suffix('.authorized')\n"
            "if sys.argv[1:] == ['-E', 'sha256', '-l']:\n"
            "    if not authorized.exists():\n"
            "        print('The agent has no identities.')\n"
            "        raise SystemExit(1)\n"
            f"    print({fingerprint!r})\n"
            "elif sys.argv[1:] == ['-d', str(socket.parent / '.ssh/alice')]:\n"
            "    authorized.unlink()\n"
            "else:\n"
            "    raise SystemExit(2)\n",
            encoding="utf-8",
        )
        entry.chmod(0o700)
        with socket.socket(socket.AF_UNIX) as agent:
            path = self.home / "agent.sock"
            agent.bind(str(path))
            yield path.with_suffix(".authorized")


@contextmanager
def _scenario_home(base):
    # Leave room for OpenSSH's temporary socket suffix even on macOS.
    for index in range(256):
        home = base / f"{index:02x}"
        try:
            home.mkdir(mode=0o700)
        except FileExistsError:
            continue
        try:
            yield home
        finally:
            shutil.rmtree(home)
        return
    raise FileExistsError("no free two-character recording home")


class Recorder:
    def __init__(self, base, real_ssh):
        self.base = base
        self.real_ssh = real_ssh
        self.recordings = []

    @contextmanager
    def scenario(self, name, description, configuration=None, *, config_override=None):
        with _scenario_home(self.base) as home:
            case = TestHome(home, self.real_ssh, configuration, config_override)
            yield case
            self.recordings.append(
                {
                    "format": 1,
                    "scenario": name,
                    "description": description,
                    "configuration": configuration or "",
                    "calls": case.calls,
                }
            )


def record_status(recorder):
    for state in ("up", "degraded", "down"):
        with recorder.scenario(
            f"status-campus-{state}",
            f"AnyConnect is {state} on a running Lima holder with Tailscale up.",
            _LIMA + _VPN + _TAILSCALE,
        ) as case:
            vm = case.loopback("vm")
            case.lima()
            case.setup("ssh", "install")
            if state != "down":
                case.campus(vm)
            interfaces = {"camp0": "UP"} if state == "up" else {}
            case.state.update(
                lambda data, interfaces=interfaces: data.update(
                    backend_state="Running",
                    interfaces=interfaces,
                    routes={"default": "dev eth0"},
                )
            )
            case.capture("status", "--json")

    with recorder.scenario(
        "status-vm-stopped", "Lima holder stopped.", _LIMA + _VPN
    ) as case:
        case.lima("Stopped")
        case.setup("ssh", "install")
        case.capture("status", "--json")

    with recorder.scenario(
        "status-vm-missing", "The configured Lima guest is absent.", _LIMA + _VPN
    ) as case:
        case.setup("ssh", "install")
        case.capture("status", "--json")

    with recorder.scenario(
        "status-vm-unreachable", "Lima cannot inspect the guest.", _LIMA + _VPN
    ) as case:
        case.lima()
        case.setup("ssh", "install")
        case.state.update(
            lambda data: data["replies"].update({"limactl list": {"code": 2}})
        )
        case.capture("status", "--json")

    with recorder.scenario(
        "status-office-unreachable",
        "A stopped Lima holder and an unreachable SSH holder.",
        _DEFAULT_VM + _LIMA + _OFFICE,
    ) as case:
        case.lima("Stopped")
        case.setup("ssh", "install")
        case.capture("status", "--json")

    with recorder.scenario(
        "status-tailscale-ssh",
        "Tailscale is running on the SSH holder lab.",
        _LAB + _TAILSCALE,
    ) as case:
        case.loopback("lab", system="debian")
        case.state.update(lambda data: data.update(backend_state="Running"))
        case.capture("status", "--json")

    with recorder.scenario(
        "status-campus-two-holders",
        "The same AnyConnect tunnel runs on two holders.",
        _DEFAULT_VM + _LIMA + _OFFICE + _VPN,
    ) as case:
        case.lima()
        case.setup("ssh", "install")
        case.campus(case.loopback("vm"))
        case.campus(case.loopback("office", system="debian"))
        case.state.update(
            lambda data: data.update(
                interfaces={"camp0": "UP"}, routes={"default": "dev eth0"}
            )
        )
        case.capture("status", "--json")

    with recorder.scenario(
        "status-routes",
        "The shared connection to cluster is open and vm is closed.",
        _LIMA + '[destination.cluster]\nhost = "cluster.example.edu"\nmaster = true\n',
    ) as case:
        case.lima("Stopped")
        case.setup("ssh", "install")
        case.state.update(lambda data: data["masters"].update(cluster=1200))
        case.capture("status", "--json")

    with recorder.scenario(
        "status-keys", "The same key is first locked and then authorized.", _KEY
    ) as case:
        case.setup("ssh", "install")
        with case.key_agent() as authorized:
            case.capture("status", "--json")
            authorized.touch()
            case.capture("status", "--json")

    with recorder.scenario(
        "status-unavailable", "The only holder returns an invalid reply.", _OFFICE
    ) as case:
        office = case.loopback("office")
        agent = office / ".local/bin/tunnelholder"
        agent.write_text("#!/bin/sh\nprintf '%s\\n' 'invalid JSON'\n", encoding="utf-8")
        case.capture("status", "--json")
    with recorder.scenario(
        "status-missing-config", "Status before configuration exists."
    ) as case:
        case.capture("status", "--json")


def record_check(recorder):
    # The holder's health check makes one TCP probe to this local test listener.
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        configuration = _LIMA + _VPN + _VPN_DESTINATION.format(port=port, holder='"vm"')
        with recorder.scenario(
            "check-passing", "All checks pass for campus on vm.", configuration
        ) as case:
            case.lima()
            case.campus(case.loopback("vm"), hosts=["127.0.0.1"])
            case.state.update(
                lambda data: data.update(
                    interfaces={"camp0": "UP"},
                    routes={"127.0.0.1": "dev camp0", "default": "dev eth0"},
                    masters={"cluster-vm": 1200},
                    hosts={**data["hosts"], "cluster-vm": {"true": {}}},
                )
            )
            case.setup("ssh", "install")
            case.capture("check", "--json")
            case.capture("check", "vm", "--no-login", "--json")

    with recorder.scenario(
        "check-holder-failure", "The check finds vm stopped.", _LIMA
    ) as case:
        case.lima("Stopped")
        case.setup("ssh", "install")
        case.capture("check", "--json")

    with recorder.scenario(
        "check-holder-why", "Check why vm is stopped without logging in.", _LIMA
    ) as case:
        case.lima("Stopped")
        case.setup("ssh", "install")
        case.capture("check", "vm", "--no-login", "--json")

    with recorder.scenario(
        "check-alias-failure",
        "An alias fails before holder checks after SSH removal.",
        _LIMA,
    ) as case:
        case.lima()
        case.setup("ssh", "install")
        case.setup("ssh", "remove")
        case.capture("check", "--json")


def record_doctor(recorder):
    configuration = _LIMA + _VPN + _VPN_DESTINATION.format(port=22, holder='"vm"')
    with recorder.scenario(
        "doctor-missing-programs",
        "A program is missing on both the client and vm.",
        configuration,
    ) as case:
        case.lima()
        vm = case.loopback("vm")
        (case.home / "etc").mkdir()
        (case.home / "etc/os-release").write_text("ID=debian\n", encoding="utf-8")
        (case.home / "bin/openconnect-sso").unlink()
        (vm / "bin/openconnect").unlink()
        case.setup("ssh", "install")
        case.capture("doctor", "--json")

    configuration = (
        _OFFICE
        + 'vpn_mode = "namespace"\n'
        + _VPN
        + _VPN_DESTINATION.format(port=22, holder='"office"')
    )
    with recorder.scenario(
        "doctor-namespace",
        "The namespace capability is reported on office.",
        configuration,
    ) as case:
        case.loopback("office", system="debian")
        (case.home / "etc").mkdir()
        (case.home / "etc/os-release").write_text("ID=debian\n", encoding="utf-8")
        case.state.update(
            lambda data: data["replies"].update(
                {
                    "netns capability": {
                        "available": True,
                        "reason": None,
                        "detail": None,
                    }
                }
            )
        )
        case.capture("doctor", "--json")


def record_config(recorder):
    with recorder.scenario(
        "config-check-passing", "A valid configuration.", _LIMA
    ) as case:
        case.capture("config", "check", "--json")
    with recorder.scenario(
        "config-check-failing",
        "The holder kind is invalid.",
        '[holder.vm]\nkind = "invalid"\n',
    ) as case:
        case.capture("config", "check", "--json")
    with recorder.scenario(
        "config-path-existing", "The default configuration exists.", _LIMA
    ) as case:
        case.capture("config", "path", "--json")
    with recorder.scenario(
        "config-path-missing", "The default configuration does not exist."
    ) as case:
        case.capture("config", "path", "--json")
    with recorder.scenario(
        "config-path-override",
        "The override names a path with a space.",
        _LIMA,
        config_override="config files/config.toml",
    ) as case:
        case.capture("config", "path", "--json")
    with recorder.scenario(
        "config-init-new", "Create the initial configuration."
    ) as case:
        case.capture("config", "init")
    with recorder.scenario(
        "config-init-existing", "The configuration already exists.", _LIMA
    ) as case:
        case.capture("config", "init")


def record_actions(recorder):
    with recorder.scenario(
        "holder-start", "Start the stopped Lima holder.", _LIMA
    ) as case:
        case.lima("Stopped")
        case.setup("ssh", "install")
        case.loopback("vm")
        case.capture("holder", "start", "vm", "--json")
    with recorder.scenario(
        "holder-stop", "Stop the running Lima holder.", _LIMA
    ) as case:
        case.lima()
        case.capture("holder", "stop", "vm", "--json")
    with recorder.scenario(
        "master-down",
        "Close the shared connection to cluster.",
        '[destination.cluster]\nhost = "cluster.example.edu"\nmaster = true\n',
    ) as case:
        case.setup("ssh", "install")
        case.state.update(lambda data: data["masters"].update(cluster=1200))
        case.capture("master", "down", "cluster", "--json")
    with recorder.scenario(
        "key-lock", "Remove alice from the selected agent.", _KEY
    ) as case:
        case.setup("ssh", "install")
        with case.key_agent() as authorized:
            authorized.touch()
            case.capture("key", "lock", "alice", "--json")
    with recorder.scenario(
        "unknown-option", "Reject an unrecognized action option."
    ) as case:
        case.capture("key", "lock", "alice", "--json", "--bogus")


def record_no_input_actions(recorder):
    from tunnelholder import paths

    flags = ("--json", "--no-input")
    with recorder.scenario(
        "tunnel-vm-no-input",
        "Start, reconnect and stop AnyConnect on the Lima holder.",
        _LIMA + _ACTION_VPN,
    ) as case:
        case.lima()
        vm = case.loopback("vm")
        case.lima_tun(usable=True)
        case.setup("ssh", "install")
        case.vpn_login()
        record = vm / ".local/state/tunnelholder/tunnels/campus.json"
        started = case.capture("tunnel", "up", "campus", "--on", "vm", *flags)
        if started["exit"] != 0 or not record.is_file():
            raise ValueError(f"Lima VPN did not start: {started}")
        before = record.read_bytes()
        replaced = case.capture(
            "tunnel", "up", "campus", "--on", "vm", "--replace", *flags
        )
        if replaced["exit"] != 0 or record.read_bytes() == before:
            raise ValueError(f"Lima VPN did not reconnect: {replaced['stderr']}")
        stopped = case.capture("tunnel", "down", "campus", "--on", "vm", *flags)
        if stopped["exit"] != 0 or record.exists():
            raise ValueError(f"Lima VPN did not stop: {stopped['stderr']}")

    with recorder.scenario(
        "tunnel-vm-tun-unavailable",
        "The Lima guest cannot open its TUN device before VPN sign-in.",
        _LIMA + _ACTION_VPN,
    ) as case:
        case.lima()
        case.loopback("vm")
        case.lima_tun(usable=False)
        case.setup("ssh", "install")
        case.capture("status", "--json")
        case.capture("tunnel", "up", "campus", "--on", "vm", *flags, DISPLAY=":99")
        if any(call["program"] == "openconnect-sso" for call in case.state.calls()):
            raise ValueError("Lima VPN requested sign-in without a usable TUN device")

    with recorder.scenario(
        "tunnel-office-down-no-input",
        "Stop AnyConnect on office while vm is the default holder.",
        _DEFAULT_VM + _LIMA + _OFFICE + _ACTION_VPN,
    ) as case:
        case.lima()
        vm = case.loopback("vm")
        office = case.loopback("office", system="debian")
        case.setup("ssh", "install")
        case.vpn_login()
        case.campus(vm)
        case.setup("tunnel", "up", "campus", "--on", "office", *flags)
        stopped = case.capture("tunnel", "down", "campus", "--on", "office", *flags)
        record = ".local/state/tunnelholder/tunnels/campus.json"
        if (
            stopped["exit"] != 0
            or (office / record).exists()
            or not (vm / record).exists()
        ):
            raise ValueError(
                f"Office VPN did not stop independently: {stopped['stderr']}"
            )

    with recorder.scenario(
        "tunnel-lab-down-managed",
        "Tailscale on the SSH holder is managed by the user.",
        _LAB + _TAILSCALE,
    ) as case:
        case.capture("tunnel", "down", "lab", "--on", "lab", *flags)

    for holder, configuration in (
        ("office", _OFFICE),
        ("lab", '[holder.lab]\nkind = "local"\n'),
    ):
        with recorder.scenario(
            f"tunnel-{holder}-sudo-no-input",
            f"Sudo on {holder} requires a password before the VPN login.",
            configuration + _ACTION_VPN,
        ) as case:
            if holder == "office":
                case.loopback(holder, system="debian")
            case.setup("ssh", "install")
            case.state.update(
                lambda data: data["replies"].update(
                    {"sudo -v": {"password_required": True}}
                )
            )
            case.capture("status", "--json")
            case.capture(
                "tunnel", "up", "campus", "--on", holder, *flags, DISPLAY=":99"
            )

    with recorder.scenario(
        "master-up-no-input", "Open a shared connection to cluster.", _MASTER
    ) as case:
        case.setup("ssh", "install")
        case.state.update(lambda data: data["hosts"].update(cluster={}))
        case.capture("status", "--json")
        case.capture("master", "up", "cluster", *flags)
    with recorder.scenario(
        "master-jump-no-input",
        "The jump to cluster requires interactive authentication.",
        _MASTER,
    ) as case:
        case.setup("ssh", "install")
        with paths.ssh_config_path(case.env).open("a", encoding="utf-8") as config:
            config.write(
                "\nHost cluster\n    ProxyJump office\n"
                "Host office\n    HostName office.example.edu\n"
            )
        case.state.update(
            lambda data: data["replies"].update(
                {"ssh password office": {"password_required": True}}
            )
        )
        case.capture("master", "up", "cluster", *flags)


def _render(recordings, minor, forbidden_paths):
    first_json = next(
        call["stdout"]
        for recording in recordings
        for call in recording["calls"]
        if "--json" in call["argv"]
    )
    version = json.loads(first_json)["tunnelholder"]
    files = {}
    for recording in recordings:
        recording["tunnelholder"] = version
        validate_recording(recording, minor)
        name = recording["scenario"]
        text = json.dumps(recording, indent=2, sort_keys=True) + "\n"
        if _ABSOLUTE_PATH.search(text) or any(
            path in text or json.dumps(path)[1:-1] in text for path in forbidden_paths
        ):
            raise ValueError(f"{name}: recording contains an unnormalized path")
        files[f"{name}.json"] = text
    if private_terms := os.environ.get("PRIVATE_TERMS"):
        result = subprocess.run(
            ["grep", "-Ei", "-e", private_terms],
            input="".join(files.values()),
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode != 1:
            raise ValueError("recordings could not pass the private-term scan")
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sibling", type=Path, required=True)
    parser.add_argument("--minor", required=True, metavar="MAJOR.MINOR")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+", args.minor):
        parser.error("--minor must be MAJOR.MINOR")
    if not (base_value := os.environ.get("TUNNELHOLDER_TEST_BASE")):
        parser.error("set TUNNELHOLDER_TEST_BASE to a short scratch directory")
    base = Path(base_value).absolute()
    sibling = args.sibling.resolve()
    if not (real_ssh := shutil.which("ssh")):
        parser.error("ssh is required for offline configuration evaluation")
    sys.path.insert(0, str(sibling / "tests"))

    from tunnelholder import paths

    if not Path(paths.__file__).resolve().is_relative_to(sibling / "src"):
        parser.error("run the recorder in the specified sibling's editable environment")

    recorder = Recorder(base, os.path.abspath(real_ssh))
    try:
        record_status(recorder)
        record_check(recorder)
        record_doctor(recorder)
        record_config(recorder)
        record_actions(recorder)
        record_no_input_actions(recorder)
        forbidden = {
            str(base),
            str(base.resolve()),
            str(args.sibling.absolute()),
            str(sibling),
            str(Path.home()),
            pwd.getpwuid(os.getuid()).pw_dir,
        }
        files = _render(recorder.recordings, args.minor, forbidden)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"recording failed: {error}\n")

    args.out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (args.out / name).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
