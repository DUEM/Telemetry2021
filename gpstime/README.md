# Laptop clock from the car's GPS time (chrony)

Grafana's time range ends at "now" by the **laptop's clock**, but the receiver stamps the data with the **car's GPS time**. If the laptop's clock is behind GPS time, the newest data is in the laptop's future, so Grafana does not show it until the clock catches up and the dashboards seem to lag. If it is ahead, the latest values look old. At home the laptop sets its clock from internet time servers, but at the track there is usually no internet.

This folder sets the laptop's time service, **chrony**, to take its time from the car's GPS, through the telemetry receiver, with the internet time servers as a backup:

```
GPS ─► telemetry board ─► XBee radio ─► receiver (LiveTelemetry.py) ─► chrony ─► laptop clock
                                                                          ▲
                                       internet time servers (backup) ────┘
```

* The receiver compares the GPS time in each GPS time message from the car (TimeAndFix, 0x0F6, about once a second) with the laptop clock as the message arrives, and sends the difference to chrony as a time sample, through a local socket (chrony's SOCK reference clock, the same interface the `gpsd` GPS service uses). See [Receiver/gps_clock.py](../Receiver/gps_clock.py).
* chrony uses the car's GPS time as its main time source (`prefer`) whenever it is coming in. It steps the clock straight to GPS time if it is more than 1 s out, and slews it (speeds it up or slows it down slightly) for smaller differences.
* When the GPS time stops (car off, out of radio range, receiver stopped), chrony goes back to the internet time servers after about a minute, if there is internet. With neither, it keeps time on its own, typically within a fraction of a second per hour.
* Only GPS time messages with a **position fix** and a plausible date are used: before a fix, the GPS module's time may come from its own backup clock, which can be wrong.

## Set up chrony (once per laptop)

From the top of the repository:

```shell
sudo python3 gpstime/setup_chrony.py
```

It needs `sudo` because chrony's settings are in `/etc`. It uses only Python's standard library, so it runs with the system `python3`, without the telemetry virtual environment. It:

1. **installs chrony** if it is not installed (after asking). On Ubuntu this replaces `systemd-timesyncd`, the simpler time service Ubuntu has by default; System76 Pop!_OS already uses chrony;
2. **copies [20-telemetry-gps.conf](20-telemetry-gps.conf)** into chrony's `conf.d` folder (`/etc/chrony/conf.d/`; strictly, the first `confdir` under `/etc` named in `chrony.conf`, or, if it names none, a new `conf.d` folder beside it, included from `chrony.conf`): the GPS time source, marked `prefer`, so it is used whenever it is available. The socket path in it is taken from `chronySocket` in [Receiver/config.yml](../Receiver/config.yml), so the two always match;
3. **takes `prefer` and `trust` off every internet time server**, so they are only the backup: the `server`, `pool` and `peer` lines in `/etc/chrony/chrony.conf`, `/etc/chrony/conf.d/*.conf` and `/etc/chrony/sources.d/*.sources` (the `*.conf` and `*.sources` files of the folders `chrony.conf` names with `confdir` and `sourcedir`). On a System76 laptop, the five System76 NTS servers in `sources.d/system76-nts.sources` are `prefer trust`. If they stayed `prefer`, chrony would choose between them and the GPS, and the internet servers, being more accurate, would win. If they stayed `trust`, they could reject the GPS whenever its time differs from theirs by more than its error allowance, and chrony would then stay on them after a radio dropout even once GPS time was arriving again. The GPS is the only `trust` source, so nothing can reject it;
4. **changes `makestep 1 3` to `makestep 1 -1`** in `/etc/chrony/chrony.conf`: step the clock whenever it is more than 1 s out, not only in chrony's first three updates. At the track the laptop may start minutes or hours out, and the receiver may be started long after chrony, by when those three updates have passed: chrony would then only slew the clock, which takes hours for a large difference. This must be in `chrony.conf` itself, as it is read after `conf.d` and its own `makestep` line would win;
5. **on Ubuntu, allows chrony to create the socket**: chrony is confined by AppArmor, so the socket is added to `/etc/apparmor.d/local/usr.sbin.chronyd` and the profile reloaded;
6. **makes chrony a time server for the local network, on the wired Ethernet adapter only** (not Wi-Fi), and opens the firewall for it: see [Serve the time to other computers](#serve-the-time-to-other-computers-wired-ethernet-only);
7. **checks the new settings** with `chronyd -p` (and puts everything back if chrony rejects them), **restarts chrony**, checks that the socket exists and that the receiver can write to it, and shows chrony's time sources.

Before changing a file, it copies it to `/var/backups/telemetry-gpstime/<date-time>/`. Running it again changes nothing unless something has changed, e.g. after editing `20-telemetry-gps.conf` (edit the copy in this folder, not the one in `/etc`, and run the script again).

To see what it would change, without changing anything:

```shell
python3 gpstime/setup_chrony.py --dry-run      # add sudo if chrony's settings can only be read by root
```

To **undo** it, putting back every file as it was before the first set-up, removing the GPS time source and the time server (and the firewall rules it added), and restarting chrony:

```shell
sudo python3 gpstime/setup_chrony.py --undo
```

Afterwards the backups folder is renamed to `/var/backups/telemetry-gpstime-undone-<date-time>`, so running `--undo` again finds nothing to undo.

## Use it

Start the receiver as usual (`./RunTelem.sh`) and answer `true` to:

```
Set the laptop clock from GPS time (true/false) [ default: false ]:
```

The answer is remembered in `.env` as the last used value (type `l` next time). To make `true` the default, set `gpsSetsLaptopClock: true` in [Receiver/config.yml](../Receiver/config.yml). The socket, `chronySocket` in the same file, is not asked for; if you change it, run `setup_chrony.py` again so chrony uses the same one.

**Answer `false` when replaying an old log** (e.g. the software-in-the-loop replay in [Receiver/README.md](../Receiver/README.md#testing-without-hardware-software-in-the-loop-sil)): the GPS time in the log is the time it was recorded, so chrony would set the laptop clock back to then.

If chrony is not set up, the receiver says so after the question, and again (once) when the first GPS time arrives, then carries on without setting the clock. When it first sends chrony a sample, it logs how far the laptop clock was out, e.g. `Laptop clock is 37.2 s behind GPS time: chrony is setting it from GPS time`.

## Check it works

```shell
chronyc sources
```

Within about half a minute of the first GPS time message with a fix, the `GPS` line starts with `#*`: chrony is using it. The internet servers show as `^+` or `^-` (in use as a cross-check, or not used), or `^?` without internet. `chronyc tracking` shows `Reference ID ... (GPS)`.

The **Telemetry Board** dashboard's "Laptop clock vs GPS time" row shows the laptop clock minus GPS time, recorded by the receiver whether or not it is setting the clock: it should settle within about 0.5 s of 0. The receiver also records it in InfluxDB, in `Receiver/RadioLink`, field `LaptopClockOffsetSeconds`.

**After a radio dropout.** While no GPS time arrives (the car out of radio range, or the receiver stopped), chrony marks the GPS unreachable after about half a minute and keeps the clock with the internet servers, if it has internet, or on its own. As soon as GPS time arrives again, it goes back to the GPS within a few polls (about 10 s). If it does not, run `chronyc -n selectdata -v` and look at the first column of the `GPS` row: `M` means it is still collecting samples; `T` or `x` that it was rejected as disagreeing with other sources (set-ups from before December 2026 marked the internet servers `trust`: run `sudo python3 gpstime/setup_chrony.py` again to fix it); `?` or `S` that no samples are arriving (check the receiver).

## Serve the time to other computers (wired Ethernet only)

Other computers in the pit (e.g. a second laptop showing Grafana) can take their time from this laptop, so their clocks, and so their dashboards, agree with it. The set-up does this on the **wired Ethernet adapter only**: chrony does not answer time requests arriving over Wi-Fi.

- It finds the laptop's wired Ethernet adapter (a physical adapter in `/sys/class/net` that is not Wi-Fi, loopback or virtual, e.g. `enp45s0`, or a USB Ethernet adapter, `enx…`). If there is more than one, or none, it says so and sets up no time server: name the adapter with `--ethernet` (`ip -br link` lists them):
  ```shell
  sudo python3 gpstime/setup_chrony.py --ethernet enp45s0
  ```
  `--no-server` leaves the time server (and its firewall rules) as they are.
- It writes `/etc/chrony/conf.d/30-telemetry-server.conf`: `binddevice <adapter>` (chrony's NTP server listens on that adapter only), `allow` for private and link-local addresses only (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `fc00::/7`, `fe80::/10`: never the internet), and `local stratum 10`, so it keeps serving its time while it has neither GPS nor internet time and the computers on the network still agree with it.
- If the **ufw** firewall is installed (as on Ubuntu and Pop!_OS), it adds rules allowing NTP (UDP port 123) in on that adapter only, from those addresses only, each with the comment `telemetry chrony NTP server` (`sudo ufw status verbose` lists them). It never enables, disables or resets ufw, changes its defaults, or touches any other rule, so **the rules for Grafana (TCP port 3000), InfluxDB, SSH and anything else stay as they were**, on every adapter. If ufw is not active (the Pop!_OS default), it blocks nothing yet, and the new rules take effect if it is enabled: before `sudo ufw enable`, also allow whatever other computers use, e.g. `sudo ufw allow ssh` and `sudo ufw allow 3000/tcp` for Grafana. If ufw is active with no rule for port 3000, the set-up says so (other computers then cannot reach Grafana), but does not add one. Set up again with a different adapter, it removes the rules for the old one; `--undo` removes them all.

On each **other computer** (connected to the same wired network), take the time from this laptop's address on that adapter (`ip -br addr show enp45s0`):

- with chrony: add `server <laptop address> iburst prefer` to its `chrony.conf` (or a file in its `conf.d`), and `sudo systemctl restart chrony`;
- with `systemd-timesyncd` (Ubuntu's default): set `NTP=<laptop address>` in `/etc/systemd/timesyncd.conf`, and `sudo systemctl restart systemd-timesyncd`.

On the laptop, `sudo chronyc clients` lists the computers taking their time from it.

chrony binds its server to the adapter when it starts. A USB Ethernet adapter plugged in after that is not served until chrony restarts: `sudo systemctl restart chrony`. (An adapter that is present but has no cable, or no address yet, is fine.)

## Accuracy, and calibrating it

About **±0.5 s**. That is plenty for Grafana, but not for timing laps. Firmware before 21 December 2026 copies the latest GPS time into the TimeAndFix message every `gps_update` ms (1000 by default, set in the board's `config.txt`), on a timer that is not lined up with the GPS second. (Newer firmware sends it as soon as the GPS second arrives, so the age is nearly the same each time: see [Telemetry/README.md](../Telemetry/README.md#gps-time).) The time is in whole seconds, so it is 0.1 to 1.5 s old when the message is sent. The receiver adds half a second, the average delay from the timer alone, and chrony evens out the rest over several messages. (The receiver's timestamps for the data in InfluxDB follow GPS time in the same way, adding the same half second and averaging over about 30 messages: see [Receiver/README.md](../Receiver/README.md#timestamps).)

What is left is a constant delay of typically 0.1 to 0.4 s: the GPS module sends the time a little after the second begins, and the radio takes a moment. To calibrate it, connect the laptop to the internet with the receiver running and the car's GPS having a fix. After about 10 minutes, run `chronyc sources`: the internet servers' offsets in the `Last sample` column show how far the GPS time is out. Put that number into the `offset 0.0` option of [20-telemetry-gps.conf](20-telemetry-gps.conf), run `sudo python3 gpstime/setup_chrony.py`, and check again: the servers' offsets should now be near 0. If they doubled instead, use the opposite sign.

For better accuracy, the board's firmware could send the GPS time as soon as each new GPS time sentence is read, rather than on a timer (about ±50 ms after calibrating). Wiring the GPS module's PPS (pulse per second) output to the board would do better still.

## In a VirtualBox VM

chrony must run where Grafana is viewed, as Grafana's "now" is that machine's clock. With the VM set up as in [SETUP.md](../SETUP.md) (Grafana opened in a browser inside the VM), that is the VM: run `setup_chrony.py` in the VM. Also stop the VirtualBox Guest Additions from setting the VM's clock from your computer's, or the two will fight. With the VM shut down, run this on your computer, the host (not in the VM), with your VM's name:

```shell
VBoxManage setextradata "<VM name>" "VBoxInternal/Devices/VMMDev/0/Config/GetHostTimeDisabled" 1
```

(Set it back to `0` to undo it.)

The VM's network adapter looks like a wired Ethernet adapter (e.g. `enp0s3`), so the set-up serves the time on it. With VirtualBox's default NAT networking, no other computer can reach it, so that does nothing; use `--no-server` if you prefer, or a bridged adapter if other computers should take their time from the VM.

## Troubleshooting

| Problem | What to check |
|---|---|
| Receiver says `there is no chrony GPS socket /run/chrony.telemetry.sock` | chrony is not set up, or not running: run `sudo python3 gpstime/setup_chrony.py`; check `systemctl status chrony` |
| `chrony is not reading /run/chrony.telemetry.sock` | chrony was stopped after creating the socket: `sudo systemctl restart chrony` |
| `no permission to write to /run/chrony.telemetry.sock` | `sudo chmod 666 /run/chrony.telemetry.sock` (chrony normally creates it writable by everyone) |
| `setup_chrony.py` warns that chrony has not created the socket | `journalctl -u chrony -n 50`. On Ubuntu, check AppArmor allowed it: `sudo dmesg \| grep -i apparmor \| grep chrony` |
| `GPS` stays `#?` in `chronyc sources` | Is the receiver running, with `true` at the clock question? Does the car's GPS have a position fix (Telemetry Board, GPS fix)? |
| `GPS` shows `#x` (rejected), or chrony stays on the internet servers after a radio dropout | Set up before December 2026, with the internet servers marked `trust`: run `sudo python3 gpstime/setup_chrony.py` again. Otherwise the GPS time disagrees with them by more than both their error allowances: calibrate the `offset` (see above) |
| Another computer cannot get the time from the laptop | Is it on the wired network (not Wi-Fi)? `sudo chronyc clients` on the laptop: is it listed? Is `30-telemetry-server.conf` there, with the right adapter? (`setup_chrony.py` says which adapter, or why none.) A USB adapter plugged in after chrony started: `sudo systemctl restart chrony`. If ufw is active: `sudo ufw status verbose` should show the `telemetry chrony NTP server` rules |
| Other computers cannot reach Grafana since ufw was enabled | Not caused by the set-up, which only adds NTP rules: `sudo ufw allow 3000/tcp` |
| The laptop clock is still out | `chronyc tracking` shows what chrony is doing. `Leap status : Not synchronised` means it has no usable source yet |

## Files

| File | What it is |
|---|---|
| [setup_chrony.py](setup_chrony.py) | Sets chrony up for GPS time, and as a time server on the wired Ethernet adapter (`--ethernet`, `--no-server`, `--dry-run`, `--undo`); tested by [Tests/test_setup_chrony.py](../Tests/test_setup_chrony.py) |
| [20-telemetry-gps.conf](20-telemetry-gps.conf) | chrony's GPS time source (copied to `/etc/chrony/conf.d/`), with each option explained |
| [../Receiver/gps_clock.py](../Receiver/gps_clock.py) | The receiver's side: reads the GPS time, works out the offset, sends chrony the samples; tested by [Tests/test_gps_clock.py](../Tests/test_gps_clock.py) |
