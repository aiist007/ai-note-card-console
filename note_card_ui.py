#!/usr/bin/env python3
"""
AI Note Card — local control UI.

A single-file local web app: BLE control, live recording, archive to
Ogg/WAV, optional BlackHole bridge for Cicada (知了) live transcription.

Run:
  .venv/bin/python note_card_ui.py
Then open http://127.0.0.1:8765 (opened automatically).

Dependencies (installed in .venv):
  bleak, opuslib, sounddevice
System:
  ffmpeg, BlackHole 2ch (for the virtual microphone mode)
"""

from __future__ import annotations

import argparse
import array
import asyncio
import json
import math
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import opuslib
import sounddevice as sd
from bleak import BleakClient, BleakScanner

from note_card_client import (
    DEFAULT_NAME,
    NOTIFY,
    OPUS_CHANNELS,
    OPUS_FRAME_SAMPLES,
    START_RECORD,
    STOP_RECORD,
    STREAM_PREFIX,
    WRITE,
    write_ogg_opus,
)

ROOT = Path(__file__).resolve().parent


def _resolve_cicada_dir() -> Path | None:
    """Cicada's export folder: Markdown notes stay here."""
    try:
        proc = subprocess.run(
            ["defaults", "read", "com.wquguru.cicada", "exportFolder"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        value = proc.stdout.strip()
        if value:
            return Path(value).expanduser()
    except Exception:  # noqa: BLE001
        pass
    return None


CICADA_DIR = _resolve_cicada_dir()
RECORDINGS = (
    CICADA_DIR / "录音文件" if CICADA_DIR else ROOT / "recordings"
)


def _migrate_recordings() -> None:
    candidates = [
        ROOT / "recordings",
    ]
    if CICADA_DIR is not None:
        candidates.append(CICADA_DIR)
    RECORDINGS.mkdir(parents=True, exist_ok=True)
    for old in candidates:
        if old == RECORDINGS or not old.is_dir():
            continue
        for path in old.iterdir():
            if not path.is_file():
                continue
            if not (
                path.stem.startswith("note-")
                or path.stem.startswith("card-")
            ):
                continue
            target = RECORDINGS / path.name
            if not target.exists():
                try:
                    # Copy, do not move: the iCloud file provider can evict a
                    # freshly moved file and leave the source gone.
                    shutil.copy2(str(path), str(target))
                except Exception:  # noqa: BLE001
                    pass


_migrate_recordings()
BLACKHOLE_NAME = "BlackHole 2ch"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
WIFI_HELPER = ROOT / "wifi_helper.swift"
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

CONTROLLER: "CardController | None" = None
SERVER: ThreadingHTTPServer | None = None


# ---------------------------------------------------------------------------
# audio helpers
# ---------------------------------------------------------------------------


def find_blackhole() -> int | None:
    for index, device in enumerate(sd.query_devices()):
        if BLACKHOLE_NAME in device["name"] and device["max_output_channels"] >= 2:
            return index
    return None


def pcm_level(pcm: bytes) -> float:
    """Return a 0..1 level from signed 16-bit interleaved PCM."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if not samples:
        return 0.0
    step = max(1, len(samples) // 480)
    total = 0
    count = 0
    for i in range(0, len(samples), step):
        value = samples[i]
        total += value * value
        count += 1
    rms = math.sqrt(total / count) if count else 0.0
    if rms <= 1:
        return 0.0
    db = 20 * math.log10(rms / 32768.0)
    return max(0.0, min(1.0, (db + 60.0) / 60.0))


def pcm_db(pcm: bytes) -> float | None:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if not samples:
        return None
    step = max(1, len(samples) // 480)
    total = 0
    count = 0
    for i in range(0, len(samples), step):
        value = samples[i]
        total += value * value
        count += 1
    rms = math.sqrt(total / count) if count else 0.0
    if rms <= 1:
        return None
    return 20 * math.log10(rms / 32768.0)


class AudioBridge:
    """Decoded card PCM -> BlackHole 2ch, so Cicada can use it as a mic."""

    def __init__(self) -> None:
        self.queue: queue.Queue[bytes] = queue.Queue(maxsize=100)
        self.active = False
        self.error: str | None = None
        self.packets_written = 0
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def start(self, timeout: float = 4.0) -> None:
        if self.active:
            return
        index = find_blackhole()
        if index is None:
            raise RuntimeError(f"找不到 {BLACKHOLE_NAME}；请先安装 BlackHole")
        self.error = None
        self.packets_written = 0
        self.active = True
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, args=(index,), daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self.active = False
            raise RuntimeError(f"{BLACKHOLE_NAME} 打开超时")
        if self.error:
            self.active = False
            raise RuntimeError(self.error)

    def _run(self, index: int) -> None:
        try:
            with sd.RawOutputStream(
                samplerate=48000,
                blocksize=OPUS_FRAME_SAMPLES,
                device=index,
                channels=OPUS_CHANNELS,
                dtype="int16",
                latency="low",
            ) as stream:
                self._ready.set()
                while self.active:
                    try:
                        data = self.queue.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    stream.write(data)
                    self.packets_written += 1
        except Exception as exc:  # noqa: BLE001 - surface to UI
            self.error = f"{type(exc).__name__}: {exc}"
            self._ready.set()
        finally:
            self.active = False

    def push(self, pcm: bytes) -> None:
        if not self.active:
            return
        try:
            self.queue.put_nowait(pcm)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(pcm)
            except queue.Full:
                pass

    def stop(self) -> None:
        self.active = False
        try:
            while True:
                self.queue.get_nowait()
        except queue.Empty:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None


class TcpFilectReader:
    """Reads *DEV#filect# frames from the card's Wi-Fi TCP stream.

    Header: *DEV#filect#<sn>#<total>#<current>#<length>#<crc>#<data>
    ``current`` is 1-based; the card may send several frames in one burst.
    """

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = bytearray()

    def read_frame(self, timeout: float = 10.0) -> dict | None:
        self.sock.settimeout(timeout)
        while True:
            start = self.buf.find(b"*DEV#filect#")
            if start > 0:
                del self.buf[:start]
            if start >= 0:
                parts = bytes(self.buf).split(b"#", 7)
                if len(parts) >= 8:
                    try:
                        sn = int(parts[2])
                        total = int(parts[3])
                        current = int(parts[4])
                        length = int(parts[5])
                        crc = int(parts[6])
                    except ValueError:
                        del self.buf[: len(b"*DEV#filect#")]
                        continue
                    header_len = sum(len(parts[i]) for i in range(7)) + 7
                    if len(self.buf) >= header_len + length:
                        data = bytes(self.buf[header_len : header_len + length])
                        del self.buf[: header_len + length]
                        return {
                            "sn": sn,
                            "total": total,
                            "current": current,
                            "length": length,
                            "crc": crc,
                            "data": data,
                        }
            try:
                chunk = self.sock.recv(65535)
            except socket.timeout:
                return None
            if not chunk:
                raise RuntimeError("卡片 TCP 连接已关闭")
            self.buf.extend(chunk)


# ---------------------------------------------------------------------------
# BLE controller
# ---------------------------------------------------------------------------


class CardController:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._loop_thread.start()

        self.lock = threading.Lock()
        self.connect_lock = threading.Lock()
        self.card_lock = threading.Lock()
        self.client: BleakClient | None = None
        self.decoder = opuslib.Decoder(48000, OPUS_CHANNELS)
        self.bridge = AudioBridge()
        self.frames: list[bytes] = []
        self._rate_window: list[float] = []
        self._last_packet_at = 0.0
        self._log_lines: list[str] = []
        self._flist_info: dict = {}
        self._list_chunks: dict[int, bytes] = {}
        self._wifi_info: dict = {}

        self.state: dict = {
            "connected": False,
            "connecting": False,
            "device": None,
            "address": None,
            "battery": None,
            "firmware": None,
            "sdk": None,
            "mem_used": None,
            "mem_total": None,
            "files": None,
            "recording": False,
            "started_at": None,
            "elapsed": 0.0,
            "packets": 0,
            "packet_rate": 0.0,
            "level": 0.0,
            "level_db": None,
            "mode": None,
            "virtual": False,
            "bridge_error": None,
            "last_stem": None,
            "last_opus": None,
            "last_wav": None,
            "card_files_error": None,
        }

    # -- plumbing -----------------------------------------------------------

    def _log(self, line: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self._log_lines.append(f"{stamp}  {line}")
            self._log_lines = self._log_lines[-80:]

    def _run(self, coro, timeout: float = 40.0):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(timeout)

    def _run_card(self, coro, timeout: float = 45.0):
        if not self.card_lock.acquire(blocking=False):
            raise RuntimeError("正在处理上一个卡上操作，请稍候")
        try:
            return self._run(coro, timeout)
        finally:
            self.card_lock.release()

    # -- connection ---------------------------------------------------------

    def connect(self, name: str = DEFAULT_NAME) -> dict:
        if not self.connect_lock.acquire(blocking=False):
            raise RuntimeError("正在连接中")
        try:
            return self._run(self._connect(name))
        finally:
            self.connect_lock.release()

    async def _connect(self, name: str) -> dict:
        if self.client and self.client.is_connected:
            return self.status()
        with self.lock:
            self.state["connecting"] = True
        self._log(f"扫描 {name} …")
        try:
            device = await BleakScanner.find_device_by_filter(
                lambda dev, _adv: (dev.name or "").startswith(name), timeout=12.0
            )
            if device is None:
                raise RuntimeError("未找到录音卡；确认它没被手机 App 占用，且在 Mac 附近")
            self._log(f"连接 {device.name} ({device.address})")
            client = BleakClient(device, disconnected_callback=self._on_disconnect)
            await client.connect()
            self.client = client
            await client.start_notify(NOTIFY, self._on_notify)
            with self.lock:
                self.state.update(
                    connected=True,
                    connecting=False,
                    device=device.name,
                    address=device.address,
                )
            await asyncio.sleep(0.3)
            for command in (
                "*APP#battery#",
                "*APP#version#",
                "*APP#switch#",
                "*APP#mem#",
                "*APP#getlist#",
            ):
                await client.write_gatt_char(WRITE, command.encode("ascii"), response=False)
                await asyncio.sleep(0.35)
            self._log("已连接")
            return self.status()
        except Exception:
            with self.lock:
                self.state["connecting"] = False
            raise

    def disconnect(self) -> dict:
        return self._run(self._disconnect())

    async def _disconnect(self) -> dict:
        if self.state["recording"]:
            try:
                await self._stop_record()
            except Exception as exc:  # noqa: BLE001
                self._log(f"停止录音失败：{exc}")
        client = self.client
        self.client = None
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass
        with self.lock:
            self.state.update(
                connected=False,
                connecting=False,
                device=None,
                address=None,
                battery=None,
                firmware=None,
                sdk=None,
                mem_used=None,
                mem_total=None,
                files=None,
            )
        self._log("已断开")
        return self.status()

    # -- notifications ------------------------------------------------------

    def _on_disconnect(self, _client) -> None:
        with self.lock:
            was_connected = bool(self.state["connected"])
            was_recording = bool(self.state["recording"])
            frames = list(self.frames)
            self.frames = []
            self.state.update(
                connected=False,
                connecting=False,
                recording=False,
                virtual=False,
                level=0.0,
                level_db=None,
                packet_rate=0.0,
            )
        self.bridge.stop()
        if was_recording and frames:
            self._log(f"连接中断，保存已收到的 {len(frames) * 0.02:.1f}s")
            threading.Thread(
                target=self._save_partial, args=(frames,), daemon=True
            ).start()
        elif was_connected:
            self._log("连接已断开（卡可能被手机占用或走远）")

    def _save_partial(self, frames: list[bytes]) -> None:
        try:
            result = self._save_recording(frames)
            with self.lock:
                self.state.update(result)
        except Exception as exc:  # noqa: BLE001
            self._log(f"保存中断录音失败：{exc}")

    def _on_notify(self, _sender, data: bytearray) -> None:
        raw = bytes(data)
        if raw.startswith(STREAM_PREFIX):
            parts = raw.split(b"#", 4)
            if len(parts) != 5:
                return
            packet = parts[4]
            now = time.monotonic()
            with self.lock:
                if not self.state["recording"]:
                    return
                self.frames.append(packet)
                self.state["packets"] += 1
                self._last_packet_at = now
                self._rate_window.append(now)
                self._rate_window = [t for t in self._rate_window if now - t <= 2.0]
                self.state["packet_rate"] = len(self._rate_window) / 2.0
            try:
                pcm = self.decoder.decode(packet, OPUS_FRAME_SAMPLES)
            except Exception:
                return
            if not pcm:
                return
            level = pcm_level(pcm)
            db = pcm_db(pcm)
            with self.lock:
                self.state["level"] = level
                self.state["level_db"] = round(db, 1) if db is not None else None
            if self.bridge.active:
                self.bridge.push(pcm)
            return

        if raw.startswith(b"*DEV#wifi#"):
            parts = raw.decode("ascii", "replace").strip().split("#")
            try:
                if len(parts) >= 9 and parts[2] == "1":
                    self._wifi_info = {
                        "ip": parts[3],
                        "port": int(parts[4]),
                        "client_ip": parts[5],
                        "client_port": int(parts[6]),
                        "ssid": parts[7],
                        "password": parts[8],
                    }
                elif len(parts) >= 3 and parts[2] == "0":
                    self._wifi_info = {"off": True}
            except ValueError:
                self._wifi_info = {"error": "bad wifi fields"}
            return

        if raw.startswith(b"*DEV#flist#"):
            parts = raw.decode("ascii", "replace").strip().split("#")
            if len(parts) >= 4:
                try:
                    self._flist_info = {
                        "len": int(parts[2]),
                        "packets": int(parts[3]),
                    }
                except ValueError:
                    pass
            return
        if raw.startswith(b"*DEV#listreq#"):
            parts = raw.split(b"#", 5)
            if len(parts) >= 6:
                try:
                    packet = int(parts[2])
                    length = int(parts[3])
                except ValueError:
                    return
                self._list_chunks[packet] = parts[5][:length]
            return

        text = raw.decode("ascii", "replace").strip()
        self._log(f"RX {text[:160]}")
        self._parse(text)

    def _parse(self, text: str) -> None:
        parts = text.split("#")
        if len(parts) < 3 or parts[0] != "*DEV":
            return
        kind = parts[1]
        with self.lock:
            if kind == "battery" and len(parts) >= 5:
                self.state["battery"] = parts[4]
            elif kind == "version" and len(parts) >= 4:
                self.state["firmware"] = parts[2]
                self.state["sdk"] = parts[3]
            elif kind == "mem" and len(parts) >= 4 and parts[2] != "0":
                self.state["mem_used"] = parts[2]
                self.state["mem_total"] = parts[3]

    # -- recording ----------------------------------------------------------

    def start_record(self, virtual: bool = False) -> dict:
        return self._run(self._start_record(virtual))

    async def _start_record(self, virtual: bool) -> dict:
        if not self.client or not self.client.is_connected:
            with self.lock:
                self.state["connected"] = False
            self._log("连接已断开，自动重连…")
            await self._connect(DEFAULT_NAME)
        with self.lock:
            if self.state["recording"]:
                return self.status()
        if virtual:
            try:
                self.bridge.start()
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(str(exc)) from exc
        with self.lock:
            self.frames = []
            self._rate_window.clear()
            self._last_packet_at = 0.0
            self.state.update(
                recording=True,
                started_at=time.time(),
                packets=0,
                packet_rate=0.0,
                level=0.0,
                level_db=None,
                mode="virtual" if virtual else "file",
                virtual=virtual,
                bridge_error=None,
                last_stem=None,
                last_opus=None,
                last_wav=None,
            )
        await self.client.write_gatt_char(WRITE, START_RECORD, response=False)
        self._log("开始录音" + ("（实时 → BlackHole）" if virtual else ""))
        return self.status()

    def stop_record(self) -> dict:
        return self._run(self._stop_record())

    async def _stop_record(self) -> dict:
        if not self.state["recording"]:
            return self.status()
        with self.lock:
            self.state["recording"] = False
        try:
            if self.client and self.client.is_connected:
                await self.client.write_gatt_char(WRITE, STOP_RECORD, response=False)
        except Exception as exc:  # noqa: BLE001
            self._log(f"发送停止命令失败：{exc}")
        await asyncio.sleep(1.0)
        self.bridge.stop()
        packets = list(self.frames)
        self.frames = []
        with self.lock:
            self.state.update(virtual=False, level=0.0, level_db=None)
        if not packets:
            self._log("没有收到音频包")
            return self.status()
        result = await asyncio.to_thread(self._save_recording, packets)
        with self.lock:
            self.state.update(result)
        return self.status()

    def _save_recording(self, packets: list[bytes]) -> dict:
        RECORDINGS.mkdir(parents=True, exist_ok=True)
        stem = datetime.now().strftime("note-%Y%m%d-%H%M%S")
        opus_path = RECORDINGS / f"{stem}.opus"
        wav_path = RECORDINGS / f"{stem}.wav"
        write_ogg_opus(packets, opus_path)
        self._log(f"已保存 {opus_path.name}（{len(packets) * 0.02:.1f}s）")
        result = {"last_stem": stem, "last_opus": str(opus_path), "last_wav": None}
        try:
            # 16 kHz mono is plenty for speech recognition and keeps long
            # meetings small (about 115 MB/hour instead of ~690 MB).
            subprocess.run(
                [
                    FFMPEG, "-hide_banner", "-v", "error", "-y",
                    "-i", str(opus_path),
                    "-ar", "16000", "-ac", "1",
                    str(wav_path),
                ],
                check=True,
            )
            result["last_wav"] = str(wav_path)
            self._log(f"已转换 {wav_path.name}")
        except Exception as exc:  # noqa: BLE001
            self._log(f"WAV 转换失败：{exc}")
        return result

    # -- card files ---------------------------------------------------------

    def list_files(self) -> list[dict]:
        return self._run_card(self._list_files(), timeout=30.0)

    async def _list_files(self) -> list[dict]:
        if not self.client or not self.client.is_connected:
            await self._connect(DEFAULT_NAME)
        with self.lock:
            self.state["card_files_error"] = None
        self._flist_info = {}
        self._list_chunks = {}
        try:
            await self.client.write_gatt_char(
                WRITE, b"*APP#getlist#", response=False
            )
            for _ in range(10):
                await asyncio.sleep(0.2)
                if self._flist_info:
                    break
            if not self._flist_info:
                raise RuntimeError("卡上文件列表没有响应")
            length = int(self._flist_info.get("len", 0))
            packets = int(self._flist_info.get("packets", 0))
            if length <= 0:
                with self.lock:
                    self.state["files"] = 0
                self._log("卡上没有文件")
                return []
            packets = max(1, packets)
            for packet in range(1, packets + 1):
                await self.client.write_gatt_char(
                    WRITE,
                    f"*APP#listreq#0#{packet}#".encode(),
                    response=False,
                )
                await asyncio.sleep(0.35)
            if len(self._list_chunks) < packets:
                await asyncio.sleep(0.4)
                for packet in range(1, packets + 1):
                    if packet in self._list_chunks:
                        continue
                    await self.client.write_gatt_char(
                        WRITE,
                        f"*APP#listreq#0#{packet}#".encode(),
                        response=False,
                    )
                    await asyncio.sleep(0.35)
            await asyncio.sleep(0.6)
            if len(self._list_chunks) < packets:
                raise RuntimeError(
                    f"文件列表不完整（{len(self._list_chunks)}/{packets} 段）"
                )
            blob = b"".join(
                self._list_chunks[key] for key in sorted(self._list_chunks)
            )
            data = json.loads(blob.decode("utf-8", "replace"))
            files = []
            for item in data:
                files.append(
                    {
                        "sn": item.get("sn"),
                        "name": item.get("name"),
                        "size": item.get("size"),
                        "start_time": item.get("start_time"),
                        "end_time": item.get("end_time"),
                        "frame_size": item.get("frame_size", 80),
                    }
                )
            with self.lock:
                self.state["files"] = len(files)
            self._log(f"卡上文件 {len(files)} 个")
            return files
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                self.state["card_files_error"] = str(exc)
            raise

    def delete_card_file(self, sn: int, name: str) -> list[dict]:
        return self.delete_card_files([{"sn": sn, "name": name}])

    def delete_card_files(self, items: list[dict]) -> list[dict]:
        return self._run_card(self._delete_card_files(items), timeout=45.0)

    async def _delete_card_files(self, items: list[dict]) -> list[dict]:
        if self.state["recording"]:
            raise RuntimeError("正在录音，先停止再删除")
        if not isinstance(items, list):
            raise RuntimeError("文件列表不正确")
        cleaned: list[tuple[int, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                sn = int(item.get("sn"))
            except (TypeError, ValueError):
                raise RuntimeError("文件序号不正确")
            name = str(item.get("name") or "")
            if sn < 0 or not name or any(
                not (ch.isalnum() or ch in "._-") for ch in name
            ):
                raise RuntimeError("文件名不正确")
            cleaned.append((sn, name))
        if not cleaned:
            raise RuntimeError("没有选择文件")
        if not self.client or not self.client.is_connected:
            await self._connect(DEFAULT_NAME)
        requested: list[str] = []
        for sn, name in cleaned:
            try:
                await self.client.write_gatt_char(
                    WRITE,
                    f"*APP#delfile#{sn}#{name}#".encode(),
                    response=False,
                )
                requested.append(name)
            except Exception as exc:  # noqa: BLE001
                self._log(f"删除 {name} 失败：{exc}")
                break
            await asyncio.sleep(0.5)
        self._log(f"已请求批量删除 {len(requested)} 个卡上文件")
        await asyncio.sleep(1.0)
        files = await self._list_files()
        remaining = {item.get("name") for item in files}
        if any(name in remaining for name in requested):
            # 中文说明：卡片可能还没提交完删除，稍等后再核对一次
            await asyncio.sleep(1.0)
            files = await self._list_files()
        return files

    # -- card export --------------------------------------------------------

    def export_card_files(self, items: list[dict]) -> list[dict]:
        return self._run_card(self._export_card_files(items), timeout=300.0)

    async def _export_card_files(self, items: list[dict]) -> list[dict]:
        if self.state["recording"]:
            raise RuntimeError("正在录音，先停止再导出")
        if not isinstance(items, list):
            raise RuntimeError("文件列表不正确")
        cleaned = []
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                sn = int(item.get("sn"))
            except (TypeError, ValueError):
                raise RuntimeError("文件序号不正确")
            name = str(item.get("name") or "")
            if sn < 0 or not name or any(
                not (ch.isalnum() or ch in "._-") for ch in name
            ):
                raise RuntimeError("文件名不正确")
            cleaned.append(
                {
                    "sn": sn,
                    "name": name,
                    "size": int(item.get("size") or 0),
                    "frame_size": int(item.get("frame_size") or 80),
                }
            )
        if not cleaned:
            raise RuntimeError("没有选择文件")
        if not self.client or not self.client.is_connected:
            await self._connect(DEFAULT_NAME)
        info = await self._enable_card_wifi()
        fd, creds_name = tempfile.mkstemp(prefix="note-card-wifi-", suffix=".json")
        os.close(fd)
        creds_path = Path(creds_name)
        joined = False
        watchdog = None
        try:
            creds_path.write_text(json.dumps(info))
            creds_path.chmod(0o600)
            try:
                rc, result, out, err = await asyncio.to_thread(
                    self._run_wifi_helper, ["join-file", str(creds_path)], 150.0
                )
            except subprocess.TimeoutExpired:
                await asyncio.to_thread(self._run_wifi_helper, ["restore"])
                raise RuntimeError("连接卡片 Wi-Fi 超时，已尝试恢复")
            if rc != 0 or not result.get("ok"):
                err_text = result.get("error") or err[-200:]
                self._log(f"加入卡片 Wi-Fi 失败：{err_text}")
                raise RuntimeError(
                    f"连接卡片 Wi-Fi 失败：{err_text}"
                    "（若卡片 AP 一直开着且蓝牙消失，请重启卡片后再试）"
                )
            joined = True
            # The AP can hand out 192.168.4.2 a moment before the route to
            # 192.168.4.1 is usable; give it a beat and retry the TCP connect.
            await asyncio.sleep(1.0)

            def _watchdog_restore() -> None:
                try:
                    self._run_wifi_helper(["restore"])
                except Exception:  # noqa: BLE001
                    pass

            watchdog = threading.Timer(330.0, _watchdog_restore)
            watchdog.daemon = True
            watchdog.start()
            self._log(f"已连上卡片 Wi-Fi，开始导出 {len(cleaned)} 个文件")
            exported = []
            for item in cleaned:
                raw = await asyncio.to_thread(
                    self._download_card_file_tcp, info, item
                )
                stem = "card-" + Path(item["name"]).stem
                opus_path = RECORDINGS / f"{stem}.opus"
                wav_path = RECORDINGS / f"{stem}.wav"
                frame = max(1, item["frame_size"])
                packets = [
                    raw[i : i + frame] for i in range(0, len(raw), frame)
                ]
                await asyncio.to_thread(write_ogg_opus, packets, opus_path)
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        FFMPEG, "-hide_banner", "-v", "error", "-y",
                        "-i", str(opus_path),
                        "-ar", "16000", "-ac", "1",
                        str(wav_path),
                    ],
                    check=True,
                )
                exported.append(
                    {
                        "name": item["name"],
                        "stem": stem,
                        "bytes": len(raw),
                        "opus": str(opus_path),
                        "wav": str(wav_path),
                    }
                )
                self._log(f"已导出 {item['name']}（{len(raw)} bytes）")
            return exported
        except Exception as exc:  # noqa: BLE001
            self._log(f"导出失败：{exc}")
            raise
        finally:
            if watchdog is not None:
                watchdog.cancel()
            if joined:
                try:
                    rc, result, out, err = await asyncio.to_thread(
                        self._run_wifi_helper, ["restore"]
                    )
                    if rc != 0 or not result.get("ok"):
                        self._log(
                            f"恢复 Wi-Fi 可能失败：{result.get('error') or err[-200:]}"
                        )
                    else:
                        self._log("已恢复 Mac Wi-Fi")
                except Exception as exc:  # noqa: BLE001
                    self._log(f"恢复 Wi-Fi 失败：{exc}")
            try:
                creds_path.unlink()
            except OSError:
                pass
            try:
                await self._disable_card_wifi()
            except Exception as exc:  # noqa: BLE001
                self._log(f"关闭卡片 Wi-Fi 失败：{exc}")

    def _run_wifi_helper(self, args: list[str], timeout: float = 90.0):
        proc = subprocess.run(
            ["swift", str(WIFI_HELPER)] + args,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        data: dict = {}
        for line in reversed(proc.stdout.strip().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                    break
                except json.JSONDecodeError:
                    pass
        return proc.returncode, data, proc.stdout, proc.stderr

    async def _enable_card_wifi(self) -> dict:
        if not self.client or not self.client.is_connected:
            await self._connect(DEFAULT_NAME)
        info: dict = {}
        for _attempt in range(2):
            self._wifi_info = {}
            try:
                await self.client.write_gatt_char(
                    WRITE, b"*APP#wifi#1#", response=False
                )
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"发送 Wi-Fi 开启命令失败：{exc}") from exc
            for _ in range(40):
                await asyncio.sleep(0.25)
                if self._wifi_info:
                    break
            info = dict(self._wifi_info)
            if info and not info.get("off") and not info.get("error"):
                break
            if not self.client or not self.client.is_connected:
                break
            await asyncio.sleep(1.0)
        if not info or info.get("off") or info.get("error"):
            raise RuntimeError(
                "卡片没有返回可用的 Wi-Fi 信息"
                "（若卡片 AP 已开且蓝牙消失，请重启卡片后再试）"
            )
        self._log(
            f"卡片 Wi-Fi：{info.get('ssid')} {info.get('ip')}:{info.get('port')}"
        )
        return info

    async def _disable_card_wifi(self) -> None:
        if not self.client or not self.client.is_connected:
            await self._connect(DEFAULT_NAME)
        await self.client.write_gatt_char(WRITE, b"*APP#wifi#0#", response=False)
        await asyncio.sleep(0.8)
        self._log("已关闭卡片 Wi-Fi")

    def _tcp_connect(self, info: dict, attempts: int = 12, delay: float = 0.5) -> socket.socket:
        last_exc: OSError | None = None
        for _ in range(attempts):
            try:
                return socket.create_connection(
                    (info["ip"], int(info["port"])), timeout=2
                )
            except OSError as exc:
                last_exc = exc
                time.sleep(delay)
        raise RuntimeError(f"连接卡片 TCP 服务失败：{last_exc}")

    def _download_card_file_tcp(self, info: dict, item: dict) -> bytes:
        sn = int(item["sn"])
        size = int(item.get("size") or 0)
        name = item["name"]
        with self._tcp_connect(info) as sock:
            sock.settimeout(10)
            sock.sendall(b"*APP#filecmd#1#")
            time.sleep(0.3)
            reader = TcpFilectReader(sock)
            raw = bytearray()
            current = 1
            last_current = 0
            total = None
            guard = 0
            sock.sendall(f"*APP#filect#0#{sn}#{current}#0#0#".encode())
            while len(raw) < size:
                frame = reader.read_frame(timeout=8)
                if frame is None:
                    if not raw:
                        raise RuntimeError(f"{name}: 卡片没有返回文件数据")
                    current = last_current + 1
                    sock.sendall(
                        f"*APP#filect#0#{sn}#{current}#0#0#".encode()
                    )
                    guard += 1
                    if guard > 5000:
                        raise RuntimeError(f"{name}: 下载超时")
                    continue
                if frame["sn"] != sn:
                    raise RuntimeError(f"{name}: 文件序号不匹配")
                if frame["data"]:
                    raw.extend(frame["data"])
                last_current = frame["current"]
                total = frame["total"]
                if len(raw) >= size:
                    break
                if total and last_current >= total:
                    raise RuntimeError(
                        f"{name}: 数据不完整（{len(raw)}/{size}）"
                    )
                current = last_current + 1
                sock.sendall(
                    f"*APP#filect#0#{sn}#{current}#0#0#".encode()
                )
                guard += 1
                if guard > 5000:
                    raise RuntimeError(f"{name}: 下载包数异常")
            try:
                sock.sendall(b"*APP#filecmd#0#")
            except OSError:
                pass
            return bytes(raw[:size])

    # -- status -------------------------------------------------------------

    def status(self) -> dict:
        now = time.time()
        with self.lock:
            snapshot = dict(self.state)
            snapshot["log"] = list(self._log_lines[-40:])
            if snapshot["recording"] and snapshot["started_at"]:
                snapshot["elapsed"] = round(now - snapshot["started_at"], 1)
            if self._last_packet_at and time.monotonic() - self._last_packet_at > 1.0:
                snapshot["packet_rate"] = 0.0
            if self._last_packet_at and time.monotonic() - self._last_packet_at > 0.5:
                snapshot["level"] = 0.0
                snapshot["level_db"] = None
        snapshot["bridge_active"] = self.bridge.active
        snapshot["bridge_error"] = self.bridge.error
        snapshot["ble_connected"] = bool(self.client and self.client.is_connected)
        snapshot["recordings_dir"] = str(RECORDINGS)
        return snapshot

    def shutdown(self) -> None:
        try:
            if self.state["recording"]:
                self.stop_record()
        except Exception:
            pass
        self.bridge.stop()
        try:
            self._run(self._disconnect(), timeout=6.0)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)


# ---------------------------------------------------------------------------
# recordings
# ---------------------------------------------------------------------------


def list_recordings() -> list[dict]:
    if not RECORDINGS.exists():
        return []
    groups: dict[str, dict] = {}
    for path in RECORDINGS.iterdir():
        if not path.is_file():
            continue
        if not (
            path.stem.startswith("note-")
            or path.stem.startswith("card-")
        ):
            continue
        ext = path.suffix.lower().lstrip(".")
        if ext not in ("opus", "wav", "m4a"):
            continue
        group = groups.setdefault(
            path.stem, {"stem": path.stem, "mtime": 0.0, "files": {}}
        )
        stat = path.stat()
        group["mtime"] = max(group["mtime"], stat.st_mtime)
        group["files"][ext] = {"name": path.name, "size": stat.st_size}
    return sorted(groups.values(), key=lambda g: g["mtime"], reverse=True)


def _recording_path(stem: str, ext: str) -> Path:
    if not stem or stem != Path(stem).name or stem.startswith("."):
        raise ValueError("非法文件名")
    path = (RECORDINGS / f"{stem}.{ext}").resolve()
    if RECORDINGS.resolve() not in path.parents:
        raise ValueError("非法路径")
    return path


def _pick_file(stem: str, prefer: tuple[str, ...]) -> Path:
    for ext in prefer:
        path = _recording_path(stem, ext)
        if path.exists():
            return path
    raise FileNotFoundError("找不到录音文件")


def open_in_cicada(stem: str) -> None:
    path = _pick_file(stem, ("wav", "opus", "m4a"))
    subprocess.run(["open", "-a", "Cicada", str(path)], check=True)


def play_recording(stem: str) -> None:
    path = _pick_file(stem, ("wav", "m4a", "opus"))
    subprocess.run(["open", str(path)], check=True)


def reveal_recording(stem: str) -> None:
    path = _pick_file(stem, ("wav", "opus", "m4a"))
    subprocess.run(["open", "-R", str(path)], check=True)


def delete_recording(stem: str) -> None:
    for ext in ("opus", "wav", "m4a"):
        path = _recording_path(stem, ext)
        if path.exists():
            path.unlink()


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "NoteCardUI/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, _fmt: str, *_args) -> None:
        pass

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", status)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/":
                self._send(INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/api/status":
                self._json(CONTROLLER.status())
            elif path == "/api/recordings":
                self._json({"ok": True, "recordings": list_recordings()})
            elif path == "/api/card/files":
                files = CONTROLLER.list_files()
                self._json({"ok": True, "files": files})
            else:
                self._json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 500)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        body = self._body()
        try:
            if path == "/api/connect":
                result = CONTROLLER.connect(body.get("name") or DEFAULT_NAME)
                self._json({"ok": True, "status": result})
            elif path == "/api/disconnect":
                result = CONTROLLER.disconnect()
                self._json({"ok": True, "status": result})
            elif path == "/api/record/start":
                result = CONTROLLER.start_record(
                    virtual=bool(body.get("virtual")),
                )
                self._json({"ok": True, "status": result})
            elif path == "/api/record/stop":
                result = CONTROLLER.stop_record()
                self._json({"ok": True, "status": result})
            elif path == "/api/open":
                target = body.get("target") or "play"
                stem = str(body.get("stem") or "")
                if target == "cicada":
                    open_in_cicada(stem)
                elif target == "reveal":
                    reveal_recording(stem)
                else:
                    play_recording(stem)
                self._json({"ok": True})
            elif path == "/api/delete":
                delete_recording(str(body.get("stem") or ""))
                self._json({"ok": True})
            elif path == "/api/card/delete":
                files = CONTROLLER.delete_card_file(
                    int(body.get("sn")), str(body.get("name") or "")
                )
                self._json({"ok": True, "files": files})
            elif path == "/api/card/delete-batch":
                items = body.get("files")
                if not isinstance(items, list):
                    raise RuntimeError("文件列表不正确")
                files = CONTROLLER.delete_card_files(items)
                self._json({"ok": True, "files": files})
            elif path == "/api/card/export":
                items = body.get("files")
                if not isinstance(items, list):
                    raise RuntimeError("文件列表不正确")
                exported = CONTROLLER.export_card_files(items)
                wavs = [item["wav"] for item in exported if item.get("wav")]
                if wavs:
                    try:
                        subprocess.run(
                            ["open", "-a", "Cicada", *wavs], check=True
                        )
                        CONTROLLER._log(f"已交给知了：{len(wavs)} 个文件")
                    except Exception as exc:  # noqa: BLE001
                        CONTROLLER._log(f"打开知了失败：{exc}")
                self._json({"ok": True, "exported": exported})
            elif path == "/api/open-folder":
                RECORDINGS.mkdir(parents=True, exist_ok=True)
                subprocess.run(["open", str(RECORDINGS)], check=True)
                self._json({"ok": True})
            elif path == "/api/quit":
                self._json({"ok": True})
                threading.Thread(target=_shutdown, daemon=True).start()
            else:
                self._json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 500)


def _shutdown() -> None:
    global CONTROLLER, SERVER
    if CONTROLLER:
        CONTROLLER.shutdown()
    if SERVER:
        SERVER.shutdown()


# ---------------------------------------------------------------------------
# front end
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Note Card · 录音控制台</title>
<style>
  :root{
    --bg:#070b10;--panel:#0f1620;--panel2:#0b1219;--line:#1e2c3a;--line2:#2a3d50;
    --text:#dce8f4;--muted:#93a8bb;--faint:#6d8296;
    --accent:#4fd1c5;--accent2:#63b3ed;--red:#fc8181;--amber:#f6ad55;--green:#68d391;--purple:#b794f4;
    --mono:"SF Mono","JetBrains Mono",Menlo,Consolas,monospace;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB",sans-serif;font-size:15px;line-height:1.6;-webkit-font-smoothing:antialiased;min-height:100vh}
  body::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;background:
    radial-gradient(900px 500px at 88% -10%,rgba(79,209,197,.13),transparent 62%),
    radial-gradient(760px 460px at -6% 8%,rgba(99,179,237,.09),transparent 58%),
    radial-gradient(680px 460px at 50% 112%,rgba(183,148,244,.06),transparent 62%)}
  .wrap{max-width:1180px;margin:0 auto;padding:0 24px 56px}
  header{display:flex;align-items:center;gap:16px;padding:26px 0 20px;border-bottom:1px solid var(--line)}
  .brand{font-weight:780;letter-spacing:-.02em;font-size:19px}
  .brand span{color:var(--accent)}
  .brand small{display:block;font-size:10.5px;letter-spacing:.18em;text-transform:uppercase;color:var(--faint);font-weight:600;margin-top:1px}
  .conn{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:13px;margin-left:auto}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--faint);transition:.2s}
  .dot.on{background:var(--green);box-shadow:0 0 12px var(--green)}
  .dot.busy{background:var(--amber);box-shadow:0 0 12px var(--amber)}
  button{font:inherit;color:inherit;background:none;border:none;cursor:pointer}
  .btn{border:1px solid var(--line2);background:rgba(15,22,32,.7);color:var(--text);padding:8px 14px;border-radius:10px;font-size:13px;transition:.16s}
  .btn:hover{border-color:var(--accent);background:rgba(79,209,197,.08)}
  .btn:disabled{opacity:.45;cursor:default}
  .btn.primary{background:rgba(79,209,197,.12);border-color:rgba(79,209,197,.45);color:var(--accent)}
  .btn.danger:hover{border-color:var(--red);color:var(--red);background:rgba(252,129,129,.08)}
  main{display:flex;flex-direction:column;gap:18px;margin-top:22px}
  .card{background:linear-gradient(180deg,rgba(17,24,33,.92),rgba(11,17,25,.92));border:1px solid var(--line);border-radius:18px;padding:24px;box-shadow:0 16px 46px rgba(0,0,0,.2)}
  .hero{display:grid;grid-template-columns:250px 1fr;gap:30px;align-items:center}
  .hero-note{grid-column:1/-1;border:1px solid rgba(255,190,90,.38);background:rgba(255,190,90,.08);color:#e8c48a;border-radius:10px;padding:10px 13px;font-size:12.5px;line-height:1.65}
  .hero-note b{color:#ffcf8a;margin-right:6px}
  .rec-wrap{display:flex;flex-direction:column;align-items:center;gap:10px}
  .record{width:156px;height:156px;border-radius:50%;position:relative;display:grid;place-items:center;border:1px solid var(--line2);background:radial-gradient(circle at 50% 36%,#141e29,#0a1017 70%);transition:.2s;box-shadow:inset 0 0 28px rgba(0,0,0,.5)}
  .record::after{content:"";position:absolute;inset:-9px;border-radius:50%;border:1px solid transparent;transition:.2s}
  .record .core{width:64px;height:64px;border-radius:50%;background:linear-gradient(160deg,var(--red),#c05656);box-shadow:0 0 28px rgba(252,129,129,.35);transition:.22s}
  .record:hover::after{border-color:rgba(79,209,197,.35)}
  .record.rec .core{border-radius:14px;width:50px;height:50px;background:linear-gradient(160deg,var(--accent),#2f9e94);box-shadow:0 0 34px rgba(79,209,197,.5)}
  .record.rec::after{border-color:rgba(79,209,197,.5);animation:pulse 1.8s ease-out infinite}
  @keyframes pulse{0%{transform:scale(.98);opacity:.9}70%{transform:scale(1.12);opacity:0}100%{opacity:0}}
  .record:disabled{opacity:.4;cursor:default}
  .timer{font-family:var(--mono);font-size:30px;font-weight:650;letter-spacing:.03em;margin-top:4px}
  .rec-state{font-size:12.5px;color:var(--muted);letter-spacing:.08em;text-transform:uppercase}
  .rec-state.live{color:var(--accent)}
  .meters{min-width:0}
  .bars{display:flex;align-items:center;gap:3px;height:82px;padding:10px 12px;border:1px solid var(--line);border-radius:12px;background:rgba(6,10,15,.55);overflow:hidden}
  .bars i{flex:1;height:100%;background:linear-gradient(180deg,var(--accent),var(--accent2));border-radius:3px;transform:scaleY(.03);transform-origin:center;transition:transform .09s linear;opacity:.75}
  .stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:12px}
  .stat{border:1px solid var(--line);border-radius:12px;padding:10px 13px;background:rgba(7,11,16,.28)}
  .stat b{display:block;font-family:var(--mono);font-size:20px;font-weight:650}
  .stat span{font-size:11.5px;color:var(--faint);letter-spacing:.06em}
  .toggles{display:flex;flex-wrap:wrap;gap:10px 22px;margin-top:14px}
  .toggle{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--muted);cursor:pointer;user-select:none}
  .toggle input{appearance:none;width:34px;height:19px;border-radius:99px;background:#1a2632;border:1px solid var(--line2);position:relative;transition:.18s;cursor:pointer;flex:0 0 auto}
  .toggle input::after{content:"";position:absolute;top:2px;left:2px;width:13px;height:13px;border-radius:50%;background:var(--faint);transition:.18s}
  .toggle input:checked{background:rgba(79,209,197,.22);border-color:rgba(79,209,197,.55)}
  .toggle input:checked::after{left:16px;background:var(--accent)}
  .toggle input:disabled{opacity:.35;cursor:default}
  .hint{font-size:12.5px;color:var(--faint);margin:10px 0 0;min-height:18px}
  .hint b{color:var(--accent)}
  .grid{display:grid;grid-template-columns:1.1fr .9fr;gap:18px}
  .card h2{font-size:15px;margin:0 0 14px;font-weight:650;letter-spacing:.02em}
  .card h2 span{color:var(--faint);font-weight:500;font-size:12px;margin-left:8px}
  .info-grid{display:grid;grid-template-columns:1fr 1fr;gap:9px 18px}
  .info-row{display:flex;justify-content:space-between;gap:12px;padding:6px 0;border-bottom:1px dashed rgba(30,44,58,.65);font-size:13px}
  .info-row:last-child{border-bottom:none}
  .info-row span{color:var(--faint)}
  .info-row b{font-weight:600;font-family:var(--mono);font-size:12.5px;text-align:right;word-break:break-all}
  .log{height:196px;overflow:auto;background:#060a0f;border:1px solid var(--line);border-radius:12px;padding:12px 13px;font-family:var(--mono);font-size:11.5px;line-height:1.7;color:#9fb3c6}
  .log div{white-space:pre-wrap;word-break:break-all}
  .log .err{color:var(--red)}
  .log .tx{color:var(--accent2)}
  .recordings-head{display:flex;align-items:center;gap:12px;margin-bottom:12px}
  .recordings-head h2{margin:0}
  .recordings-head .btn{margin-left:auto}
  .card-toolbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 12px}
  .check-label{display:flex;align-items:center;gap:6px;font-size:13px;color:var(--muted);cursor:pointer;user-select:none}
  .check-label input{accent-color:var(--accent);width:15px;height:15px}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th{text-align:left;color:var(--faint);font-weight:600;font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;padding:8px 10px;border-bottom:1px solid var(--line2)}
  td{padding:10px;border-bottom:1px solid rgba(30,44,58,.6);vertical-align:middle}
  tr:last-child td{border-bottom:none}
  tr:hover td{background:rgba(79,209,197,.03)}
  td.name{font-family:var(--mono);font-size:12px;color:var(--text)}
  td.dim{color:var(--muted);font-family:var(--mono);font-size:12px}
  .row-actions{display:flex;gap:6px;justify-content:flex-end;flex-wrap:wrap}
  .mini{padding:5px 9px;border-radius:8px;border:1px solid var(--line);font-size:11.5px;color:var(--muted);transition:.15s}
  .mini:hover{border-color:var(--accent);color:var(--accent);background:rgba(79,209,197,.07)}
  .mini.danger:hover{border-color:var(--red);color:var(--red);background:rgba(252,129,129,.07)}
  .empty{color:var(--faint);text-align:center;padding:26px 0;font-size:13px}
  .toast{position:fixed;left:50%;bottom:28px;transform:translate(-50%,18px);background:#101b25;border:1px solid var(--line2);color:var(--text);padding:10px 16px;border-radius:11px;font-size:13px;box-shadow:0 14px 40px rgba(0,0,0,.4);opacity:0;pointer-events:none;transition:.22s;z-index:9;max-width:80vw}
  .toast.show{opacity:1;transform:translate(-50%,0)}
  .toast.err{border-color:rgba(252,129,129,.5);color:var(--red)}
  .modal{position:fixed;inset:0;background:rgba(4,9,14,.72);display:none;align-items:center;justify-content:center;z-index:20;padding:20px}
  .modal.show{display:flex}
  .modal-box{background:#101b25;border:1px solid var(--line2);border-radius:14px;padding:20px;max-width:440px;width:100%;box-shadow:0 24px 80px rgba(0,0,0,.5)}
  .modal-box p{white-space:pre-wrap;line-height:1.6;margin:0 0 16px;font-size:13.5px}
  .modal-actions{display:flex;justify-content:flex-end;gap:8px}
  footer{display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap;color:var(--faint);font-size:11.5px;margin-top:20px;padding-top:16px;border-top:1px solid var(--line);font-family:var(--mono)}
  @media(max-width:860px){.hero{grid-template-columns:1fr}.grid{grid-template-columns:1fr}.record{width:132px;height:132px}.stats{grid-template-columns:1fr 1fr 1fr}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">AI NOTE <span>CARD</span><small>recording console</small></div>
    <div class="conn"><span class="dot" id="connDot"></span><span id="connText">未连接</span></div>
    <button class="btn primary" id="connectBtn">连接录音卡</button>
  </header>

  <main>
    <section class="card hero">
      <div class="rec-wrap">
        <button class="record" id="recordBtn" disabled><span class="core"></span></button>
        <div class="timer" id="timer">00:00</div>
        <div class="rec-state" id="recState">待机</div>
      </div>
      <div class="meters">
        <div class="bars" id="bars"></div>
        <div class="stats">
          <div class="stat"><b id="rate">0</b><span>包 / 秒</span></div>
          <div class="stat"><b id="packets">0</b><span>已收包</span></div>
          <div class="stat"><b id="levelDb">—</b><span>电平 dBFS</span></div>
        </div>
        <div class="toggles">
          <label class="toggle"><input type="checkbox" id="virtualToggle"> 实时虚拟麦克风（BlackHole 2ch）</label>
        </div>
        <p class="hint" id="virtualHint">实时虚拟麦克风仅供演示；BLE 实时流约 20 秒即断，不能用于会议。</p>
      </div>
      <div class="hero-note"><b>仅展示</b>上方录音 UI 只负责好看；实际 BLE 实时流约 20 秒就会断开，基本不可用。长录音请用卡片按键，再从下方“卡上录音”导出。</div>
    </section>

    <section class="grid">
      <div class="card">
        <h2>设备 <span id="deviceName">未连接</span></h2>
        <div class="info-grid">
          <div class="info-row"><span>电量</span><b id="battery">—</b></div>
          <div class="info-row"><span>固件</span><b id="firmware">—</b></div>
          <div class="info-row"><span>SDK</span><b id="sdk">—</b></div>
          <div class="info-row"><span>存储</span><b id="mem">—</b></div>
          <div class="info-row"><span>卡上文件</span><b id="files">—</b></div>
          <div class="info-row"><span>地址</span><b id="address">—</b></div>
        </div>
        <div class="info-row" style="margin-top:8px"><span>录音目录</span><b id="recDir">—</b></div>
      </div>
      <div class="card">
        <h2>日志 <span>BLE</span></h2>
        <div class="log" id="log"></div>
      </div>
    </section>

    <section class="card">
      <div class="recordings-head">
        <h2>卡上录音 <span id="cardCount"></span></h2>
        <button class="btn" id="cardRefresh">刷新卡上列表</button>
      </div>
      <p class="hint" style="margin-top:-4px">从卡片读取录音列表；删除会直接删卡内原始文件，不可恢复。导出 CSV 只导列表；导出音频会临时把 Mac Wi-Fi 切到卡片 AP。</p>
      <div class="card-toolbar">
        <label class="check-label"><input type="checkbox" id="cardSelectAll"> 全选</label>
        <span class="faint small" id="cardSelected">已选 0 个</span>
        <button class="btn danger" id="cardBatchDelete" disabled>批量删除</button>
        <button class="btn" id="cardExport" disabled>导出列表 CSV</button>
        <button class="btn primary" id="cardExportAudio" disabled>导出音频</button>
      </div>
      <table>
        <thead><tr><th style="width:34px"></th><th>文件</th><th>时间</th><th>时长</th><th>大小</th><th style="text-align:right">操作</th></tr></thead>
        <tbody id="cardBody"><tr><td colspan="6" class="empty">点“刷新卡上列表”读取</td></tr></tbody>
      </table>
    </section>

    <section class="card">
      <div class="recordings-head">
        <h2>本机录音 <span id="recCount"></span></h2>
        <button class="btn" id="folderBtn">打开文件夹</button>
      </div>
      <table>
        <thead><tr><th>文件</th><th>时间</th><th>大小</th><th style="text-align:right">操作</th></tr></thead>
        <tbody id="recBody"><tr><td colspan="4" class="empty">还没有录音</td></tr></tbody>
      </table>
    </section>
  </main>

  <footer><span>AI NOTE CARD · 本地控制台 · 127.0.0.1</span><span id="footState">BLE → Opus → 知了 / BlackHole</span></footer>
</div>
<div class="modal" id="confirmModal">
  <div class="modal-box">
    <p id="confirmText"></p>
    <div class="modal-actions">
      <button class="btn" id="confirmCancel">取消</button>
      <button class="btn danger" id="confirmOk">确认</button>
    </div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
const $ = (s) => document.querySelector(s);
const barsEl = $('#bars');
const BARS = 48;
const bars = [];
for (let i = 0; i < BARS; i++) { const b = document.createElement('i'); barsEl.appendChild(b); bars.push(b); }
let history = new Array(BARS).fill(0);
let state = { connected:false, recording:false };
let busy = false;
let cardBusy = false;

function fmtSize(n) {
  if (n > 1e9) return (n/1e9).toFixed(2) + ' GB';
  if (n > 1e6) return (n/1e6).toFixed(1) + ' MB';
  if (n > 1e3) return (n/1e3).toFixed(0) + ' KB';
  return n + ' B';
}
function fmtTime(ts) {
  const d = new Date(ts * 1000);
  const p = (x) => String(x).padStart(2, '0');
  return `${d.getMonth()+1}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function fmtDur(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(sec/60), s = sec%60;
  return `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
}
let toastTimer = null;
function toast(msg, err) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (err ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, 2600);
}

let confirmResolve = null;
function uiConfirm(message, okLabel = '确认', danger = true) {
  if (confirmResolve) return Promise.resolve(false);
  return new Promise((resolve) => {
    $('#confirmText').textContent = message;
    const ok = $('#confirmOk');
    ok.textContent = okLabel;
    ok.className = 'btn ' + (danger ? 'danger' : 'primary');
    $('#confirmModal').classList.add('show');
    confirmResolve = resolve;
  });
}
function closeConfirm(value) {
  $('#confirmModal').classList.remove('show');
  const resolve = confirmResolve;
  confirmResolve = null;
  if (resolve) resolve(value);
}
$('#confirmOk').addEventListener('click', () => closeConfirm(true));
$('#confirmCancel').addEventListener('click', () => closeConfirm(false));
$('#confirmModal').addEventListener('click', (ev) => {
  if (ev.target === $('#confirmModal')) closeConfirm(false);
});
document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && $('#confirmModal').classList.contains('show')) closeConfirm(false);
});

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  };
  const res = await fetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch (e) {}
  if (!res.ok || data.ok === false) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

function render(s) {
  const wasRecording = state.recording;
  state = s;
  $('#connDot').className = 'dot' + (s.connecting ? ' busy' : (s.connected ? ' on' : ''));
  $('#connText').textContent = s.connecting ? '连接中…' : (s.connected ? (s.device || '已连接') : '未连接');
  $('#connectBtn').textContent = s.connected ? '断开' : (s.connecting ? '连接中…' : '连接录音卡');
  $('#connectBtn').disabled = s.connecting || busy;

  const recBtn = $('#recordBtn');
  recBtn.disabled = busy;
  recBtn.className = 'record' + (s.recording ? ' rec' : '');
  $('#timer').textContent = fmtDur(s.elapsed);
  $('#recState').textContent = s.recording ? (s.virtual ? '实时 → BlackHole' : '录音中') : (s.connected ? '待机' : '点录音自动连接');
  $('#recState').className = 'rec-state' + (s.recording ? ' live' : '');
  $('#rate').textContent = s.recording ? (s.packet_rate || 0).toFixed(0) : '0';
  $('#packets').textContent = s.packets || 0;
  $('#levelDb').textContent = (s.level_db === null || s.level_db === undefined) ? '—' : s.level_db.toFixed(1);

  history.push(s.level || 0); history.shift();
  bars.forEach((b, i) => { b.style.transform = 'scaleY(' + Math.max(0.03, history[i]).toFixed(3) + ')'; });

  $('#deviceName').textContent = s.device || '未连接';
  $('#battery').textContent = s.battery === null || s.battery === undefined ? '—' : s.battery + '%';
  $('#firmware').textContent = s.firmware || '—';
  $('#sdk').textContent = s.sdk || '—';
  $('#mem').textContent = (s.mem_used && s.mem_total) ? (s.mem_used + ' / ' + s.mem_total) : '—';
  $('#files').textContent = s.files === null || s.files === undefined ? '—' : s.files;
  $('#address').textContent = s.address || '—';
  $('#recDir').textContent = s.recordings_dir || '—';

  const logEl = $('#log');
  const atBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 8;
  logEl.innerHTML = '';
  for (const line of (s.log || [])) {
    const d = document.createElement('div');
    d.textContent = line;
    if (/失败|ERR|error/i.test(line)) d.className = 'err';
    else if (/^.*RX /.test(line)) d.className = 'tx';
    logEl.appendChild(d);
  }
  if (atBottom) logEl.scrollTop = logEl.scrollHeight;

  const virtual = $('#virtualToggle');
  virtual.disabled = s.recording || busy;
  if (virtual.checked) {
    $('#virtualHint').innerHTML = s.recording
      ? '正在把卡的声音送到 <b>BlackHole 2ch</b>；BLE 实时流约 20 秒就会断开，实际不可用。'
      : '实时虚拟麦克风仅供演示；BLE 实时流约 20 秒即断，不能用于会议。';
  } else {
    $('#virtualHint').innerHTML = '短录音只保存到本地（Ogg + 16 kHz WAV），不会自动打开知了。长录音请用卡上按键独立录音，再在下方“卡上录音”里导出音频；导出后会自动打开知了转写。';
  }
  $('#footState').textContent = s.recording ? (s.virtual ? 'LIVE → BlackHole → 知了' : 'LIVE → 本地保存') : '卡片录音 → 导出 → 知了';
  if (wasRecording && !s.recording) { setTimeout(loadRecordings, 400); }
}

async function refresh() {
  try {
    const s = await api('/api/status');
    render(s);
  } catch (e) { /* server restarting */ }
  setTimeout(refresh, state.recording ? 400 : 1200);
}

async function loadRecordings() {
  try {
    const data = await api('/api/recordings');
    const rows = data.recordings || [];
    $('#recCount').textContent = rows.length ? rows.length + ' 条' : '';
    const body = $('#recBody');
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="4" class="empty">还没有录音</td></tr>';
      return;
    }
    body.innerHTML = '';
    for (const r of rows) {
      const ext = r.files.wav ? 'wav' : (r.files.opus ? 'opus' : 'm4a');
      const size = (r.files.wav || r.files.opus || r.files.m4a || {}).size || 0;
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td class="name">${r.stem}.${ext}</td>
        <td class="dim">${fmtTime(r.mtime)}</td>
        <td class="dim">${fmtSize(size)}</td>
        <td><div class="row-actions">
          <button class="mini" data-act="play" data-stem="${r.stem}">播放</button>
          <button class="mini" data-act="cicada" data-stem="${r.stem}">知了</button>
          <button class="mini" data-act="reveal" data-stem="${r.stem}">Finder</button>
          <button class="mini danger" data-act="delete" data-stem="${r.stem}">删除</button>
        </div></td>`;
      body.appendChild(tr);
    }
  } catch (e) { /* ignore */ }
}

function updateCardSelection() {
  const checks = [...document.querySelectorAll('.card-check')];
  const selected = checks.filter(c => c.checked);
  $('#cardSelected').textContent = `已选 ${selected.length} 个`;
  $('#cardBatchDelete').disabled = selected.length === 0;
  $('#cardExport').disabled = selected.length === 0;
  $('#cardExportAudio').disabled = selected.length === 0;
  const all = $('#cardSelectAll');
  all.checked = checks.length > 0 && selected.length === checks.length;
  all.indeterminate = selected.length > 0 && selected.length < checks.length;
}

function renderCardFiles(files) {
  $('#cardCount').textContent = files.length ? files.length + ' 个' : '';
  const body = $('#cardBody');
  if (!files.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty">卡上没有录音</td></tr>';
    updateCardSelection();
    return;
  }
  body.innerHTML = '';
  for (const f of files) {
    const dur = Math.max(0, (f.end_time || 0) - (f.start_time || 0));
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td><input type="checkbox" class="card-check" data-sn="${f.sn}" data-name="${f.name}" data-start="${f.start_time}" data-end="${f.end_time}" data-size="${f.size}"></td>
      <td class="name">${f.name}</td>
      <td class="dim">${fmtTime(f.start_time)}</td>
      <td class="dim">${fmtDur(dur)}</td>
      <td class="dim">${fmtSize(f.size || 0)}</td>
      <td><div class="row-actions">
        <button class="mini danger" data-card-delete="1" data-sn="${f.sn}" data-name="${f.name}">删除</button>
      </div></td>`;
    body.appendChild(tr);
  }
  updateCardSelection();
}

async function loadCardFiles() {
  const body = $('#cardBody');
  body.innerHTML = '<tr><td colspan="6" class="empty">正在读取卡上列表…</td></tr>';
  try {
    const data = await api('/api/card/files');
    renderCardFiles(data.files || []);
  } catch (e) {
    body.innerHTML = `<tr><td colspan="6" class="empty">读取失败：${e.message}</td></tr>`;
  }
}

$('#connectBtn').addEventListener('click', async () => {
  if (busy) return;
  if (cardBusy) { toast('正在处理卡上操作，请稍候', true); return; }
  busy = true; render(state);
  try {
    if (state.connected) { await api('/api/disconnect', {}); toast('已断开'); }
    else { toast('正在连接…'); await api('/api/connect', {}); toast('已连接'); loadCardFiles(); }
  } catch (e) { toast(e.message, true); }
  busy = false; refresh();
});

$('#recordBtn').addEventListener('click', async () => {
  if (busy) return;
  busy = true; render(state);
  try {
    if (state.recording) {
      await api('/api/record/stop', {});
      toast('录音已保存');
    } else {
      await api('/api/record/start', {
        virtual: $('#virtualToggle').checked
      });
      toast('开始录音');
    }
  } catch (e) { toast(e.message, true); }
  busy = false; refresh(); setTimeout(loadRecordings, 1200);
});

$('#virtualToggle').addEventListener('change', () => {
  render(state);
});

$('#cardRefresh').addEventListener('click', () => {
  if (cardBusy) { toast('正在处理上一个卡上操作，请稍候', true); return; }
  loadCardFiles();
});

$('#cardBody').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('button[data-card-delete]');
  if (!btn) return;
  if (cardBusy) { toast('正在处理上一个卡上操作，请稍候', true); return; }
  const name = btn.dataset.name;
  if (!(await uiConfirm(`删除卡上文件 ${name}？不可恢复。`, '删除'))) return;
  cardBusy = true;
  btn.disabled = true;
  btn.textContent = '删除中…';
  toast(state.connected ? `正在删除 ${name}…` : `录音卡已掉线，正在重连并删除 ${name}…`);
  try {
    const data = await api('/api/card/delete', {
      sn: Number(btn.dataset.sn), name
    });
    const files = data.files || [];
    renderCardFiles(files);
    if (files.some(f => f.name === name)) {
      toast(`删除未生效：${name} 仍在卡上`, true);
    } else {
      toast('已删除');
    }
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false;
    btn.textContent = '删除';
  } finally {
    cardBusy = false;
  }
});

$('#cardBody').addEventListener('change', (ev) => {
  if (ev.target.classList.contains('card-check')) updateCardSelection();
});

$('#cardSelectAll').addEventListener('change', (ev) => {
  document.querySelectorAll('.card-check').forEach(c => { c.checked = ev.target.checked; });
  updateCardSelection();
});

$('#cardBatchDelete').addEventListener('click', async () => {
  if (cardBusy) { toast('正在处理上一个卡上操作，请稍候', true); return; }
  const checks = [...document.querySelectorAll('.card-check')].filter(c => c.checked);
  if (!checks.length) return;
  if (!(await uiConfirm(`批量删除选中的 ${checks.length} 个卡上文件？不可恢复。`, '删除'))) return;
  cardBusy = true;
  $('#cardBatchDelete').disabled = true;
  $('#cardBatchDelete').textContent = '删除中…';
  const files = checks.map(c => ({sn: Number(c.dataset.sn), name: c.dataset.name}));
  toast(state.connected ? `正在删除 ${files.length} 个文件…` : `录音卡已掉线，正在重连并删除 ${files.length} 个文件…`);
  try {
    const data = await api('/api/card/delete-batch', {files});
    const remaining = data.files || [];
    renderCardFiles(remaining);
    const names = new Set(remaining.map(f => f.name));
    const failed = files.filter(f => names.has(f.name));
    if (failed.length) {
      toast(`删除未生效：${failed.length} 个文件仍在卡上`, true);
    } else {
      toast(`已删除 ${files.length} 个`);
    }
  } catch (e) { toast(e.message, true); }
  finally {
    cardBusy = false;
    $('#cardBatchDelete').textContent = '批量删除';
    updateCardSelection();
  }
});

$('#cardExport').addEventListener('click', () => {
  const checks = [...document.querySelectorAll('.card-check')].filter(c => c.checked);
  if (!checks.length) return;
  const iso = (t) => new Date(Number(t) * 1000).toISOString();
  const lines = ['sn,name,start_time,end_time,duration_sec,size_bytes'];
  for (const c of checks) {
    const start = Number(c.dataset.start);
    const end = Number(c.dataset.end);
    lines.push(`${c.dataset.sn},${c.dataset.name},${iso(start)},${iso(end)},${Math.max(0, end - start)},${c.dataset.size}`);
  }
  const blob = new Blob([lines.join('\n')], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `note-card-${Date.now()}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
  toast(`已导出 ${checks.length} 条列表 CSV`);
});

$('#cardExportAudio').addEventListener('click', async () => {
  if (cardBusy) { toast('正在处理上一个卡上操作，请稍候', true); return; }
  const checks = [...document.querySelectorAll('.card-check')].filter(c => c.checked);
  if (!checks.length) return;
  if (!(await uiConfirm(`导出选中的 ${checks.length} 个卡上录音？\n\n导出会把 Mac 的 Wi-Fi 临时切到录音卡 AP，期间会断网；完成后自动恢复，并用知了打开刚导出的文件。`, '导出', false))) return;
  cardBusy = true;
  const files = checks.map(c => ({
    sn: Number(c.dataset.sn), name: c.dataset.name, size: Number(c.dataset.size)
  }));
  $('#cardExportAudio').disabled = true;
  $('#cardSelected').textContent = '正在导出…（Wi-Fi 已切到录音卡）';
  try {
    const data = await api('/api/card/export', {files});
    toast(`已导出 ${(data.exported || []).length} 个音频，已打开知了转写`);
    loadRecordings();
  } catch (e) { toast(e.message, true); }
  finally { cardBusy = false; updateCardSelection(); }
});

$('#folderBtn').addEventListener('click', async () => {
  try { await api('/api/open-folder', {}); } catch (e) { toast(e.message, true); }
});

$('#recBody').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('button[data-act]');
  if (!btn) return;
  const act = btn.dataset.act, stem = btn.dataset.stem;
  try {
    if (act === 'delete') {
      if (!(await uiConfirm('删除这条录音？此操作不可撤销。', '删除'))) return;
      await api('/api/delete', {stem});
      toast('已删除');
      loadRecordings();
    } else {
      await api('/api/open', {stem, target: act});
      toast(act === 'cicada' ? '已交给知了' : (act === 'reveal' ? '已在 Finder 中显示' : '正在播放'));
    }
  } catch (e) { toast(e.message, true); }
});

if (new URLSearchParams(location.search).has('loadcard')) {
  setTimeout(loadCardFiles, 300);
}

refresh();
loadRecordings();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def main() -> None:
    global CONTROLLER, SERVER

    parser = argparse.ArgumentParser(description="AI Note Card local control UI")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    RECORDINGS.mkdir(parents=True, exist_ok=True)
    CONTROLLER = CardController()
    SERVER = ThreadingHTTPServer((HOST, args.port), Handler)

    url = f"http://{HOST}:{args.port}"
    print(f"AI Note Card UI: {url}")
    print(f"Recordings:    {RECORDINGS}")
    print("Ctrl-C to quit.")
    if not args.no_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()

    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        CONTROLLER.shutdown()
        SERVER.server_close()
        print("\nBye.")


if __name__ == "__main__":
    main()
