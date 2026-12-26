"""Speak up when something stays broken. The old sync failed for months without a word."""

import json
import os
import time
import urllib.error
import urllib.request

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
    """Tell every channel once about each lasting problem, weekly while it lasts, and when it is over.

    Each channel is remembered by itself: one that fails is tried again on the next pass,
    without repeating the message on the others."""
    now = time.time()
    broken = {h["part"] for h in problems(store, now)}
    health, told = store.health(), store.get("notices", {})
    for name, send in _channels(cfg, log).items():
        before = told.get(name, {})
        after = told[name] = {h["part"]: before[h["part"]] for h in health if h["part"] in before}
        for h in health:
            part = h["part"]
            if part in broken and now - after.get(part, 0) >= REMIND_EVERY:
                if _try(name, send, part, h["last_error"] or "unknown error", log):
                    after[part] = now
            elif not h["failing_since"] and part in after:
                if _try(name, send, part, None, log):
                    del after[part]
        store.put("notices", told)  # at once, so that a crash cannot repeat a message


def test(cfg, log):
    """Send a trial message everywhere. True if all of them arrived."""
    return all([_try(name, send, "test", "this is only a test, nothing is wrong", log)
                for name, send in _channels(cfg, log).items()])


def _channels(cfg, log):
    """{name: function(part, error)}; error is None when the part works again."""
    found = {"log": lambda part, error: log(f"NOTICE: {_text(part, error)}")}
    if cfg.notify_command:
        found["desktop"] = lambda part, error: _desktop(cfg.notify_command, _text(part, error))
    if cfg.discord_webhook:
        found["discord"] = lambda part, error: _discord(cfg.discord_webhook, part, error)
    return found


def _text(part, error):
    return f"{part} has a problem: {error}" if error else f"{part} is working again"


def _try(name, send, part, error, log):
    try:
        send(part, error)
        return True
    except (OSError, ValueError) as e:
        log(f"could not send the {name} notice: {e}")
        return False


def _desktop(command, message):
    env = {}
    if "DBUS_SESSION_BUS_ADDRESS" not in os.environ:
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{os.getuid()}/bus"
    r = run([*command, message], timeout=30, env=env)
    if not r.ok:
        raise OSError(r.last_error())


def _discord(webhook, part, error):
    """The webhook address is a password: whoever has it can post. It must never reach a log."""
    if error:
        quoted = error.replace("`", "'")[:1500]
        text = f"\u26a0\ufe0f **{part}** has a problem:\n```\n{quoted}\n```"
    else:
        text = f"\u2705 **{part}** is working again"
    body = json.dumps({"username": "jellysync", "content": text, "allowed_mentions": {"parse": []}}).encode()
    request = urllib.request.Request(webhook, body, {"Content-Type": "application/json", "User-Agent": "jellysync/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=20):
            pass
    except urllib.error.HTTPError as e:
        raise OSError("the webhook no longer exists" if e.code == 404 else f"Discord answered HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise OSError(f"cannot reach Discord: {e.reason}") from None
