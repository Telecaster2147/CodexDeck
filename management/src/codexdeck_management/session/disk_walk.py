"""Inspect ordinary files using directory descriptors, without opening file contents."""

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Event

_DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def _directory(path: Path, parent: int | None = None) -> Iterator[int]:
    if parent is None and (not path.is_absolute() or path == Path(path.anchor)):
        raise ValueError
    with ExitStack() as stack:
        for i, part in enumerate(path.parts, 1):
            if part == "..":
                raise ValueError
            before = os.stat(part, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode):
                raise NotADirectoryError
            flags = _DIRECTORY | (os.O_RDONLY if i == len(path.parts) else os.O_PATH)
            parent = os.open(part, flags, dir_fd=parent)
            stack.callback(os.close, parent)
            if not os.path.samestat(before, os.fstat(parent)):
                raise OSError
        assert parent is not None
        yield parent


def walk(
    homes: list[Path], visit: Callable[[Path, os.stat_result], None], stop: Event | None
) -> int:
    """Return a count of skipped entries. Never follow even a trusted session link."""
    main = Path.home() / ".codex"
    seen: set[tuple[int, int]] = set()
    warnings = 0

    def check() -> None:
        if stop is not None and stop.is_set():
            raise InterruptedError

    def descend(fd: int, home: Path, relative: Path) -> None:
        nonlocal warnings
        directory = os.fstat(fd)
        key = directory.st_dev, directory.st_ino
        if key in seen:
            return
        seen.add(key)
        with os.scandir(fd) as entries:
            for entry in entries:
                check()
                path = relative / entry.name
                try:
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        visit(path, info)
                    elif stat.S_ISDIR(info.st_mode):
                        if len(path.parts) > 128 or info.st_dev != directory.st_dev:
                            warnings += 1
                            continue
                        with _directory(Path(entry.name), fd) as child:
                            if not os.path.samestat(info, os.fstat(child)):
                                raise OSError
                            descend(child, home, path)
                    elif stat.S_ISLNK(info.st_mode):
                        if home == main or path.as_posix() not in {"sessions", "archived_sessions"}:
                            warnings += 1
                            continue
                        target = main / path
                        link = os.readlink(entry.name, dir_fd=fd)
                        if link not in (str(target), os.path.relpath(target, home)):
                            warnings += 1
                            continue
                        with _directory(target) as shared:
                            descend(shared, main, path)
                except InterruptedError:
                    raise
                except OSError:
                    warnings += 1

    check()
    for home in homes:
        check()
        try:
            with _directory(home) as root:
                descend(root, home, Path())
        except InterruptedError:
            raise
        except (ValueError, OSError):
            warnings += 1
    check()
    return warnings
