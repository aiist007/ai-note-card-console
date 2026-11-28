# AI Note Card Console

[English](#ai-note-card-console) · [中文](#中文说明)

A local macOS web console for the generic **AI Note** BLE recording-card family
(tested on firmware `1.6.1` / SDK `0.3.0`).
It talks to the card directly over BLE, browses and deletes recordings stored on
the card, downloads them over the card's own Wi-Fi AP, converts the raw Opus
audio to Ogg / 16 kHz WAV, and hands the WAVs to Cicada (知了) for transcription
and summaries. No vendor app, account, or pairing secret is required, and no
firmware flashing is involved.

**The card records; the Mac exports and transcribes.** The card's BLE live
stream is cut by its firmware after roughly 20 seconds, so the live recording UI
at the top of the console is a visual demo, not a usable recorder. Make real
recordings with the card's own button, then export them from the console.

This is an independent interoperability project. It is **not affiliated with,
endorsed by, or supported by** any card vendor. No vendor firmware, account, app
key, or pairing secret is included. Use it only with devices you own, and follow
the recording and privacy laws that apply to you.

## Screenshot

![AI Note Card Console](docs/screenshot.png)

The top recording UI is a visual demo; the card's BLE live stream is limited to
roughly 20 seconds. Real recordings are made on the card and exported from the
card table below. The device address and local recordings path are redacted in
this screenshot.

## Features

- Discover cards advertising `AI Note <suffix>` (tested on firmware 1.6.1 /
  SDK 0.3.0); show battery, firmware / SDK version, raw storage reading, and a
  BLE log.
- Card recording browser: name, start/end time, duration, size; select all /
  multi-select, delete one or many, export the list as CSV.
- Download card audio over the card's Wi-Fi AP using the V2 `filect` protocol;
  convert raw Opus packets to Ogg Opus and 16 kHz mono WAV.
- Save audio into `录音文件/` inside Cicada's export folder; Cicada's Markdown
  notes stay in the export folder itself.
- After a card export, open all just-exported WAVs in Cicada automatically
  (`open -a Cicada`), so Cicada imports, transcribes, summarizes, and writes
  Markdown without another click.
- In-page confirmation modal, post-delete verification, and serialized card
  operations (list / delete / export) to avoid overlapping BLE requests.
- Local recordings list: play, open in Cicada, reveal in Finder, delete.
- Demo-only short recording and BlackHole live bridge (see limitations).
- CLI for device info and live recording (`note_card_client.py`).

## How it works

- **BLE control**: plain ASCII frames, `*APP#<cmd>#...#` → `*DEV#<cmd>#...#`.
  No bonding, vendor app, or account is needed. Service
  `06068d0c-6b97-11ef-b864-0240ac120002`, write
  `06068d1c-6b97-11ef-b864-0241ac120002`, notify
  `06068d2c-6b97-11ef-b864-0242ac120002`. Battery uses the standard BLE
  service `0x180F` / `0x2A19`.
- **Live audio**: 80-byte Opus packets, 48 kHz, 2 channels, 20 ms per packet,
  about 32 kbps. The firmware drops the BLE link after roughly 20 seconds.
- **On-card files**: raw Opus `.raw` files. The list is fetched with
  `*APP#getlist#` plus paginated `*APP#listreq#`; deletion is
  `*APP#delfile#<sn>#<name>#`.
- **Wi-Fi download**: the card starts its own AP (`*APP#wifi#1#`), the Mac joins
  it with a small CoreWLAN helper (`wifi_helper.swift`), then speaks TCP
  `filecmd#1` + `filect` V2 on `192.168.4.1:9527`. The Mac's previous Wi-Fi is
  restored and the card AP is turned off afterwards.
- **Cicada hand-off**: exported WAVs are opened with `open -a Cicada` in one
  batch; Cicada imports them and writes Markdown to its configured export
  folder.

See [PROTOCOL.md](PROTOCOL.md) for the command list, file-list JSON, Opus
stream format, and the Wi-Fi `filect` exchange.

## Tested hardware

Tested on a generic **AI Note** card advertising `AI Note <suffix>`:

- Firmware `1.6.1` / SDK `0.3.0`.
- BLE control and live Opus stream verified.
- On-card `.raw` files, Wi-Fi AP, `filect` download, and deletion verified.
- The same hardware family is sold under different brands. There is no public
  spec sheet or teardown for this white-label unit.

What the protocol does **not** expose: main SoC, RAM, flash model, microphone
count, battery capacity (mAh), or Bluetooth version/PHY. The `*APP#mem#`
response returns two raw integers; their unit and semantics are undocumented and
were not confirmed, so do not treat them as a reliable free-space gauge.

The card's own firmware limits a BLE session to roughly 20 seconds. The vendor
phone app also uses segmented recording and merges the segments; long recording
is meant to happen on the card itself.

### Compatibility with other units

Only one unit has been tested: an AI Note card advertising `AI Note <suffix>`,
firmware `1.6.1` / SDK `0.3.0`. The `AI Note` name and NvEasy BLE SDK suggest a
shared OEM family, but white-label brands can change firmware, GATT UUIDs,
authentication, audio framing, and file-transfer commands. Looking identical is
not proof of compatibility.

Before relying on another unit, run:

```bash
.venv/bin/python note_card_client.py --info --name "AI Note"
```

and check:

- the BLE name starts with `AI Note`;
- the private service / write / notify UUIDs match the ones above (use a BLE
  scanner such as LightBlue or nRF Connect);
- `*APP#version#`, `battery`, `mem`, and `getlist` return `*DEV#...` replies;
- `*APP#record#1#0#0#` produces `*DEV#stream#` packets with 80-byte Opus frames;
- the card's Wi-Fi AP is `192.168.4.1:9527` and `filecmd#1` / `filect` works.

If any layer differs, the console needs a device profile; it is not a universal
tool for every white-label recorder.

## Requirements

- macOS 14 or newer (tested on macOS 27.3)
- Python 3.11+ (tested with 3.15)
- `ffmpeg` and `libopus`:

  ```bash
  brew install ffmpeg opus
  ```

- Xcode Command Line Tools (`swiftc`) for the Wi-Fi join helper
- Optional: [BlackHole 2ch](https://existential.audio/blackhole/) for the live
  bridge
- Optional: Cicada (知了) for transcription and summaries (a separate app; this
  project only calls `open -a Cicada`)

Allow Bluetooth access when macOS asks (System Settings → Privacy & Security →
Bluetooth).

## Install and run

```bash
git clone https://github.com/aiist007/ai-note-card-console.git
cd ai-note-card-console
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python note_card_ui.py
```

Open <http://127.0.0.1:8765>. You can also run the launcher:

```bash
chmod +x note-card-console.command
./note-card-console.command
```

If the card is currently held by the vendor phone app, disconnect it there or
turn off the phone's Bluetooth; the card stops advertising while the phone holds
it. Keep the Mac awake during long exports (`caffeinate -dimsu` helps).

## Usage

1. Click **连接录音卡** (connect) and then **刷新卡上列表** (refresh list).
2. Tick one or more card recordings and click **导出音频** (export audio).
3. Confirm in the in-page dialog. The Mac briefly joins the card's Wi-Fi AP, so
   internet access is unavailable during the export.
4. The app downloads the `.raw` files, writes Ogg + 16 kHz WAV into
   `录音文件/`, restores Wi-Fi, and opens the new WAVs in Cicada.
5. Cicada imports, transcribes, and summarizes them, and writes Markdown into
   its export folder.
6. To delete, use the row **删除** button or select several rows and use
   **批量删除**. The app re-reads the card list afterwards and warns if a file
   is still present.

## Where files go

```text
$(defaults read com.wquguru.cicada exportFolder)/录音文件   # audio
$(defaults read com.wquguru.cicada exportFolder)            # Cicada Markdown
```

If Cicada's export folder is not configured, the app falls back to
`recordings/` next to its own files. The recordings list only shows audio files
whose names start with `note-` or `card-`; Markdown notes are left alone.

## Card Wi-Fi export

1. The console asks the card to start its AP (`*APP#wifi#1#`) and reads the
   SSID/password from the BLE response.
2. `wifi_helper.swift` joins that AP with CoreWLAN and waits for `192.168.4.x`.
3. It opens TCP `192.168.4.1:9527`, sends `filecmd#1` (READY), then
   `*APP#filect#0#<sn>#1#0#0#`.
4. It concatenates the `*DEV#filect#...` data frames until the file is complete.
5. The raw Opus packets become Ogg + 16 kHz mono WAV; the Mac's Wi-Fi is
   restored and the card AP is turned off (`*APP#wifi#0#`).

If an export fails while the card AP is on and the card's BLE disappears, wait
for the AP to time out or power-cycle the card.

## Limitations and safety

- The BLE link is dropped by the card after roughly 20 seconds. The live
  recording UI and BlackHole bridge are demo-only; do not use them for meetings.
- Wi-Fi export temporarily disconnects the Mac from its normal network. The UI
  itself stays reachable on `127.0.0.1`.
- `filect` / `filecmd` behaviour is firmware-specific. Tested on firmware
  1.6.1 / SDK 0.3.0.
- The card is not a USB mass-storage device and not a CoreAudio input; Finder
  cannot browse it. All access goes through BLE and the card's Wi-Fi AP.
- The microphone gain is low; speak close to the card for better transcription.
- Deleting card files may not immediately change the raw `mem` reading. Do not
  treat that reading as a free-space gauge.
- **Never send `*APP#format#`, `*APP#ota#`, or `*APP#upgrade#`.** They are not
  implemented here and can brick the card.

## Troubleshooting

- **Card not found**: the vendor phone app is probably holding the BLE link.
  Disconnect it there, turn off the phone's Bluetooth, or move the card closer.
- **`No route to host` / AP not found**: retry the export. If the card AP is
  stuck and BLE is gone, power-cycle the card and try again.
- **Cicada does not open**: verify `open -a Cicada /path/to/file.wav` works and
  that Cicada is installed.
- **Clicks do nothing**: hard-refresh the page (Cmd+Shift+R). The console uses an
  in-page confirmation modal instead of native `confirm()`, which browsers can
  silently suppress after repeated dialogs.
- **Port already in use**: run `note_card_ui.py --port 8766`.

## CLI

```bash
# Device information
.venv/bin/python note_card_client.py --info

# Live recording (demo-only; the card drops the link after ~20 s)
.venv/bin/python note_card_client.py --record 10 --out memo.opus --wav
```

## 中文说明

这是一个 macOS 本地 Web 控制台，用来直连通用 **AI Note** 蓝牙录音卡：连卡、
查看/删除卡上录音、通过卡片 Wi-Fi 下载 `.raw`、转成 Ogg/16 kHz WAV，并交给
知了（Cicada）转写和总结。不需要官方 App、账号或配对密钥，也不需要刷固件。

**重要限制：顶部录音 UI 只是展示。** 卡片固件大约 20 秒就会断开 BLE 连接，
实时录音和 BlackHole 实时桥都不可用于长会议。正确用法是：用卡片上的按键独立
录音，再在控制台里选中录音点“导出音频”。

**兼容性：只验证过一台 AI Note 卡（固件 1.6.1 / SDK 0.3.0）。** 同类公版卡
即使外观相同，也可能使用不同固件、GATT UUID、鉴权、音频封装或文件传输命令。
换卡前先用 `note_card_client.py --info --name "AI Note"` 验证 version、getlist、
record，并用 BLE 扫描工具比对 service UUID；任何一层不匹配就需要适配，不能
直接认为通用。

**安装运行**

```bash
brew install ffmpeg opus
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python note_card_ui.py
```

打开 <http://127.0.0.1:8765>，允许 macOS 的蓝牙权限。卡被手机 App 占用时
Mac 扫不到，需要先在手机 App 里断开，或临时关掉手机蓝牙。

**导出目录**

- 音频：`知了导出目录/录音文件/`（`defaults read com.wquguru.cicada exportFolder`）
- 知了转写的 Markdown：知了导出目录本身（`Cicada/`）
- 未配置知了目录时，回退到程序目录下的 `recordings/`

**使用流程**

1. 连接录音卡 → 刷新卡上列表。
2. 勾选录音 → 导出音频 → 在页面内确认。
3. 导出期间 Mac 会临时切到卡片 Wi-Fi，短暂断网；完成后自动恢复。
4. 音频落到 `Cicada/录音文件/`，并自动用知了打开本次导出的所有 WAV。
5. 删除支持单条和批量；删除后程序会重新读取列表核对，没删掉会提示“删除未生效”。

**注意**

- 导出时断网是正常的，页面在 `127.0.0.1` 上不受影响。
- 不要把 `format` / `ota` / `upgrade` 命令发给卡片。
- 卡的麦克风增益偏低，录音时尽量靠近卡片。
- 卡上 `mem` 读数含义未确认，不要拿它判断剩余空间。

## License

MIT. See [LICENSE](LICENSE).
