# OvenThermometer

Read a BFOUR wireless meat thermometer over Bluetooth LE on this machine, and
publish the temperatures to MQTT so Home Assistant picks them up.

The base station sits outside the oven and holds the Bluetooth link. The probe
goes in the food. Nothing here talks to the BFOUR phone app or to any cloud
service.

## How it fits together

```
  probe in the food
        |
        |  433MHz-ish radio, built into the product
        v
  BFOUR base  --- Bluetooth LE --->  this machine  --- MQTT --->  Home Assistant
     (outside the oven)              (BlueZ, one dongle)
```

## What it does

- Connects to the base, waits for one temperature packet, then disconnects.
  That keeps the Bluetooth adapter free for other programs between reads.
- Decodes the packet and publishes one MQTT topic per probe channel.
- Publishes Home Assistant auto-discovery, so the sensors appear by themselves.
- Publishes `offline` as a last will, so Home Assistant knows if this stops.
- Says `online` again as soon as a base that had gone quiet answers, and puts
  the base's screen unit and target back, so a base that has been switched off
  and on does not leave the entities unavailable.
- Carries the base's cooking target and alarm sound, so Home Assistant can set
  the target, turn the alarm on or off, and see when the target is reached.
- Tells the base to sound its alarm when a probe actually reaches the target.
  The base beeps once per change to audible, so a crossing is a run of beeps
  rather than one, and the run repeats every minute while the probe stays at
  or above the target.
- Keeps running when the Bluetooth plumbing breaks underneath it. A scan that
  fails because the D-Bus socket to BlueZ closed is treated as a missed
  reading and retried, rather than ending the run.

## Home Assistant entities

Discovery creates these by themselves. All four belong to one device.

| Entity | Type | What it does |
| --- | --- | --- |
| `Probe 1` (one per channel) | sensor | The probe temperature in °C |
| `Target temperature` | number | Sets the cooking target on the base, in whole °C |
| `Alarm sound` | switch | Mutes or unmutes the base's alarm |
| `Display unit` | select | Sets the base's screen to °C or °F |
| `Target reached` | binary sensor | `on` while a probe is at or past the target |

The base shows the target on its own screen, so a change from Home Assistant is
visible there. The base never reports its target or its alarm setting back over
Bluetooth, so this bridge keeps the last values it wrote in `state.json`
(gitignored) and republishes them rather than guessing.

Every setting is written the same way: one Bluetooth link carrying the screen
unit, then the target it governs, then the alarm sound. That happens at
start-up, so the base always matches Home Assistant after a restart, and again
after each change from Home Assistant.

`Target reached` mirrors the reading, so an automation can use it instead of
listening for the base's beep. It is only a mirror: it does not sound the alarm
itself, the base does that from its own target.

## Hardware

- BFOUR BF-30 (also sold as "Grill BT5.0" family). Other models in that family
  may work, but the channel count has to match what the base sends.
- Any Bluetooth LE adapter the machine already has. A Bluetooth 4.0 or newer
  dongle is enough.

## Requirements

- Linux with BlueZ running (`systemctl status bluetooth`)
- Python 3.11 or newer
- An MQTT broker, and Home Assistant with the MQTT integration set up

## Install

```bash
cd ~/git/OvenThermometer
make venv
cp config.yaml.template config.yaml
make discover          # scan for the base and note its address
$EDITOR config.yaml    # paste the address into bluetooth.address
make once              # one reading, printed, to prove it works
```

`make discover` prints every Bluetooth LE device it can see, strongest first.
The base advertises as `Grill BT5.0`.

Then run it as a user service, the same way the other bridges on this machine
are run:

```bash
make install-service
make status
make logs
```

## Configuration

`config.yaml` is gitignored, so your broker details and address stay local.
`config.yaml.template` is the committed copy to start from.

| Key | Meaning |
| --- | --- |
| `mqtt.broker`, `mqtt.port` | Where to publish |
| `mqtt.base_topic` | Prefix for the topics this bridge uses |
| `mqtt.discovery_prefix` | Home Assistant discovery prefix |
| `bluetooth.address` | MAC of the base |
| `bluetooth.channels` | How many probe channels the base sends |
| `device.*` | The name, model and manufacturer Home Assistant shows |
| `cooking.target_c` | Seeds the target in Home Assistant, in whole °C |
| `cooking.alarm_sound` | Seeds the alarm switch in Home Assistant |
| `cooking.alarm_beeps` | How many beeps a crossing is worth (6) |
| `cooking.alarm_beep_gap` | Seconds between those beeps (1.0) |
| `cooking.alarm_repeat_seconds` | Repeat the beeps this often while at the target (60, 0 = never) |
| `poll_seconds` | How often to read the base |
| `resolve_timeout`, `packet_timeout` | How long to wait, in seconds |

## MQTT topics

| Topic | Payload |
| --- | --- |
| `bfour/<device_id>/ch<n>/state` | Temperature, one decimal place |
| `bfour/<device_id>/attributes` | JSON with every channel and the time |
| `bfour/<device_id>/target/state` | The target written to the base, whole °C |
| `bfour/<device_id>/target/set` | Set the target (this bridge listens) |
| `bfour/<device_id>/alarm/state` | `ON` or `OFF` for the base's alarm |
| `bfour/<device_id>/alarm/set` | Set the alarm sound (this bridge listens) |
| `bfour/<device_id>/unit/state` | `C` or `F`, the base screen's unit |
| `bfour/<device_id>/unit/set` | Set the base's screen unit (this bridge listens) |
| `bfour/<device_id>/target_reached/state` | `ON` once a probe is at the target |
| `bfour/<device_id>/availability` | `online`, or `offline` after two missed reads and as the last will |
| `homeassistant/<component>/<device_id>_<suffix>/config` | Discovery config |

## Commanding the base

Commands the base accepts are five bytes or fewer, written to the write
characteristic. The layout follows
[wizbowes/BFour-ESPHome](https://github.com/wizbowes/BFour-ESPHome), which
documents it for the BF-60; the BF-30 takes the same commands.

| Bytes | Meaning |
| --- | --- |
| `55 01 01` / `55 01 00` | Show Celsius / Fahrenheit on the base |
| `55 02 <probe> <hi> <lo>` | Set a probe's target, in the screen's unit |
| `55 0f 00` / `55 0f 01` | Alarm audible / alarm muted |
| `55 04 00` | Keep-alive, every few minutes while a link is held open |

The unit matters more than it looks, and it was measured on a BF-30 rather than
assumed:

- The temperature the base **reports** is always tenths of a degree Celsius,
  whatever its screen shows. Switching the screen to °F left the notification
  frame reporting the same Celsius number.
- The target it **accepts** is read in whatever unit its screen shows. With the
  screen in °F, writing `55 02 01 00 31` set a 49 °F target (9.4 °C), and the
  base tripped its alarm at once because the probe was well above that.

So the bridge keeps Home Assistant in Celsius and converts for the base: a
49 °C target on a Fahrenheit screen is sent as 120. It writes the screen unit
first in the same link, so the target is always read in the unit the bridge
thinks it is.

The alarm byte is a **mute** flag, so it reads backwards: `00` is the audible
value. The reference writes `55 0f 01` on its "alarm sound" switch, which mutes
the base. This bridge flips the byte, so its `Alarm sound` switch means what it
says — and it writes `01` then `00` rather than `00` alone, because the base
only acts on a **change**: a repeated `00` does nothing, which is how a trip can
show on the display with no sound at all.

So a 49 °C target on probe 1 is `55 02 01 00 31`. This bridge connects, writes,
and disconnects, the same way a read does, so it never needs the keep-alive.
The same command can be sent by hand:

```bash
make set-target C=49      # or: venv/bin/python -m bfour_thermometer.main --set-target 49
```

## What the base does not report

- **No battery level.** Its Bluetooth services are the vendor `FFB0` service,
  the Nordic DFU service and the standard ones; there is no battery service,
  and the temperature packet carries only probe slots. Battery shows on the
  base's own screen, and in the BFOUR app, and nowhere else. So there is no
  battery entity here, by design rather than by omission.
- **No target read-back.** The target and alarm are write-only, which is why
  `state.json` exists.

## The packet format

The base sends 16-bit big-endian values in tenths of a degree Celsius.

| Bytes | Meaning |
| --- | --- |
| 0-1 | Header, always `55 00` |
| 2-3 | Channel 1 |
| 4-5 | Channel 2 |
| ... | ... |

The value `FFFF` means no probe is fitted on that channel. The BF-30 sends a
fixed 15-byte packet: the header, six channel slots, and one spare byte at the
end that stays at `FF`. Only `bluetooth.channels` slots are decoded, so a spare
byte or an extra empty slot is ignored.

## Notes

- The base allows one Bluetooth link at a time. Close the BFOUR phone app while
  this runs, or the connect step will fail.
- Only one program can scan for Bluetooth devices at a time. This bridge scans
  only when it needs to find the base, then connects straight to the address.
- `bluetooth.channels` must match reality. If it is set too high, the decoder
  waits for bytes that never come. Set it to the channel count the base shows.
- The base only sounds when the alarm flag **changes** to audible, and it beeps
  once per change. Writing the audible value again while it already holds it
  does nothing, and a trip the base did not start itself makes no sound at all.
  So a crossing is sent as a run of muted/audible pairs, and repeated every
  `alarm_repeat_seconds` while a probe stays at or above the target.
- The base's front button is not visible over Bluetooth, so the way to stop the
  alarm is the `Alarm sound` switch in Home Assistant, or raising the target.
  Turning the switch off writes the muted value and stops the repeats.
- The keep-alive command is only needed while a link is held open. This bridge
  connects, reads or writes, and disconnects, so it never sends one.
- The base sometimes closes a new link before it sends anything, most often
  just after a command was written to it. The bridge tries once more before it
  counts that as a missed reading.
- Two missed reads in a row mean the base is away, and the bridge says
  `offline`. Nothing else can undo that: a broker does not republish what it
  already holds, so the bridge says `online` itself as soon as the base answers
  again. Without that the entities stay unavailable however well the readings
  are going.
- A base that has been switched off and on has forgotten what it was told, so
  when a base that had gone quiet answers again the bridge puts the screen unit
  and the target back on it. It does not re-arm the alarm on the way back: the
  frame that changes the alarm to audible makes the base beep once, and a base
  coming back from the mains must not sound like a finished roast. The alarm is
  armed at start-up, whenever it is changed in Home Assistant, and by the alarm
  itself when a probe reaches the target. A muted alarm *is* re-sent on the way
  back, because muting makes no sound.
- The base is reached through BlueZ, which the bridge talks to over D-Bus. That
  socket can close while the machine is otherwise fine, and a call in flight
  then comes back as a plain `EOFError` out of dbus-fast rather than as an error
  about Bluetooth. Nothing in the loop used to catch it, so the bridge died,
  systemd started it again five seconds later, and the first scan of the new run
  hit the same broken socket: a crash loop every few seconds until the socket
  came back. Every one of the live crashes happened there, on the settings write
  that runs before the first reading. Now every such error that comes out of a
  scan, a connect, a read or a write is reported as a failed reading and retried
  on the next poll, and an error the reader has never seen is logged with its
  traceback and counted as a miss rather than ending the run.

## Credits

The packet layout and the service and characteristic UUIDs follow the community
work in [evilpig/ha-bfour-bt5](https://github.com/evilpig/ha-bfour-bt5), which
is a Home Assistant integration for the same device family. The commands the
base accepts come from
[wizbowes/BFour-ESPHome](https://github.com/wizbowes/BFour-ESPHome), an ESPHome
bridge for the BF-60 that writes the target and the alarm to the same service.

## Licence

MIT. See [LICENSE](LICENSE).
