"""Cancellable async network operations behind the synchronous agent interface."""
from __future__ import annotations

import asyncio
import queue
import threading
from contextlib import suppress


class OperationCancelled(Exception):
    pass


async def cancellable(operation, cancelled):
    """Cancel the actual I/O task, including connection/header waits and backoff."""
    task = asyncio.create_task(operation)

    async def watch():
        while not cancelled():
            await asyncio.sleep(.05)
        task.cancel()

    watcher = asyncio.create_task(watch())
    try:
        if cancelled():
            task.cancel()
        return await task
    except asyncio.CancelledError:
        raise OperationCancelled() from None
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


class AsyncIO:
    """A provider is owned by one run; cancellation remains set for that run."""
    def __init__(self):
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()

    def iterate(self, factory):
        if self.cancelled.is_set():
            raise OperationCancelled()
        messages = queue.Queue(maxsize=64)
        closed = threading.Event()

        def stopped():
            return self.cancelled.is_set() or closed.is_set()

        async def send(item):
            while True:
                try:
                    messages.put_nowait(item)
                    return
                except queue.Full:
                    await asyncio.sleep(.01)

        async def produce():
            async for item in factory():
                await send(("item", item))

        async def run():
            try:
                await cancellable(produce(), stopped)
            except Exception as error:
                # The consumer drains the queue while waiting for cleanup.
                await send(("error", error))
            finally:
                await send(("end", None))

        worker = threading.Thread(target=lambda: asyncio.run(run()), name="model-io", daemon=True)
        worker.start()
        try:
            while True:
                kind, value = messages.get()
                if kind == "end":
                    break
                if kind == "error":
                    raise value
                yield value
        finally:
            closed.set()
            # Drain bounded output so an abandoned iterator cannot strand cleanup.
            while worker.is_alive():
                try:
                    messages.get(timeout=.05)
                except queue.Empty:
                    pass
            worker.join()
