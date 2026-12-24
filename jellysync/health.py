"""Speak up when something stays broken. The old sync failed for months without a word."""

import os
import time

from .proc import run

HOUR = 3600
# How long each part may keep failing before it is worth bothering anyone.
GRACE = {"playlist": 6 * HOUR, "songs": 0, "mirror": 24 * HOUR, "update": 14 * 24 * HOUR, "disk": 0,
         "history": 48 * HOUR, "recap": 72 * HOUR}
REMIND_EVERY = 7 * 24 * HOUR


def grace(part):
    return GRACE.get(part.split(":")[0], 6 * HOUR)


def problems(store, now=None):
    now = now or time.time()
    return [h for h in store.health() if h["failing_since"] and now - h["failing_since"] >= grace(h["part"])]


def report(cfg, store, log):
    now = time.time()
    broken = {h["part"] for h in problems(store, now)}
    for h in store.health():
        part = h["part"]
        if part in broken and now - (h["notified"] or 0) >= REMIND_EVERY:
            if _send(cfg, f"{part} has a problem: {h['last_error']}", log):
                store.set_notified(part, now)
        elif not h["failing_since"] and h["notified"]:
            if _send(cfg, f"{part} is working again", log):
                store.set_notified(part, None)


def _send(cfg, message, log):
    log(f"NOTICE: {message}")
    if not cfg.notify_command:
        return True
    env = {}
    if "DBUS_SESSION_BUS_ADDRESS" not in os.environ:
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{os.getuid()}/bus"
    r = run([*cfg.notify_command, message], timeout=30, env=env)
    if not r.ok:
        log(f"could not send the notice: {r.last_error()}")
    return r.ok
