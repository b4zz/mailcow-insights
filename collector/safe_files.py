"""Files that root shares with the containers of Insights.

The app and the fail2ban copier own some folders here, so somebody who takes one of them over could put a link where a
root script is about to read or write. Every folder on the way is therefore opened without following links, new files
get a name nobody can know in advance, and owner and mode are set on the open file, never on a path.

Also used by install.sh:  safe_files.py folder PATH UID GID MODE
"""
import contextlib
import json
import os
import secrets
import stat
import sys

BASE = "/opt/mailcow-insights"      # only root can change this folder and what is directly in it
LIMIT = 64 * 1024 * 1024


@contextlib.contextmanager
def opened(path, make=False):
    """A descriptor of a folder below BASE. A link anywhere on the way is an error."""
    parts = os.path.relpath(path, BASE).split("/")
    if ".." in parts:
        raise ValueError(f"{path} is not in {BASE}")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(BASE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            if make:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            below = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = below
        yield fd
    finally:
        os.close(fd)


def folder(path, uid, gid, mode):
    """Makes the folder if needed and sets who may use it."""
    with opened(path, make=True) as fd:
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)


def write_json(path, data, uid=0, gid=0, mode=0o600, **how):
    """Replaces a file in one go. A link in its place is replaced, not followed."""
    where, name = os.path.split(path)
    tmp = f"{name}.{secrets.token_hex(8)}.tmp"
    with opened(where) as d:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=d)
        try:
            with open(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, **how)
                f.flush()
                os.fchown(f.fileno(), uid, gid)
                os.fchmod(f.fileno(), mode)
            os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=d)
            raise


def read_json(path, limit=LIMIT):
    """Raises OSError or ValueError for anything but an ordinary file with JSON of a reasonable size."""
    where, name = os.path.split(path)
    with opened(where) as d:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)    # NONBLOCK: a pipe must not hold us up
        with open(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError(f"{name} is not a file")
            raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{name} is too large")
    try:
        return json.loads(raw)
    except RecursionError:
        raise ValueError(f"{name} is nested too deeply")


def names(path):
    """What is in a folder; nothing if it is not there."""
    try:
        with opened(path) as d:
            return sorted(os.listdir(d))
    except FileNotFoundError:
        return []


def age(path, now):
    """Seconds since a file was changed."""
    where, name = os.path.split(path)
    with opened(where) as d:
        return now - os.stat(name, dir_fd=d, follow_symlinks=False).st_mtime


def remove(path):
    """Takes away a file or a link. True if it is gone; a folder in its place stays."""
    where, name = os.path.split(path)
    try:
        with opened(where) as d:
            os.unlink(name, dir_fd=d)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"{name} could not be removed: {e}", flush=True)
        return False
    return True


if __name__ == "__main__":
    if len(sys.argv) != 6 or sys.argv[1] != "folder":
        sys.exit("safe_files.py folder PATH UID GID MODE")
    folder(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5], 8))
