# AI Note Card Console

A local macOS web console for the generic **AI Note** BLE recording-card family
(cards advertising as `AI Note <suffix>`, NvEasy BLE SDK). It talks to the card
directly over BLE, records live Opus, browses/deletes recordings on the card,
downloads them over the card's Wi-Fi AP, converts to Ogg/WAV, and hands the WAV
to Cicada (知了) for transcription and summaries.

This is an independent interoperability project. It is **not affiliated with,
endorsed by, or supported by** any card vendor. No vendor firmware, account,
app key, or pairing secret is included. Use it only with devices you own, and
follow the recording/privacy laws that apply to you.

## Features

- Connect to any card advertising `AI Note ...`
- Battery, firmware, storage, BLE log
- Live Opus stream (≈20 s session limit), Ogg + 16 kHz WAV export
- Card file browser: list, inspect metadata, delete, batch delete, CSV export
- Download card `.raw` files over the card's Wi-Fi AP using the V2 `filect`
  protocol, convert to Ogg/WAV
- Cicada integration: save into Cicada's export folder and open in Cicada
- Optional live bridge: decoded card audio → `BlackHole 2ch` → Cicada live mic
- Recordings list with play / open in Cicada / reveal in Finder / delete

## Hardware

Tested on the generic **AI Note** recording card family:

- BLE advertised name: `AI Note <suffix>` (unit-specific suffix)
- BLE service: `06068d0c-6b97-11ef-b864-0240ac120002`
- Firmware `1.6.1` / SDK `0.3.0`
- Audio: 80-byte Opus packets, 48 kHz, 2 ch, 20 ms, ~32 kbps live stream
- On-card files: raw Opus `.raw` files, downloadable over the card's Wi-Fi AP

Reported by the device (test unit):

- Radio: MediaTek **MT6631** Wi-Fi/BT combo (from the paired phone's Bluetooth
  stack); BLE LE; 2.4 GHz Wi-Fi AP for file transfer
- Storage: `61,076,480` reported units; likely KiB, i.e. 64 GB-class. The test
  unit was nearly full.
- Battery: rechargeable; reports 70–80%; capacity is not exposed by the protocol
- Microphone: 48 kHz stereo Opus stream; low gain observed; mic count is not
  exposed by the protocol
- Main SoC / RAM: not exposed by the protocol; a teardown is required
- Firmware `1.6.1` / SDK `0.3.0`

The same hardware family is sold under different brands. This project
deliberately uses the generic `AI Note` name and does not depend on a vendor
app.

## Requirements

- macOS 14 or newer (CoreWLAN and `launchd` are used)
- Python 3.11+ (tested with 3.15)
- `ffmpeg` and `libopus`:
  ```bash
  brew install ffmpeg opus
  ```
- Xcode Command Line Tools (`swift`) for the Wi-Fi join helper
- Optional: [BlackHole 2ch](https://existential.audio/blackhole/) for the live
  Cicada microphone bridge
- Optional: Cicada (知了) for transcription

## Install and run

```bash
git clone https://github.com/aiist007/ai-note-card-console.git
cd ai-note-card-console
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python note_card_ui.py
```

Open <http://127.0.0.1:8765>. You can also double-click
`note-card-console.command` after making it executable:

```bash
chmod +x note-card-console.command
```

If the card is currently connected to the vendor phone app, disconnect it
there (or turn off the phone's Bluetooth) first; the card stops advertising
while the phone holds it.

## Card Wi-Fi export

1. In **卡上录音**, tick one or more files and click **导出音频**.
2. The app asks the card to start its own Wi-Fi AP (`*APP#wifi#1#`) and reads
   the AP SSID/password from the BLE response.
3. `wifi_helper.swift` joins that AP with CoreWLAN and waits for
   `192.168.4.x`.
4. It opens TCP `192.168.4.1:9527`, sends `filecmd#1` (READY), then
   `*APP#filect#0#<sn>#1#0#0#`.
5. It concatenates the `*DEV#filect#...` data frames until the file size is
   reached, converts the raw Opus packets to Ogg + 16 kHz mono WAV, restores
   the Mac's Wi-Fi, and turns the card AP off (`*APP#wifi#0#`).

The Mac's internet is unavailable while the card AP is joined. The UI is served
on `127.0.0.1`, so the page itself stays reachable. The app restores Wi-Fi when
it finishes. If an export fails while the card AP is on and the card's BLE
disappears, wait for the AP to time out or power-cycle the card.

## Cicada (知了)

- The recordings directory defaults to Cicada's export folder:
  `defaults read com.wquguru.cicada exportFolder`, with `recordings/` as the
  fallback. Exported audio and Cicada's Markdown notes can live in the same
  folder.
- In the recordings list, click **知了** to open a WAV in Cicada; Cicada imports,
  transcribes, summarizes, and exports Markdown.
- **Automatic import after card export:** the **自动交给知了** toggle also
  applies to card exports. Once the card AP is off and the Mac's Wi-Fi is
  restored, the console runs `open -a Cicada <exported.wav>` for each selected
  file; Cicada imports, transcribes, summarizes, and exports Markdown.
- For live transcription, tick **实时虚拟麦克风** in the console, then choose
  `BlackHole 2ch` as the microphone in Cicada. The card's BLE live stream is
  limited to roughly 20 seconds, so for meetings record on the card itself and
  export afterwards.

## Limitations

- The card drops an idle BLE link after about 20 seconds. The live stream is a
  preview; long recordings should be made on the card (its own button/storage)
  and exported over Wi-Fi.
- The Wi-Fi export switches the Mac's Wi-Fi to the card AP for the duration.
- `filect`/`filecmd` behaviour is firmware-specific. Tested on firmware 1.6.1 /
  SDK 0.3.0.
- Never send `*APP#format#`, `*APP#ota#`, or `*APP#upgrade#`.

## Protocol

See [PROTOCOL.md](PROTOCOL.md) for the BLE commands, file-list format, Opus
stream, and the Wi-Fi `filect` download protocol. The notes were derived from
interoperability testing; no vendor code, firmware, or keys are distributed.

## 中文快速开始

```bash
brew install ffmpeg opus
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python note_card_ui.py
```

打开 <http://127.0.0.1:8765>，点「连接录音卡」。卡不能被手机 App 占用。
卡上录音可多选后「导出音频」，音频默认保存到知了的导出目录；导出的 WAV
可在「本机录音」里点「知了」打开。

## License

MIT. See [LICENSE](LICENSE).
