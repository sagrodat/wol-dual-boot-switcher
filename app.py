"""
wol-dual-boot-switcher

Tiny Flask HTTP API to remote-wake a dual-boot (Ubuntu/Windows) PC,
switch which OS it boots into, and shut it down, using magic packets
and SSH.
"""
from flask import Flask
from dotenv import load_dotenv
from wakeonlan import send_magic_packet
import os
import re
import subprocess
import threading
import time

load_dotenv()
app = Flask(__name__)

PC_MAC        = os.environ["PC_MAC"]
PC_IP         = os.environ["PC_IP"]
UBUNTU_USER   = os.environ["UBUNTU_USER"]
WINDOWS_USER  = os.environ["WINDOWS_USER"]
WAKE_TIMEOUT  = int(os.environ.get("WAKE_TIMEOUT_SECONDS", "90"))
POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL_SECONDS", "2"))


def get_ttl(ip: str, count: int = 3, timeout: float = 1.0) -> int | None:
    """
    Send up to `count` pings and return the TTL from the first
    successful reply, or None if all pings fail.

    Sending multiple pings guards against a single dropped packet
    producing a false "host is down" result.
    """
    try:
        result = subprocess.run(
            ["ping", "-c", str(count), "-W", str(int(timeout)), ip],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout * count + 1,
        )
    except subprocess.TimeoutExpired:
        return None
    matches = re.findall(r"ttl=(\d+)", result.stdout, re.IGNORECASE)
    if not matches:
        return None
    return int(matches[0])


def is_windows(ip: str) -> bool:
    """
    Guess whether the host at `ip` is running Windows, based on its
    ping TTL. Windows defaults to an initial TTL of 128, most
    Unix-likes default to 64; each hop decrements it by one, so on a
    local network you'll typically see 124-128 for Windows and 60-64
    for Linux rather than the exact default.

    This is a same-network heuristic, not a real OS fingerprint: it
    breaks if either OS has its default TTL changed, if there is an
    unusual number of hops, or if NAT/firewalls rewrite the TTL. Swap
    it out for something specific to your setup (SSH banner, open
    port, ARP table, whatever is stable for you) if you need it to
    be reliable.
    """
    ttl = get_ttl(ip)
    return ttl is not None and ttl > 96


def is_ubuntu(ip: str) -> bool:
    """Guess whether the host at `ip` is running Ubuntu, based on its ping TTL. See is_windows()."""
    ttl = get_ttl(ip)
    return ttl is not None and ttl <= 96


def is_off(ip: str) -> bool:
    """True only if the host does not respond to a ping at all."""
    return get_ttl(ip, count=3, timeout=1.0) is None


def wait_for_host(ip: str, timeout: float = WAKE_TIMEOUT, interval: float = POLL_INTERVAL) -> bool:
    """
    Poll the host with a single quick ping every `interval` seconds
    until it responds or `timeout` is exceeded. Returns True as soon
    as it gets a reply, False if it never comes up in time.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if get_ttl(ip, count=1, timeout=1.0) is not None:
            return True
        time.sleep(interval)
    return False


def wait_for_offline(ip: str, timeout: float = WAKE_TIMEOUT, interval: float = POLL_INTERVAL) -> bool:
    """
    Poll until the host stops responding (i.e. it has actually shut
    down) or `timeout` is exceeded. Returns True once it goes dark.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if get_ttl(ip, count=1, timeout=1.0) is None:
            return True
        time.sleep(interval)
    return False


def wake_on_lan():
    """Send a magic packet to PC_MAC."""
    send_magic_packet(PC_MAC)

def ssh_run(user: str, remote_cmd: str):
    """Run `remote_cmd` on PC_IP over SSH as `user`."""
    subprocess.run(["ssh", f"{user}@{PC_IP}", remote_cmd], check=False)


def reboot_ubuntu_into_windows():
    """Ask the running Ubuntu install to reboot straight into Windows."""
    ssh_run(UBUNTU_USER, "sudo /usr/local/sbin/boot-into-windows.sh")


def shutdown_windows():
    """Shut down the running Windows install. Requires an SSH server on Windows."""
    ssh_run(WINDOWS_USER, "shutdown /s /t 0")


def shutdown_ubuntu():
    """Shut down the running Ubuntu install."""
    ssh_run(UBUNTU_USER, "sudo shutdown -h now")


def run_in_background(fn, *args):
    """Fire-and-forget a function on a daemon thread."""
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()


def _do_wake_ubuntu():
    """
    Bring the PC up into Ubuntu. If it is already on Ubuntu, do
    nothing. If it is on Windows, shut Windows down and wait for it
    to actually go offline before sending a magic packet, since a
    packet arriving mid-shutdown can be ignored. GRUB's default entry
    is Ubuntu, so a plain wake is enough once the PC is fully off.
    """
    if is_ubuntu(PC_IP):
        return
    if is_windows(PC_IP):
        shutdown_windows()
        time.sleep(10)
        wake_on_lan()
        return
    wake_on_lan()


def _do_wake_windows():
    """
    Bring the PC up into Windows. If it is already on Windows, do
    nothing. If it is on Ubuntu, reboot straight into Windows via
    SSH. If it is off, wake it and poll until it responds before
    rebooting it into Windows; if it never comes up within
    WAKE_TIMEOUT, give up silently.
    """
    if is_windows(PC_IP):
        return
    if is_ubuntu(PC_IP):
        reboot_ubuntu_into_windows()
        return
    wake_on_lan()
    if wait_for_host(PC_IP):
        reboot_ubuntu_into_windows()


def _do_shutdown():
    """Shut down whichever OS is currently running, then wait for the PC to go offline."""
    if is_off(PC_IP):
        return
    if is_windows(PC_IP):
        shutdown_windows()
    elif is_ubuntu(PC_IP):
        shutdown_ubuntu()
    wait_for_offline(PC_IP)


@app.route("/wake/ubuntu")
def wake_ubuntu():
    if is_ubuntu(PC_IP):
        return "Already running Ubuntu."
    if is_windows(PC_IP):
        run_in_background(_do_wake_ubuntu)
        return "Shutting down Windows, waking into Ubuntu..."
    run_in_background(_do_wake_ubuntu)
    return "PC was off. Waking into Ubuntu (GRUB default)..."


@app.route("/wake/windows")
def wake_windows():
    if is_windows(PC_IP):
        return "Already running Windows."
    if is_ubuntu(PC_IP):
        run_in_background(_do_wake_windows)
        return "Rebooting from Ubuntu into Windows..."
    run_in_background(_do_wake_windows)
    return "PC was off. Waking it, then rebooting into Windows once it responds..."


@app.route("/shutdown")
def shutdown():
    if is_off(PC_IP):
        return "PC is already off."
    if is_windows(PC_IP):
        run_in_background(_do_shutdown)
        return "Shutting down Windows..."
    if is_ubuntu(PC_IP):
        run_in_background(_do_shutdown)
        return "Shutting down Ubuntu..."
    return "Could not determine PC state."


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=1234, threaded=True)
