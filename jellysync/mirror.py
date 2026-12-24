"""Copy the music folder to the second server, without ever wiping it by accident."""

import os

from .proc import run


class MirrorError(Exception):
    pass


def command(cfg, *extra):
    m = cfg.mirror
    ssh = f"ssh -i '{m.key}' -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4"
    # No -p/-o/-g: the remote user may not own the files, which used to fail every run.
    return ["/usr/bin/rsync", "-rltz", "--omit-dir-times", "--delete-delay",
            "--partial-dir=.rsync-partial", "--timeout=120", "-e", ssh, *extra,
            f"{cfg.music_dir}/", f"{m.user}@{m.host}:{m.remote_dir}"]


def mirror(cfg, log, runner=run):
    m = cfg.mirror
    count = sum(len(files) for _, _, files in os.walk(cfg.music_dir))
    if count < m.min_files:
        raise MirrorError(f"only {count} local files (expected at least {m.min_files}); refusing to mirror")
    plan = runner(command(cfg, "--dry-run", "--itemize-changes"), timeout=1800)
    if not plan.ok:
        raise MirrorError(plan.last_error())
    lines = plan.out.splitlines()
    deletes = sum(l.startswith("*deleting") for l in lines)
    if deletes > m.max_delete:
        raise MirrorError(f"would delete {deletes} files on the server (limit {m.max_delete}); nothing was changed")
    sends = sum(l.startswith("<f") for l in lines)
    if not lines:
        return
    r = runner(command(cfg, f"--max-delete={m.max_delete}"), timeout=6 * 3600)
    if not r.ok and r.code != 24:  # 24: a file moved while copying; the next run gets it
        raise MirrorError(r.last_error())
    log(f"mirror: sent {sends} file(s), deleted {deletes}")
