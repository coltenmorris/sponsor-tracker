"""Send Claude calls as Message Batches (half price) without restructuring the sync.

Each thread is handled by its own worker thread, running the normal code. Only one worker runs
tracker code at a time (they share one lock), so nothing else needs to be thread-safe. When a
worker calls Claude it parks its request and waits. Once every running worker is parked (or
done), the parked requests go out together as one batch; when the batch ends, each worker gets
its own result and carries on. A careful read (timeline, read, audit) is three rounds.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("tracker")


class BatchError(RuntimeError):
    pass


class Batcher:
    def __init__(self, client, poll_seconds: float = 15, max_wait_minutes: float = 40):
        self.client = client
        self.poll = poll_seconds
        self.max_wait = max_wait_minutes * 60
        self.cv = threading.Condition()
        self.queue: list[tuple[dict, dict]] = []
        self.active = 0
        self.batches = 0

    # called by a worker (holding the lock) instead of client.messages.create
    def call(self, **params):
        slot: dict = {}
        self.queue.append((params, slot))
        self.cv.notify_all()
        while "result" not in slot and "error" not in slot:
            self.cv.wait()
        if "error" in slot:
            raise slot["error"]
        return slot["result"]

    def run_all(self, jobs) -> None:
        """Run each job (a no-argument function) in its own worker; return when all are done."""
        if not jobs:
            return

        def worker(job):
            with self.cv:
                try:
                    job()
                except Exception:  # jobs handle their own errors; never leave the round hanging
                    log.exception("A batched job failed")
                finally:
                    self.active -= 1
                    self.cv.notify_all()

        with self.cv:
            self.active = len(jobs)
            threads = [threading.Thread(target=worker, args=(j,), daemon=True) for j in jobs]
            for t in threads:
                t.start()
            while self.active > 0:
                if self.queue and len(self.queue) == self.active:
                    batch, self.queue = self.queue, []
                    self._send(batch)
                    self.cv.notify_all()
                else:
                    self.cv.wait()
        for t in threads:
            t.join()

    def _send(self, batch: list[tuple[dict, dict]]) -> None:
        from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
        from anthropic.types.messages.batch_create_params import Request

        self.batches += 1
        try:
            mb = self.client.messages.batches.create(requests=[
                Request(custom_id=f"r{i}", params=MessageCreateParamsNonStreaming(**params))
                for i, (params, _) in enumerate(batch)])
            start = time.monotonic()
            while mb.processing_status != "ended":
                if time.monotonic() - start > self.max_wait:
                    try:
                        self.client.messages.batches.cancel(mb.id)
                    except Exception:
                        pass
                    raise BatchError(f"batch not finished after {self.max_wait / 60:.0f} minutes")
                time.sleep(self.poll)
                mb = self.client.messages.batches.retrieve(mb.id)
            got = {}
            for res in self.client.messages.batches.results(mb.id):
                got[res.custom_id] = res.result
            log.info("Batch %d: %d request(s) done in %.0fs", self.batches, len(batch), time.monotonic() - start)
        except Exception as e:
            for _, slot in batch:
                slot["error"] = e if isinstance(e, BatchError) else BatchError(f"batch failed: {type(e).__name__}")
            return
        for i, (_, slot) in enumerate(batch):
            r = got.get(f"r{i}")
            if r is not None and getattr(r, "type", None) == "succeeded":
                slot["result"] = r.message
            else:
                slot["error"] = BatchError(f"request {getattr(r, 'type', 'missing')}")
