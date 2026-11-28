#!/usr/bin/env python3
"""
AI Note Card — minimal BLE client.

Reverse-engineered 2026-11-28 on a generic "AI Note" card (firmware 1.6.1).
The card exposes a plain ASCII command protocol over BLE GATT; no vendor app,
account, pairing/bonding, or root is required for control and live audio.

Usage:
  python3 note_card_client.py --info
  python3 note_card_client.py --record 10 --out meeting.opus
  python3 note_card_client.py --record 10 --out meeting.opus --wav
  python3 note_card_client.py --record 10 --out meeting.opus --cicada

Dependency: pip install bleak
"""

import argparse
import asyncio
import struct
import subprocess
import sys
import time
from pathlib import Path

from bleak import BleakClient, BleakScanner

DEFAULT_NAME = "AI Note"
SERVICE = "06068d0c-6b97-11ef-b864-0240ac120002"
WRITE = "06068d1c-6b97-11ef-b864-0241ac120002"
NOTIFY = "06068d2c-6b97-11ef-b864-0242ac120002"

STREAM_PREFIX = b"*DEV#stream#"
START_RECORD = b"*APP#record#1#0#0#"
STOP_RECORD = b"*APP#record#3#0#0#"

# Opus stream observed on this card: 80-byte packets, 20 ms, 48 kHz, 2 ch.
OPUS_PACKET_BYTES = 80
OPUS_FRAME_SAMPLES = 960  # 20 ms at 48 kHz
OPUS_CHANNELS = 2
OPUS_PRE_SKIP = 312


def ogg_crc32(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if (crc & 0x80000000) else ((crc << 1) & 0xFFFFFFFF)
    return crc


def ogg_page(serial: int, seq: int, granule: int, packets: list[bytes], header_type: int = 0) -> bytes:
    segments: list[int] = []
    payload = b""
    for packet in packets:
        n = len(packet)
        payload += packet
        while n >= 255:
            segments.append(255)
            n -= 255
        segments.append(n)
    if len(segments) > 255:
        raise ValueError("too many segments in one Ogg page")
    header = (
        b"OggS"
        + bytes([0, header_type])
        + struct.pack("<Q", granule)
        + struct.pack("<I", serial)
        + struct.pack("<I", seq)
        + b"\x00\x00\x00\x00"
        + bytes([len(segments)])
        + bytes(segments)
    )
    page = header + payload
    return page[:22] + struct.pack("<I", ogg_crc32(page)) + page[26:]


def write_ogg_opus(packets: list[bytes], path: Path, serial: int = 0x46494E4E) -> None:
    opus_head = (
        b"OpusHead"
        + bytes([1, OPUS_CHANNELS])
        + struct.pack("<H", OPUS_PRE_SKIP)
        + struct.pack("<I", 48000)
        + struct.pack("<h", 0)
        + bytes([0])
    )
    opus_tags = b"OpusTags" + struct.pack("<I", 8) + b"note-card" + struct.pack("<I", 0)
    out = ogg_page(serial, 0, 0, [opus_head], 2)
    out += ogg_page(serial, 1, 0, [opus_tags], 0)
    seq = 2
    granule = 0
    for i in range(0, len(packets), 50):
        chunk = packets[i : i + 50]
        granule += OPUS_FRAME_SAMPLES * len(chunk)
        out += ogg_page(serial, seq, granule, chunk, 0)
        seq += 1
    path.write_bytes(out)


class NoteCard:
    def __init__(self, client: BleakClient):
        self.client = client
        self.messages: list[bytes] = []
        self.stream_packets: list[bytes] = []
        self._capture_stream = False

    async def start(self) -> None:
        await self.client.start_notify(NOTIFY, self._on_notify)

    def _on_notify(self, _sender, data: bytearray) -> None:
        raw = bytes(data)
        if raw.startswith(STREAM_PREFIX):
            if self._capture_stream:
                parts = raw.split(b"#", 4)
                if len(parts) == 5:
                    self.stream_packets.append(parts[4])
            return
        self.messages.append(raw)
        print(f"RX {len(raw):3d}  {raw[:160]!r}")

    async def send(self, command: bytes | str, wait: float = 0.0) -> None:
        if isinstance(command, str):
            command = command.encode("ascii")
        print(f"TX {len(command):3d}  {command!r}")
        await self.client.write_gatt_char(WRITE, command, response=False)
        if wait:
            await asyncio.sleep(wait)

    async def record(
        self,
        seconds: float,
        out: Path,
        wav: bool,
        cicada: bool = False,
        cicada_app: str = "Cicada",
    ) -> None:
        self._capture_stream = True
        await self.send(START_RECORD, wait=0.5)
        started = time.monotonic()
        await asyncio.sleep(seconds)
        await self.send(STOP_RECORD)
        await asyncio.sleep(1.0)
        self._capture_stream = False

        if not self.stream_packets:
            raise RuntimeError("no *DEV#stream# packets received")
        write_ogg_opus(self.stream_packets, out)
        duration = len(self.stream_packets) * 0.020
        print(f"\nSaved {len(self.stream_packets)} Opus packets ({duration:.2f} s) -> {out}")

        need_wav = wav or cicada
        if need_wav:
            wav_path = out.with_suffix(".wav")
            try:
                subprocess.run(
                    ["ffmpeg", "-hide_banner", "-v", "error", "-y", "-i", str(out), str(wav_path)],
                    check=True,
                )
                print(f"Converted -> {wav_path}")
                if cicada:
                    subprocess.run(["open", "-a", cicada_app, str(wav_path)], check=True)
                    print(f"Opened in {cicada_app}; it will import, transcribe and summarize.")
            except Exception as exc:
                print(f"WAV/Cicada step failed: {exc}", file=sys.stderr)
        _ = started


async def find_card(name: str, timeout: float = 12.0):
    def match(device, adv):
        return (device.name or "").startswith(name)

    device = await BleakScanner.find_device_by_filter(match, timeout=timeout)
    if not device:
        raise RuntimeError(f"device {name!r} not found; is it connected to another phone?")
    return device


async def main() -> None:
    parser = argparse.ArgumentParser(description="AI Note Card BLE client")
    parser.add_argument("--name", default=DEFAULT_NAME, help="BLE advertised name prefix")
    parser.add_argument("--info", action="store_true", help="query device information")
    parser.add_argument("--record", type=float, metavar="SECONDS", help="record live audio")
    parser.add_argument("--out", type=Path, default=Path("note-card-recording.opus"))
    parser.add_argument("--wav", action="store_true", help="also convert to WAV with ffmpeg")
    parser.add_argument("--cicada", action="store_true", help="open the WAV in Cicada (知了) after recording")
    parser.add_argument("--cicada-app", default="Cicada", help="Cicada app name for open -a")
    args = parser.parse_args()

    if not args.info and args.record is None:
        parser.error("use --info and/or --record SECONDS")

    device = await find_card(args.name)
    print(f"Found {device.name!r} ({device.address})")
    async with BleakClient(device) as client:
        print(f"Connected; MTU={getattr(client, 'mtu_size', '?')}")
        card = NoteCard(client)
        await card.start()
        await asyncio.sleep(0.5)

        if args.info:
            for command in (
                "*APP#battery#",
                "*APP#version#",
                "*APP#switch#",
                "*APP#mem#",
                "*APP#getlist#",
            ):
                await card.send(command, wait=0.7)

        if args.record is not None:
            await card.record(args.record, args.out, args.wav, args.cicada, args.cicada_app)


if __name__ == "__main__":
    asyncio.run(main())
