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
| `poll_seconds` | How often to read the base |
| `resolve_timeout`, `packet_timeout` | How long to wait, in seconds |

## MQTT topics

| Topic | Payload |
| --- | --- |
| `bfour/<device_id>/ch<n>/state` | Temperature, one decimal place |
| `bfour/<device_id>/attributes` | JSON with every channel and the time |
| `bfour/<device_id>/availability` | `online` or `offline`, retained |
| `homeassistant/sensor/<device_id>_ch<n>/config` | Discovery config |

## The packet format

The base sends 16-bit big-endian values in tenths of a degree Celsius.

| Bytes | Meaning |
| --- | --- |
| 0-1 | Header, always `55 00` |
| 2-3 | Channel 1 |
| 4-5 | Channel 2 |
| ... | ... |

The value `FFFF` means no probe is fitted on that channel.

## Notes

- The base allows one Bluetooth link at a time. Close the BFOUR phone app while
  this runs, or the connect step will fail.
- Only one program can scan for Bluetooth devices at a time. This bridge scans
  only when it needs to find the base, then connects straight to the address.
- `bluetooth.channels` must match reality. If it is set too high, the decoder
  waits for bytes that never come. Set it to the channel count the base shows.

## Credits

The packet layout and the service and characteristic UUIDs follow the community
work in [evilpig/ha-bfour-bt5](https://github.com/evilpig/ha-bfour-bt5), which
is a Home Assistant integration for the same device family.

## Licence

MIT. See [LICENSE](LICENSE).
