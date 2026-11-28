# Cicada (知了) integration

The console can save card exports into Cicada's export folder, open the
resulting WAV in Cicada, or bridge the card's live audio into Cicada as a
virtual microphone.

## Recordings folder

`note_card_ui.py` resolves the recordings directory with:

```bash
defaults read com.wquguru.cicada exportFolder
```

If the value is set, exports and short recordings go directly into that folder;
otherwise the app uses `recordings/` next to its own files. Audio and Cicada's
Markdown notes can share the folder; the console only lists files whose names
start with `note-` or `card-`.

## Open a recording in Cicada

- Click **知了** next to a recording in the console, or
- `open -a Cicada /path/to/file.wav`

Cicada imports the WAV, transcribes and summarizes it, and exports Markdown
according to its own export settings.

The **自动交给知了** toggle also applies to card exports. After the card AP is
off and the Mac's Wi-Fi is restored, the console opens each exported WAV with
`open -a Cicada`, so the import and transcription start automatically.

## Live microphone bridge

- Install [BlackHole 2ch](https://existential.audio/blackhole/).
- Tick **实时虚拟麦克风** in the console. The app decodes the card's BLE Opus
  stream and writes PCM to `BlackHole 2ch`.
- In Cicada choose `BlackHole 2ch` as the microphone.

The card's BLE live stream is limited to roughly 20 seconds. For meetings,
record on the card itself and use the Wi-Fi export; the resulting WAV can be
opened in Cicada normally.
