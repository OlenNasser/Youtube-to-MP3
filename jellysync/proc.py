"""Run external programs so that nothing can hang forever or be left behind."""

import os
import re
import signal
import subprocess
from dataclasses import dataclass


@dataclass
class Result:
    code: int
    out: str
    err: str
    timed_out: bool = False

    @property
    def ok(self):
        return self.code == 0 and not self.timed_out

    def last_error(self):
        """The most useful single line for logs and the status screen."""
        if self.timed_out:
            return "timed out"
        text = re.sub(r"\x1b\[[\d;]*m", "", self.err or self.out)  # no colour codes
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        errors = [l for l in lines if "error" in l.lower()]
        return (errors or lines or [f"exit code {self.code}"])[-1][:300]


def run(cmd, timeout, env=None, cwd=None):
    """Run cmd with no stdin. On timeout the whole process group is killed."""
    try:
        p = subprocess.Popen(
            [str(c) for c in cmd], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors="replace", start_new_session=True,
            env={**os.environ, **(env or {})}, cwd=cwd,
        )
    except OSError as e:
        return Result(127, "", f"error: cannot start {cmd[0]}: {e.strerror}")
    try:
        out, err = p.communicate(timeout=timeout)
        return Result(p.returncode, out, err)
    except subprocess.TimeoutExpired:
        _kill_group(p)
        out, err = p.communicate()
        return Result(p.returncode, out, err, timed_out=True)
    except BaseException:
        _kill_group(p)
        p.wait()
        raise


def _kill_group(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
