# AI Note Card — BLE + Wi-Fi protocol notes

Notes from interoperability testing on a generic **AI Note** recording card
(advertised as `AI Note <suffix>`, firmware `1.6.1`, SDK `0.3.0`). The device
is a BLE peripheral with a plain ASCII command protocol and a raw Opus live
stream; recordings are stored on the card and can be downloaded over the card's
own Wi-Fi AP.

No vendor firmware, app keys, or pairing secrets are included. Behaviour may
change with firmware. Use only with devices you own.

## 1. GATT

| Role | UUID | Properties |
|---|---|---|
| Primary service | `06068d0c-6b97-11ef-b864-0240ac120002` | — |
| Write (app → card) | `06068d1c-6b97-11ef-b864-0241ac120002` | Write Without Response |
| Notify (card → app) | `06068d2c-6b97-11ef-b864-0242ac120002` | Notify |
| Read | `06068d3c-6b97-11ef-b864-0243ac120002` | Read |
| Battery service | `0000180f-0000-1000-8000-00805f9b34fb` | Read + Notify (`00002a19-...`) |
| Second private service | `00239a6f-c616-89bb-3374-f05af588a7b3` | Unverified; likely OTA/child device. Do not touch. |

macOS negotiates a large MTU automatically; commands are short. No BLE
bonding, account, or vendor app is required for control or the live stream.

## 2. Frame format

ASCII, `#`-separated, one command per GATT write:

```
app → card:  *APP#<cmd>#<arg1>#<arg2>...#
card → app:  *DEV#<cmd>#<field1>#<field2>...#
```

There is no length field or CRC. The live audio stream is the exception:
`*DEV#stream#<n>#<len>#` followed by raw binary Opus bytes.

## 3. Commands

| Command | Purpose | Typical response |
|---|---|---|
| `*APP#battery#` | Battery | `*DEV#battery#0#0#<percent>#` |
| `*APP#version#` | Firmware / SDK | `*DEV#version#1.6.1#0.3.0#` |
| `*APP#switch#` | Status / mode | `*DEV#switch#0#` |
| `*APP#mem#` | Storage | `*DEV#mem#0#0#` then `*DEV#mem#<a>#<b>#` |
| `*APP#getlist#` | File list header | `*DEV#getlist#0#` + `*DEV#flist#<json_len>#<packets>#` |
| `*APP#listreq#0#<packet>#` | List chunk | `*DEV#listreq#<packet>#<len>#<crc>#<json chunk>` |
| `*APP#delfile#<sn>#<name>#` | Delete a card file | `*DEV#delfile#...` |
| `*APP#record#1#0#0#` | Start live recording | `*DEV#record#1#0#1#1#1#0#<n>#<hex>.raw#` |
| `*APP#record#3#0#0#` | Stop recording | `*DEV#record#3#...` (may repeat) |
| `*APP#record#0#0#0#` | Query recording state | `*DEV#record#0#...` |
| `*APP#record#2#0#0#` | Pause / stop stream | `*DEV#record#2#...` |
| `*APP#rtc#<unix>#` | Set clock | `*DEV#rtc#...` |
| `*APP#ostype#0#` | Platform type | `*DEV#ostype#` |
| `*APP#authsn#` | Read serial/auth info | `*DEV#authsn#<sn>#<mac-like>#<6B hex>#<sn2>#` |

`record` takes three integer parameters (command `0..3`, mode `0..2`, quality
`0..2`). `1` starts, `3` stops, `2` pauses the live stream. The card normally
creates a raw Opus file on the card for each recording.

Some firmware also exposes `*APP#appkey#`, `*APP#sdkkey#`, and `*APP#algkey#`
for vendor authorization. They are not needed for the operations in this
document, and no keys are distributed with this project.

## 4. Live audio

After `*APP#record#1#0#0#`, the card pushes roughly 50 notifications/second:

```
*DEV#stream#80#80#<80 bytes Opus>
```

- Opus TOC `0xBC`: CELT wideband, 20 ms, stereo bit set.
- Decode: 48 kHz, 2 channels, 960 samples per packet, ~32 kbps.
- Wrapping the packets in an Ogg Opus container with a 16-byte `OpusHead`
  (version 1, channels 2, pre-skip 312, input rate 48000) and an `OpusTags`
  page makes the stream decodable by ffmpeg.
- The BLE connection is closed by the card after roughly 20 seconds. Live
  audio is a preview; long meetings should be recorded on the card itself and
  downloaded later.

## 5. Card file list

The card exposes its recordings as JSON split over BLE notifications.

1. Send `*APP#getlist#`.
2. The card returns `*DEV#getlist#0#` and `*DEV#flist#<json_len>#<packets>#`.
   An empty card returns `flist#0#1#` (treat `json_len == 0` as no files).
3. Request packet 1 through `<packets>`:
   `*APP#listreq#0#<packet>#`.
4. Each response is `*DEV#listreq#<packet>#<len>#<crc>#<json chunk>`.
   Concatenate the chunks in packet order until `<json_len>` bytes are present.
5. Parse the JSON array. Each entry looks like:

```json
{
  "sn": 4,
  "name": "1a2b3c.raw",
  "size": 85600,
  "scene": 0,
  "start_time": 1795845327,
  "end_time": 1795845349,
  "crc": "3056619267",
  "frame_size": 80
}
```

The file is a raw Opus packet stream: `size / frame_size` packets, each
`frame_size` bytes (80 in the tested firmware).

Delete with `*APP#delfile#<sn>#<name>#`. Deleting is permanent.

## 6. Wi-Fi file download (V2 `filect`)

The tested firmware does **not** return file data for `*APP#opusfile#`; it uses
the V2 `filecmd` + `filect` channel over the card's Wi-Fi AP.

### 6.1 Start the AP

Send over BLE:

```
*APP#wifi#1#
```

The card replies with fields:

```
*DEV#wifi#1#<card_ip>#<card_port>#<client_ip>#<client_port>#<ssid>#<password>#
```

Typical values: card `192.168.4.1:9527`, client `192.168.4.2`, client port
`8936`, SSID starting with `AINote_`. The password is device-specific and is
not included in this repository. The BLE link disconnects when the AP starts.

### 6.2 Join from macOS

`wifi_helper.swift` uses CoreWLAN to join the AP and waits for a
`192.168.4.x` address. `networksetup` is unreliable for this on recent macOS.
After the transfer, power-cycle Wi-Fi with CoreWLAN to rejoin the previous
network, then send `*APP#wifi#0#` over BLE to turn the card AP off.

### 6.3 Download a file

Open TCP `card_ip:card_port`. Send:

```
*APP#filecmd#1#                  # READY
*APP#filect#0#<sn>#1#0#0#        # current packet is 1-based
```

The card replies with one or more frames:

```
*DEV#filect#<sn>#<total>#<current>#<len>#<crc>#<data>
```

- `<current>` is 1-based.
- Each frame carries up to 32,000 bytes of the raw Opus file.
- The card may send all frames in one burst after the first request. Read
  frames until the accumulated data reaches the file `size` (or until
  `current == total`).
- If the card sends one frame per request, request the next packet with the
  next `current`.
- Finish with `*APP#filecmd#0#` (STOP), close TCP, restore Wi-Fi, then
  `*APP#wifi#0#` over BLE.

The concatenated data is the `.raw` Opus packet stream. Split it into
`frame_size` bytes and wrap in Ogg Opus (see §4), then decode to WAV.

## 7. Safety

- Do **not** send `*APP#format#`, `*APP#ota#`, or `*APP#upgrade#`; they can
  erase storage or brick the device.
- The second private service `00239a6f-...` is unverified; leave it alone.
- Recording and transcription may be subject to consent/privacy laws.
- This is an independent interoperability project, not affiliated with any
  vendor. No vendor firmware, keys, or proprietary code is distributed.
