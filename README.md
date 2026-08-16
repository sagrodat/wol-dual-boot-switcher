# wol-dual-boot-switcher

Control a dual-boot Ubuntu/Windows PC from your phone. Wake it up, pick which OS it boots into, or shut it down, all from one tap on a home screen shortcut.

<img src="demo.gif" width="100%">

*Shortcuts "Ubuntu" shortcut, and the PC currently on Windows. Tapping it shuts Windows down, PC defaults to the first GRUB entry, boots into Ubuntu. PC side is a phone recording of the monitor, not a proper capture card, since I didn't have one available.*


## What this is

A small Flask API that runs on an always-on device (a Raspberry Pi is one obvious choice, but anything on your network that stays powered works). It exposes three endpoints and figures out what the PC is currently doing before deciding what to do next:

- **Wake into Ubuntu** - turns the PC on if it is off, or reboots it out of Windows into Ubuntu if it is currently on Windows.
- **Wake into Windows** - turns the PC on if it is off and boots it into Windows, or reboots it out of Ubuntu into Windows if it is currently on Ubuntu.
- **Shutdown** - shuts down whichever OS is currently running.

The API figures out the PC's current state by pinging it and reading the TTL of the reply: Windows and Linux ship with different default TTLs, so a quick ping is enough to tell them apart without installing anything extra on either side.

## Prerequisites

- A dual-boot Ubuntu/Windows PC, with GRUB defaulting to Ubuntu.
- An always-on node to run this API: a Raspberry Pi, a home server, or any machine that stays powered and reachable on your network.
- A device to call the API from: your phone, a browser, a Shortcuts app, whatever can hit an HTTP URL. On Android, [HTTP Shortcuts](https://play.google.com/store/apps/details?id=ch.rmy.android.http_shortcuts) is a good fit: it turns each endpoint into a tappable home screen icon or widget, no app-building required.
- The calling device needs to reach the always-on node's network. Same Wi-Fi works out of the box. For calling it from outside your home, put both the node and your phone on a [Tailscale](https://tailscale.com/) network (or similar) instead of exposing anything to the public internet.

## How it works

Every request pings the PC first, checks the TTL to guess whether it is on Ubuntu, on Windows, or off, and only then decides what to do: wake it with a magic packet, reboot it via SSH into the other OS, or shut it down via SSH. Nothing is assumed; the current state always drives the action.

## Setup

Three pieces need configuring: the always-on node, the Ubuntu install, and the Windows install.

### 1. Always-on node (e.g. Raspberry Pi)

```
git clone https://github.com/sagrodat/wol-dual-boot-switcher.git
cd wol-dual-boot-switcher
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env` with your PC's MAC address, IP, and the SSH usernames for each OS.

Run it directly with `python app.py`, or keep it running in the background with systemd (recommended, but not required if you prefer a different process manager)

Create `/etc/systemd/system/wol-switcher.service` and fill out the placeholders:

```ini
[Unit]
Description=WoL dual-boot switcher API
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=<NODE_USER>
WorkingDirectory=<PATH_TO_REPO>
ExecStart=<PATH_TO_REPO>/.venv/bin/python app.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

- `<NODE_USER>` - the local user on the node that should run the service (e.g. `pi`).
- `<PATH_TO_REPO>` - where you cloned this repo (e.g. `/home/pi/wol-dual-boot-switcher`).

Then:

```
sudo systemctl enable wol-switcher
sudo systemctl start wol-switcher
sudo systemctl status wol-switcher
```

**SSH access to Ubuntu.** The node needs to SSH into the Ubuntu install without a password to trigger reboots and shutdowns. If you do not already have an SSH keypair on the node:

```
ssh-keygen -t ed25519
ssh-copy-id <UBUNTU_SSH_USER>@<PC_IP>
```

No `ssh-copy-id` available? Copy the public key by hand:

```
cat ~/.ssh/id_ed25519.pub
```

Paste that line into `~/.ssh/authorized_keys` on the Ubuntu machine.

### 2. Ubuntu

**Enable SSH:**

```
sudo systemctl status ssh
sudo apt update && sudo apt install openssh-server
sudo systemctl enable --now ssh
sudo systemctl status ssh
```

**Add a reboot-into-Windows script.** Create `/usr/local/sbin/boot-into-windows.sh`. This version finds the Windows entry in GRUB's menu, sets it as the one-time next boot target, then reboots:

```sh
#!/bin/sh
WIN_ENTRY=$(awk -F"'" '/menuentry .*[Ww]indows/{print $2; exit}' /boot/grub/grub.cfg)
grub-reboot "$WIN_ENTRY"
reboot
```

Adjust the `awk` pattern if your Windows menu entry is named differently. Make it executable:

```
sudo chmod +x /usr/local/sbin/boot-into-windows.sh
```

**Let the SSH user run it, and shut down, without a password.** The node only needs to run this one script and `shutdown`, nothing else, so scope the sudoers rule tightly:

```
sudo visudo -f /etc/sudoers.d/wol-dual-boot
```

Add this line, replacing `<UBUNTU_SSH_USER>` with your actual Ubuntu SSH username (same one used above):

```
<UBUNTU_SSH_USER> ALL=(ALL) NOPASSWD: /usr/local/sbin/boot-into-windows.sh, /sbin/shutdown
```

**Enable Wake-on-LAN.** Check if it is on, on the interface you use:

```
sudo apt install ethtool
ip link show
sudo ethtool <interface>
```

Look for `Wake-on: g` (magic packet). If it shows `d` (disabled), it needs to be turned on and persisted across reboots. Two common ways:

*systemd:*

Create `/etc/systemd/system/wol.service`:

```ini
[Unit]
Description=Enable Wake-on-LAN
After=network.target

[Service]
Type=oneshot
ExecStart=/sbin/ethtool -s <interface> wol g

[Install]
WantedBy=basic.target
```

```
sudo systemctl enable --now wol
```

*NetworkManager (nmcli):*

```
nmcli connection show
nmcli connection modify <connection-name> 802-3-ethernet.wake-on-lan magic
nmcli connection up <connection-name>
sudo ethtool <interface> | grep -i wake-on
```

Also check your BIOS/UEFI for a Wake-on-LAN setting and enable it there; without it, none of the OS-level config matters.

### 3. Windows

Install and enable an SSH server (OpenSSH Server, available as an optional Windows feature), and set up key-based login the same way as on Ubuntu, so the always-on node can SSH in without a password.

The node needs to be able to run `shutdown /s /t 0` on Windows over that connection. That is the only command it calls, so scope access accordingly on your end.