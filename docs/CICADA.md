# Cicada (知了) integration

The console saves card exports into the `录音文件/` subfolder of Cicada's
export folder, opens the resulting WAV in Cicada, or bridges the card's live
audio into Cicada as a virtual microphone (demo-only; see below).

## Recordings folder

`note_card_ui.py` resolves the recordings directory with:

```bash
defaults read com.wquguru.cicada exportFolder
```

If the value is set, exports and short recordings go into `录音文件/` inside
that folder; otherwise the app uses `recordings/` next to its own files.
Cicada's Markdown notes stay in the export folder itself. The console only
lists files whose names start with `note-` or `card-`.

## Open a recording in Cicada

- Click **知了** next to a recording in the console, or
- `open -a Cicada /path/to/file.wav`

Cicada imports the WAV, transcribes and summarizes it, and exports Markdown
according to its own export settings.

Card exports are opened in Cicada automatically. After the card AP is off and
the Mac's Wi-Fi is restored, the console opens each exported WAV with
`open -a Cicada`, so the import and transcription start automatically.

## Live microphone bridge

- Install [BlackHole 2ch](https://existential.audio/blackhole/).
- Tick **实时虚拟麦克风** in the console. The app decodes the card's BLE Opus
  stream and writes PCM to `BlackHole 2ch`.
- In Cicada choose `BlackHole 2ch` as the microphone.

The card's BLE live stream is limited to roughly 20 seconds, so the live
bridge is demo-only and not usable for meetings. For real recordings, use the
card's own button and the Wi-Fi export; the resulting WAV can be opened in
Cicada normally.
