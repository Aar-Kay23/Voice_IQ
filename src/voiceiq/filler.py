from __future__ import annotations

import asyncio
import io
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import sounddevice as sd
import soundfile as sf

import soundfile as sf
from fastapi import WebSocket

class FillerAudioController:
    """Play short contextual filler only when a tool call is actually slow."""

    CLIP_MAP = {
        "lookup": ["one_moment.wav", "checking_record.wav", "pulling_that_up.wav"],
        "history": ["checking_record.wav", "let_me_check.wav"],
        "ticket": ["let_me_check.wav", "thanks_hang_on.wav"],
        "priority": ["just_checking.wav", "got_it.wav"],
        "generic": ["okay.wav", "one_moment.wav"],
    }

    def __init__(
        self,
        audio_dir: Path,
        websocket: WebSocket | None = None,
        enabled: bool = True,
        delay_seconds: float = 0.45,
        cooldown_seconds: float = 2.75,
    ) -> None:
        self.audio_dir = audio_dir
        self.websocket = websocket
        self.enabled = enabled
        self.delay_seconds = delay_seconds
        self.cooldown_seconds = cooldown_seconds
        self._active_calls = 0
        self._warned_missing = False
        self._pending_task: asyncio.Task[None] | None = None
        self._play_generation = 0
        self._turn_generation = 0
        self._played_this_turn = False
        self._cooldown_task: asyncio.Task[None] | None = None

    def begin_turn(self) -> None:
        self._turn_generation += 1
        self._played_this_turn = False

    async def start(self, hint: str = "generic") -> None:
        if not self.enabled:
            return
        self._active_calls += 1
        if self._active_calls > 1:
            return
        if self._played_this_turn:
            return
        self._play_generation += 1
        generation = self._play_generation
        turn_generation = self._turn_generation
        self._pending_task = asyncio.create_task(self._delayed_play(hint, generation, turn_generation))

    async def stop(self) -> None:
        if not self.enabled:
            return
        self._active_calls = max(0, self._active_calls - 1)
        if self._active_calls > 0:
            return
        self._play_generation += 1
        if self._pending_task is not None:
            self._pending_task.cancel()
            self._pending_task = None
        # With WebSocket, we don't have a direct way to abort playing an in-flight chunk 
        # on the client easily, but we cancel the task so no future chunks are sent.

    @asynccontextmanager
    async def while_tool_runs(self, hint: str = "generic") -> AsyncIterator[None]:
        await self.start(hint)
        try:
            yield
        finally:
            await self.stop()

    async def _delayed_play(self, hint: str, generation: int, turn_generation: int) -> None:
        try:
            await asyncio.sleep(self.delay_seconds)
            if (
                self._active_calls <= 0
                or generation != self._play_generation
                or turn_generation != self._turn_generation
                or self._played_this_turn
            ):
                return
            clip = self._pick_clip(hint)
            if clip is None:
                if not self._warned_missing:
                    print("[filler] no usable filler clip found; keeping terminal test silent")
                    self._warned_missing = True
                return
            self._played_this_turn = True
            print(f"[filler] {clip.name}")
            if self.websocket:
                await play_clip_to_websocket(clip, self.websocket)
            else:
                await asyncio.to_thread(play_clip, clip)
            self._start_cooldown_reset(turn_generation)
        except asyncio.CancelledError:
            return

    def _pick_clip(self, hint: str) -> Path | None:
        for name in self.CLIP_MAP.get(hint, []) + self.CLIP_MAP["generic"]:
            candidate = self.audio_dir / name
            if candidate.exists() and candidate.stat().st_size > 128:
                return candidate
        return None

    def _start_cooldown_reset(self, turn_generation: int) -> None:
        if self._cooldown_task is not None:
            self._cooldown_task.cancel()
        self._cooldown_task = asyncio.create_task(self._reset_after_cooldown(turn_generation))

    async def _reset_after_cooldown(self, turn_generation: int) -> None:
        try:
            await asyncio.sleep(self.cooldown_seconds)
            if turn_generation == self._turn_generation:
                self._played_this_turn = False
        except asyncio.CancelledError:
            return


def play_clip(path: Path) -> None:
    try:
        import sounddevice as sd
        data, samplerate = sf.read(io.BytesIO(path.read_bytes()))
        sd.play(data, samplerate)
        sd.wait()
    except Exception:
        pass

async def play_clip_to_websocket(path: Path, websocket: WebSocket) -> None:
    try:
        import numpy as np
        data, samplerate = sf.read(io.BytesIO(path.read_bytes()))
        # Convert to Int16 PCM if not already
        if data.dtype != np.int16:
            # sf.read returns float64 by default
            data = (data * 32767).astype(np.int16)
        
        # Send raw bytes to websocket
        await websocket.send_bytes(data.tobytes())
    except Exception as e:
        print(f"[filler error] {e}")
