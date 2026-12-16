"""Synchronous outbox for alerts; an async pump drains it to Telegram."""

from __future__ import annotations

import asyncio

from niftybot.logging_setup import get_logger

log = get_logger("notifier.outbox")


class Outbox:
    def __init__(self) -> None:
        self.queue: list[str] = []
        self.history: list[str] = []

    def send(self, text: str) -> None:
        log.info("outbox", text=text.splitlines()[0] if text else "")
        self.queue.append(text)
        self.history.append(text)

    async def drain(self, notifier) -> int:
        n = 0
        while self.queue:
            await notifier.send(self.queue.pop(0))
            n += 1
        return n

    async def pump(self, notifier, stop: asyncio.Event, every: float = 0.5) -> None:
        while not stop.is_set():
            await self.drain(notifier)
            await asyncio.sleep(every)
