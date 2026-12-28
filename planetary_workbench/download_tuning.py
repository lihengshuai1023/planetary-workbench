"""Adaptive ShadowCam transfers. No probes, extra products or route changes."""
import sqlite3
import threading
import time

ENGINE = "aria2-auto"
CONNECTION_LIMIT = 12
# Keep the same connection budget as the old dual-image mode. A single
# remaining image may still use all six connections supported by the relay.
PROFILES = {4: 3, 2: 6, 3: 4, 6: 2, 1: 6}
WINDOW = 15


class AddressRates:
    """Share live measurements across the direct relays of one batch only."""

    def __init__(self):
        self.lock = threading.Lock()
        self.rates = {}
        self.turn = 0

    def order(self, addresses):
        # Only reorder this resolution. Never inject a cached or unapproved address.
        with self.lock:
            self.turn += 1
            i = (self.turn - 1) % len(addresses)
            ordered = list(addresses[i:]) + list(addresses[:i])
            if self.turn % 5 and all(ip in self.rates for ip in addresses):
                best = max(addresses, key=self.rates.get)
                if self.rates[best] > 1.15 * self.rates[ordered[0]]:
                    ordered.remove(best)
                    ordered.insert(0, best)
            return ordered

    def report(self, ip, received, elapsed):
        if elapsed < 2 or (received < 32768 and elapsed < 5):
            return
        with self.lock:
            rate = received / elapsed
            self.rates[ip] = .6 * self.rates.get(ip, rate) + .4 * rate

    def unavailable(self, ip):
        with self.lock:
            self.rates[ip] = 0


class Tuning:
    """The scheduler learns from whole, stable windows of actual progress."""

    def __init__(self, store, route):
        self.store = store
        self.route = route
        self.addresses = AddressRates()
        self.sample = None
        self.failures = 0
        try:
            with store.connection() as db:
                self.scores = {n: speed for n, speed in db.execute(
                    "SELECT slots,bps FROM download_profiles WHERE route=? AND sampled_at>?",
                    (route, time.time() - 7 * 86400)) if n in PROFILES and n > 1 and speed > 0}
        except sqlite3.Error:
            self.scores = {}
        self.slots = max(self.scores, key=self.scores.get, default=4)

    def allocation(self, available, active):
        """Return target slots and connections for the next file, or zero to wait."""
        slots = max(n for n in PROFILES if n <= min(self.slots, available))
        if self.failures >= 2:
            slots = 1
        count = 3 if self.failures >= 2 else PROFILES[slots]
        # During a profile transition, keep healthy files running and fill any
        # available connection budget without waiting for all old files to end.
        if (len(active) >= max(PROFILES) or (slots == 1 and active)
                or sum(active) + count > CONNECTION_LIMIT):
            return slots, 0
        return slots, count

    def result(self, success):
        self.failures = 0 if success else self.failures + 1
        if not success:
            self.sample = None

    def observe(self, active):
        # Exclude old partials, disk checks, mixed profiles and startup. Until the
        # next file starts, no healthy connection is stopped to test a profile.
        n = len(active)
        if n < 2 or n not in PROFILES or any(
                f.get("status") != "downloading" or f.get("aria_speed") is None
                or f.get("smart_connections") != PROFILES[n] for f in active):
            self.sample = None
            return
        key = tuple((f["id"], f.get("connection_retries", 0)) for f in active)
        stamp = time.monotonic()
        total = sum(f["downloaded_bytes"] for f in active)
        previous = self.sample
        if not previous or key != previous[0] or total < previous[2]:
            self.sample = (key, stamp, total)
            return
        elapsed = stamp - previous[1]
        if elapsed < WINDOW:
            return
        self.sample = (key, stamp, total)
        speed = (total - previous[2]) / elapsed
        if speed <= 0:
            return
        prior = self.scores.get(n, speed)
        self.scores[n] = .4 * prior + .6 * speed
        try:
            with self.store.connection() as db:
                db.execute("INSERT OR REPLACE INTO download_profiles VALUES(?,?,?,?)",
                           (self.route, n, self.scores[n], time.time()))
        except sqlite3.Error:
            pass  # Optional tuning history must not invalidate a transfer.
        # Try unmeasured configurations first. Re-evaluate a measured winner
        # when its sustained throughput drops substantially.
        if self.slots != n:
            return
        unseen = [v for v in PROFILES if v > 1 and v not in self.scores]
        if unseen:
            self.slots = unseen[0]
        elif speed < .6 * prior:
            self.slots = max((v for v in self.scores if v != n), key=self.scores.get, default=2)
        else:
            self.slots = max(self.scores, key=self.scores.get)


class SlowTransfer:
    """Detect sustained loss of useful progress without reacting to brief dips."""

    def __init__(self):
        self.sample = None
        self.peak = 0

    def stalled(self, done):
        now = time.monotonic()
        if self.sample is None or done < self.sample[1]:
            self.sample = (now, done)
            return False
        elapsed = now - self.sample[0]
        if elapsed < 30:
            return False
        rate = (done - self.sample[1]) / elapsed
        self.sample = (now, done)
        self.peak = max(rate, self.peak * .9)
        return rate < max(4096, min(32768, self.peak * .1))
