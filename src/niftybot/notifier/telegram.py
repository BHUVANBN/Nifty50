"""Telegram transport. `Notifier` sends messages; `TelegramPoller` reads updates.

The real transport wraps python-telegram-bot's `Bot` (long polling, outbound only,
so the VM needs no inbound port). Tests use `FakeTransport`.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from niftybot.logging_setup import get_logger
from niftybot.notifier.router import CommandRouter, Incoming

log = get_logger("notifier.telegram")


class Transport(Protocol):
    async def send(self, chat_id: int, text: str) -> None: ...
    async def delete(self, chat_id: int, message_id: int) -> None: ...
    async def poll(self, offset: int | None) -> list[tuple[int, Incoming]]: ...


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.deleted: list[tuple[int, int]] = []
        self.inbox: list[tuple[int, Incoming]] = []

    async def send(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))

    async def delete(self, chat_id: int, message_id: int) -> None:
        self.deleted.append((chat_id, message_id))

    async def poll(self, offset: int | None) -> list[tuple[int, Incoming]]:
        out = [(uid, m) for uid, m in self.inbox if offset is None or uid >= offset]
        self.inbox = []
        return out


class PTBTransport:
    """python-telegram-bot implementation (network)."""

    def __init__(self, token: str):
        from telegram import Bot
        self.bot = Bot(token)

    async def send(self, chat_id: int, text: str) -> None:
        await self.bot.send_message(chat_id=chat_id, text=text)

    async def delete(self, chat_id: int, message_id: int) -> None:
        await self.bot.delete_message(chat_id=chat_id, message_id=message_id)

    async def poll(self, offset: int | None) -> list[tuple[int, Incoming]]:
        ups = await self.bot.get_updates(offset=offset, timeout=20,
                                         allowed_updates=["message"])
        out = []
        for u in ups:
            if u.message and u.message.text is not None:
                out.append((u.update_id, Incoming(u.message.chat_id, u.message.message_id,
                                                  u.message.text)))
            else:
                out.append((u.update_id, Incoming(0, 0, "")))
        return out


class Notifier:
    """Outbound messages to the owner only. Failures are logged, never raised."""

    def __init__(self, transport: Transport, owner_chat_id: int | None):
        self.t = transport
        self.owner = owner_chat_id

    async def send(self, text: str) -> None:
        if self.owner is None:
            log.warning("notifier_no_owner", text=text)
            return
        try:
            await self.t.send(self.owner, text)
        except Exception as e:  # noqa: BLE001
            log.error("telegram_send_failed", error=str(e))


class TelegramPoller:
    def __init__(self, transport: Transport, router: CommandRouter):
        self.t = transport
        self.router = router
        self.offset: int | None = None

    async def poll_once(self) -> int:
        updates = await self.t.poll(self.offset)
        for uid, msg in updates:
            self.offset = uid + 1
            if not msg.text:
                continue
            reply = self.router.handle(msg)
            if reply.delete_incoming:
                try:
                    await self.t.delete(msg.chat_id, msg.message_id)
                except Exception as e:  # noqa: BLE001
                    log.error("telegram_delete_failed", error=str(e))
            if reply.text:
                await self.t.send(msg.chat_id, reply.text)
        return len(updates)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.poll_once()
            except Exception as e:  # noqa: BLE001
                log.error("telegram_poll_failed", error=str(e))
                await asyncio.sleep(5)
