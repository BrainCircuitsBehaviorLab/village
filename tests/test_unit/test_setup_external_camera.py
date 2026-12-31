"""The functions of village/external_camera/setup_external_camera.sh, which
sets up the Raspberry Pi of the external camera: the chrony configuration,
the systemd unit and the options of server.py. The script is sourced, so its
main (which needs a Raspberry Pi) does not run."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "village"
    / "external_camera"
    / "setup_external_camera.sh"
)

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="no bash")

# The chrony.conf of Debian, with the lines of a box Raspberry Pi
BOX_CONF = """\
# Include configuration files found in /etc/chrony/conf.d.
confdir /etc/chrony/conf.d

# Use Debian vendor zone.
pool 2.debian.pool.ntp.org iburst

# Use time sources from DHCP.
sourcedir /run/chrony-dhcp

# Use NTP sources found in /etc/chrony/sources.d.
sourcedir /etc/chrony/sources.d

driftfile /var/lib/chrony/chrony.drift
makestep 1 3

allow 192.168.1.0/24    # the network of the Raspberry Pis
local stratum 10        # keeps serving the time if the internet is down
maxslewrate 500         # corrects the clock slowly
"""


def run(command: str, stdin: str = "") -> str:
    """Runs a command in bash after sourcing the script ($0 is not the
    script, so its main does not run)."""
    result = subprocess.run(
        ["bash", "-c", f'source "$1"; {command}', "bash", str(SCRIPT)],
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def client_conf(box: str, conf: str) -> str:
    return run(f"chrony_client_conf {box}", conf)


def active(conf: str) -> list[str]:
    """The lines that are not comments or empty."""
    return [
        line.strip()
        for line in conf.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def test_the_script_has_no_syntax_errors() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_the_time_is_taken_only_from_the_box() -> None:
    lines = active(client_conf("192.168.1.20", BOX_CONF))
    sources = [
        line
        for line in lines
        if line.split()[0] in ("pool", "server", "peer", "sourcedir")
    ]
    assert sources == ["server 192.168.1.20 iburst minpoll 2 maxpoll 4 prefer"]
    # the rest is kept, with a single maxslewrate
    for kept in ("confdir", "driftfile", "makestep", "allow", "local"):
        assert any(line.startswith(kept) for line in lines), kept
    assert [line for line in lines if line.startswith("maxslewrate")] == [
        "maxslewrate 500         # corrects the clock slowly"
    ]


def test_maxslewrate_is_added_when_missing() -> None:
    conf = "pool 2.debian.pool.ntp.org iburst\nmakestep 1 3\n"
    lines = active(client_conf("10.0.0.5", conf))
    assert lines == [
        "makestep 1 3",
        "server 10.0.0.5 iburst minpoll 2 maxpoll 4 prefer",
        "maxslewrate 500",
    ]


def test_running_it_again_replaces_the_box() -> None:
    once = client_conf("192.168.1.20", BOX_CONF)
    twice = client_conf("192.168.1.30", once)
    assert twice == once.replace("192.168.1.20", "192.168.1.30")
    # nothing is commented out twice, and the block is not repeated
    assert "#(external camera) #" not in twice
    assert twice.count("setup_external_camera.sh") == 1
    assert client_conf("192.168.1.30", twice) == twice


def test_service_unit() -> None:
    unit = run(
        "service_unit pi /usr/bin/python3"
        " /home/pi/village/village/external_camera/server.py /home/pi/village"
        " --camera 1"
    )
    assert "User=pi\n" in unit
    assert "Environment=PYTHONPATH=/home/pi/village\n" in unit
    assert (
        "ExecStart=/usr/bin/python3"
        " /home/pi/village/village/external_camera/server.py --camera 1\n"
    ) in unit
    assert "WantedBy=multi-user.target" in unit


def test_service_unit_without_options() -> None:
    unit = run("service_unit pi /usr/bin/python3 /srv/server.py /srv")
    assert "ExecStart=/usr/bin/python3 /srv/server.py\n" in unit


@pytest.mark.parametrize(
    "arguments, expected",
    [
        ("", "8001"),
        ("--camera 1 --port 9000", "9000"),
        ("--port=9100 --camera 1", "9100"),
        ("--stream-port 0 --port 9000", "9000"),
        ("--port", "8001"),  # without its value
    ],
)
def test_option_value(arguments: str, expected: str) -> None:
    assert run(f"option_value --port 8001 {arguments}").strip() == expected
