"""A phone that reconnects mid-session resumes it: the Mac records into the same session, and its times continue
from when the session began. Fake ASR and TTS workers, so no models are needed."""

import asyncio
import json
import socket

from websockets.asyncio.client import connect

from earbridge import asr, protocol, server, tts
from earbridge.store import Store

SECOND = 32_000  # bytes of PCM16 at 16 kHz


class FakeAsr:
    """Reports one final per second of audio fed, timed from the worker's own start like the real one."""

    def __init__(self, utterance: bool = False):
        self.queue, self.fed = asyncio.Queue(), 0

    async def start(self):
        return self

    def feed(self, pcm: bytes) -> None:
        self.fed += len(pcm)
        if self.fed % SECOND == 0:
            s = self.fed // SECOND
            self.queue.put_nowait(
                {
                    "type": "final",
                    "text": f"second {s}",
                    "t0": s - 1.0,
                    "t1": float(s),
                    "engine": "fake",
                }
            )

    async def results(self):
        while (r := await self.queue.get()) is not None:
            yield r

    async def close(self) -> None:
        self.queue.put_nowait(None)

    def kill(self) -> None:
        self.queue.put_nowait(None)


class FakeSpeaker:
    async def start(self):
        return self

    async def synthesize(self, _sentence: str) -> bytes:
        return b""

    def close(self) -> None:
        pass


async def until(ws, t: str) -> dict:
    while (m := json.loads(await asyncio.wait_for(ws.recv(), 5)))["t"] != t:
        pass
    return m


async def one_second_of_session(port: int, stop: bool = False) -> tuple[dict, dict | None]:
    async with connect(f"ws://127.0.0.1:{port}/ear/v1") as ws:
        await ws.send(protocol.encode("hello", token="GOODTOKN", client={}, caps={}))
        await until(ws, "welcome")
        await ws.send(
            protocol.encode("session.start", session_id="s1", locale="en-US", mode="ambient")
        )
        for i in range(10):
            await ws.send(protocol.binary(protocol.KIND_PCM_IN, i, bytes(SECOND // 10)))
        final = await until(ws, "asr.final")
        if not stop:
            return final, None
        await ws.send(protocol.encode("session.stop", session_id="s1"))
        return final, await until(ws, "segments.sync")


def test_reconnect_resumes_the_session(monkeypatch):
    monkeypatch.setattr(asr, "AsrProcess", FakeAsr)
    monkeypatch.setattr(tts, "Speaker", FakeSpeaker)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    async def run():
        ready = asyncio.Event()
        task = asyncio.create_task(
            server.run("127.0.0.1", port, "GOODTOKN", "fake", Store(), advertise=False, ready=ready)
        )
        await ready.wait()
        try:
            before, _ = await one_second_of_session(port)
            await asyncio.sleep(0.5)  # the connection is down
            after, sync = await one_second_of_session(port, stop=True)
            return before, after, sync
        finally:
            task.cancel()

    before, after, sync = asyncio.run(run())
    assert (before["t0"], before["t1"]) == (0.0, 1.0)
    assert after["t0"] >= 0.5, "times count from when the session began, gap included"
    assert [(s["text"], s["t0"]) for s in sync["segments"]] == [
        ("second 1", 0.0),
        ("second 1", after["t0"]),
    ]
