"""A bounded disk spool for an edge router that is cut off from its gateway (the 72 h cover).

The RAM cache of the Zenoh publisher covers seconds to minutes and is emptied by a restart. This spool is written ONLY while nobody is
listening downstream (no flash wear while the link is up), holds the frames exactly as they would have gone out live, and is capped by
bytes AND age, oldest first. The gateway pulls it after the link is back (a queryable serves pages, see `spool_wire.py`) and tells the edge
how far it has stored, so the edge deletes only what is safely at the gateway.

It stores bytes and a time, nothing else: no decoding is done here. The CALLER decides what may be stored: radar ASTERIX categories (which carry or reveal the
radar's position) and unrecognised datagrams are never written (`spoolable` in edge_udp_ingress_bridge.py, counted as `withheld`), so the site never reaches this
file or the gateway's `history.backfill_raw`.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time

COMMIT_EVERY = 200          # frames per transaction: fewer disk writes than one per frame
COMMIT_MAX_AGE_S = 1.0      # but never hold a frame in memory longer than this


class Spool:
    def __init__(self, path: str, max_bytes: int, max_age_s: float, clock=time.time):
        self.path, self.max_bytes, self.max_age_s, self._clock = path, max(0, int(max_bytes)), float(max_age_s), clock
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS frames (seq INTEGER PRIMARY KEY AUTOINCREMENT, feed TEXT NOT NULL, ts REAL NOT NULL, size INTEGER NOT NULL, payload BLOB NOT NULL)")
        self._db.execute("CREATE INDEX IF NOT EXISTS frames_feed_seq ON frames (feed, seq)")
        self._pending: list[tuple[str, float, int, bytes]] = []
        self._pending_since = 0.0
        self.total = int(self._db.execute("SELECT COALESCE(SUM(size), 0) FROM frames").fetchone()[0])
        self.withheld = 0           # frames the caller refused to store (radar categories, see edge_udp_ingress_bridge.spoolable): counted, never written
        self.superseded = 0         # raw ASTERIX not kept because the same data is spooled as the translators' tracks
        self.dropped = 0            # frames that could not be stored (disk full, database error): counted, never fatal

    # -- writing -----------------------------------------------------------------------------------------------------------------
    def add(self, feed: str, ts: float, payload: bytes) -> None:
        if self.max_bytes <= 0 or len(payload) > self.max_bytes:
            self.dropped += 1
            return
        with self._lock:
            if not self._pending:
                self._pending_since = self._clock()
            self._pending.append((feed, float(ts), len(payload), bytes(payload)))
            if len(self._pending) >= COMMIT_EVERY or self._clock() - self._pending_since >= COMMIT_MAX_AGE_S:
                self._commit()

    def flush(self) -> None:
        with self._lock:
            self._commit()

    def _commit(self) -> None:
        if not self._pending:
            return
        rows, self._pending = self._pending, []
        try:
            self._db.execute("BEGIN")
            self._db.executemany("INSERT INTO frames (feed, ts, size, payload) VALUES (?, ?, ?, ?)", rows)
            self._db.execute("COMMIT")
            self.total += sum(r[2] for r in rows)
        except sqlite3.Error:
            self.dropped += len(rows)
            try:
                self._db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            return
        self._trim()

    def _trim(self) -> None:
        """Age first, then bytes: the oldest frames go first, whatever the feed."""
        try:
            cutoff = self._clock() - self.max_age_s
            self._db.execute("DELETE FROM frames WHERE ts < ?", (cutoff,))
            self.total = int(self._db.execute("SELECT COALESCE(SUM(size), 0) FROM frames").fetchone()[0])
            while self.total > self.max_bytes:
                row = self._db.execute("SELECT seq FROM frames ORDER BY seq LIMIT 1 OFFSET 99").fetchone()
                limit = row[0] if row else self._db.execute("SELECT MAX(seq) FROM frames").fetchone()[0]
                if limit is None:
                    break
                self._db.execute("DELETE FROM frames WHERE seq <= ?", (limit,))
                self.total = int(self._db.execute("SELECT COALESCE(SUM(size), 0) FROM frames").fetchone()[0])
        except sqlite3.Error:
            pass

    # -- reading (the queryable) -------------------------------------------------------------------------------------------------
    def page(self, feed: str, after_seq: int, max_frames: int, max_bytes: int):
        """Frames of `feed` after `after_seq`, oldest first, at most `max_frames` and about `max_bytes` (always at least one if any exist)."""
        self.flush()
        out, used = [], 0
        with self._lock:
            try:
                cursor = self._db.execute("SELECT seq, ts, payload FROM frames WHERE feed = ? AND seq > ? ORDER BY seq LIMIT ?", (feed, int(after_seq), int(max_frames)))
                for seq, ts, payload in cursor:
                    if out and used + len(payload) > max_bytes:
                        break
                    out.append((seq, ts, bytes(payload)))
                    used += len(payload)
            except sqlite3.Error:
                return []
        return out

    def ack(self, feed: str, up_to_seq: int) -> int:
        """The gateway has stored everything of `feed` up to `up_to_seq`: delete it. Returns how many frames went."""
        self.flush()
        with self._lock:
            try:
                cur = self._db.execute("DELETE FROM frames WHERE feed = ? AND seq <= ?", (feed, int(up_to_seq)))
                self.total = int(self._db.execute("SELECT COALESCE(SUM(size), 0) FROM frames").fetchone()[0])
                return cur.rowcount
            except sqlite3.Error:
                return 0

    def stats(self) -> dict:
        self.flush()
        with self._lock:
            try:
                frames, oldest, newest = self._db.execute("SELECT COUNT(*), MIN(ts), MAX(seq) FROM frames").fetchone()
            except sqlite3.Error:
                frames, oldest, newest = 0, None, None
        return {"frames": int(frames or 0), "bytes": self.total, "oldest": oldest, "newest_seq": newest, "dropped": self.dropped, "withheld": self.withheld, "superseded": self.superseded,
                "max_bytes": self.max_bytes, "max_age_s": self.max_age_s}

    def close(self) -> None:
        self.flush()
        with self._lock:
            self._db.close()
