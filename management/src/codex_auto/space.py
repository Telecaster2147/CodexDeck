"""Share immutable installed files without sharing Home state."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
from contextlib import ExitStack
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from .homes import home_path, list_homes
from .plugin_space import GIT_PACKS, REMOTE_CACHE, extra_files
from .storage import write_auto_config

PACKAGE = Path("packages/app-server-daemon")
RELEASE = re.compile(r"\d+\.\d+\.\d+[A-Za-z0-9_.-]*")


def _local_directory(home: Path, relative: Path) -> bool:
    path = home / relative
    return path.is_dir() and path.resolve() == path


def _files(home: Path, package_locked: bool):
    releases = PACKAGE / "releases"
    if package_locked and _local_directory(home, releases):
        for release in (home / releases).iterdir():
            if not RELEASE.fullmatch(release.name) or release.is_symlink() or not release.is_dir():
                continue
            manifest = release / "codex-package.json"
            if not manifest.is_file() or manifest.is_symlink():
                continue
            for part in ("bin", "codex-path"):
                directory = release / part
                if directory.is_dir() and not directory.is_symlink():
                    for path in directory.iterdir():
                        yield path.relative_to(home)
            resources = release / "codex-resources"
            if resources.is_dir() and not resources.is_symlink():
                for directory, _, filenames in os.walk(resources, followlinks=False):
                    yield from ((Path(directory) / name).relative_to(home) for name in filenames)
    yield from extra_files(home)


def _identity(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid, info.st_size,
            info.st_mtime_ns)


def _file_version(info: os.stat_result) -> tuple:
    return (*_identity(info), info.st_ctime_ns, info.st_nlink)


def _managed_homes() -> list[Path]:
    homes: dict[tuple[int, int] | Path, Path] = {}
    for name in list_homes():
        home = home_path(name).resolve()
        try:
            info = home.stat()
        except FileNotFoundError:
            homes.setdefault(home, home)
        else:
            homes.setdefault((info.st_dev, info.st_ino), home)
    return list(homes.values())


def _attributes(fd: int) -> tuple[tuple[str, bytes], ...]:
    return tuple((name, os.getxattr(fd, name)) for name in sorted(os.listxattr(fd)))


def _install_directories(home: Path, target: Path):
    releases = PACKAGE / "releases"
    cache = REMOTE_CACHE
    packs = GIT_PACKS
    for relative in (releases, cache, packs):
        if not _local_directory(home, relative):
            continue
        directory = home / relative
        yield directory
        if relative == cache or (relative == releases and home == target):
            for child in directory.iterdir():
                if child.is_symlink() or not child.is_dir():
                    continue
                if relative == cache:
                    yield child
                elif RELEASE.fullmatch(child.name):
                    yield child
                    yield child / "bin"
                    yield child / "codex-path"
                    resources = child / "codex-resources"
                    if not resources.is_symlink():
                        for root, _, _ in os.walk(resources, followlinks=False):
                            yield Path(root)


def _install_signature(homes: list[Path], target: Path) -> str:
    versions = {}
    for home in homes:
        entries = versions[str(home)] = {}
        # Files can be changed in place without changing any directory timestamp.
        installed = (home / path for path in _files(home, True))
        for entry in chain(_install_directories(home, target), installed):
            try:
                info = entry.lstat()
            except FileNotFoundError:
                continue
            entries[str(entry.relative_to(home))] = _file_version(info)
    return hashlib.sha256(json.dumps(versions, sort_keys=True).encode()).hexdigest()


def deduplicate_installs(target: Path | None = None) -> int:
    if target is None:
        saved, _ = _deduplicate(None)
        return saved
    homes = _managed_homes()
    target = target.resolve()
    if target not in homes:
        return 0
    marker = target / ".codex-auto-install-scan.json"
    signature = _install_signature(homes, target)
    try:
        previous = json.loads(marker.read_bytes())
        if (isinstance(previous, dict) and previous.get("install_signature") == signature
                and 0 <= time.time() - marker.stat().st_mtime < 86400):
            return 0
    except (OSError, ValueError):
        pass
    saved, complete = _deduplicate(target)
    if complete and signature == _install_signature(homes, target) and target.is_dir():
        write_auto_config(marker, {"install_signature": signature})
    return saved


@dataclass(frozen=True)
class InstallLink:
    source: Path
    destination: Path
    source_info: os.stat_result
    destination_info: os.stat_result
    attributes: tuple[tuple[str, bytes], ...]
    install_version: str


def _install_version(relative: Path) -> str:
    releases = PACKAGE / "releases"
    if relative.is_relative_to(releases):
        return f"app-server-daemon/{relative.relative_to(releases).parts[0]}"
    if relative.is_relative_to(REMOTE_CACHE):
        return "/".join(relative.relative_to(REMOTE_CACHE).parts[:2])
    return "git-packs"


def _scan_installs(stack: ExitStack, target: Path | None, *, observe: list[Path] | None = None):
    homes = _managed_homes() if observe is None else observe
    if target is not None and target not in homes:
        raise ValueError(f"不受管理的 Home：{target}")
    files = {}
    blockers = []
    for home in homes:
        locked = False
        if _local_directory(home, PACKAGE):
            try:
                lock = stack.enter_context(os.fdopen(
                    os.open(home / PACKAGE / "install.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb",
                ))
                if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                    raise OSError("install.lock must be a regular file")
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if observe is not None:
                    # Estimates are advisory. Never hold up native updates during hashing.
                    lock.close()
                locked = True
            except OSError:
                if _local_directory(home, PACKAGE / "releases"):
                    blockers.append(f"{home} · App Server 安装锁不可用")
        for relative in sorted(_files(home, locked)):
            path = home / relative
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_size == 0 or path.resolve() != path:
                continue
            key = (relative, info.st_dev, info.st_uid, info.st_gid, info.st_mode, info.st_size)
            files.setdefault(key, []).append((home, path, info))

    links = []
    for (relative, *_), candidates in files.items():
        if target is not None and not any(home == target for home, _, _ in candidates):
            continue
        if len({info.st_ino for _, _, info in candidates}) < 2:
            continue
        hashes = {}
        originals = {}
        for home, path, info in sorted(candidates, key=lambda item: (item[0] == target, item[1])):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    current = os.fstat(stream.fileno())
                    version = _file_version(info)
                    if _file_version(current) != version:
                        continue
                    digest = hashes.get(version)
                    if digest is None:
                        digest = hashlib.file_digest(stream, "sha256").digest(), _attributes(fd)
                        if _file_version(os.fstat(stream.fileno())) != version:
                            continue
                        hashes[version] = digest
                original, source = originals.setdefault(digest, (path, info))
                if original != path and (target is None or home == target) and source.st_ino != info.st_ino:
                    links.append(InstallLink(
                        original, path, source, info, digest[1], _install_version(relative),
                    ))
            except OSError:
                continue
    return homes, blockers, links


def _open_local_file(stack: ExitStack, path: Path) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stack.callback(os.close, fd)
    return fd


def _replace_install_file(item: InstallLink, versions: dict[tuple, tuple]) -> int:
    if item.destination.resolve() != item.destination or item.source.resolve() != item.source:
        raise FileNotFoundError(item.destination)
    with ExitStack() as stack:
        source_fd = _open_local_file(stack, item.source)
        destination_fd = _open_local_file(stack, item.destination)
        for fd, planned in ((source_fd, item.source_info), (destination_fd, item.destination_info)):
            expected = versions.get(_identity(planned), _file_version(planned))
            if _file_version(os.fstat(fd)) != expected or _attributes(fd) != item.attributes:
                raise FileNotFoundError(item.destination)
        source = os.fstat(source_fd)
        current = os.fstat(destination_fd)
        temp = stack.enter_context(tempfile.TemporaryDirectory(prefix=".dedup-", dir=item.destination.parent))
        link = Path(temp) / "file"
        os.link(item.source, link, follow_symlinks=False)
        linked = link.lstat()
        if (_identity(linked) != _identity(source) or linked.st_nlink != source.st_nlink + 1
                or _attributes(source_fd) != item.attributes
                or _file_version(item.destination.lstat()) != _file_version(current)):
            raise FileNotFoundError(item.destination)
        link.replace(item.destination)
        # Our earlier links legitimately change inode versions for later candidates.
        versions[_identity(source)] = _file_version(os.fstat(source_fd))
        versions[_identity(current)] = _file_version(os.fstat(destination_fd))
    return current.st_blocks * 512 if current.st_nlink == 1 else 0


def _apply_installs(links: list[InstallLink], *, strict: bool = False) -> int:
    saved = 0
    versions: dict[tuple, tuple] = {}
    for item in links:
        try:
            saved += _replace_install_file(item, versions)
        except OSError:
            if strict:
                raise RuntimeError(f"安装文件已变化，已停止后续去重：{item.destination}") from None
    return saved


def _deduplicate(target: Path | None) -> tuple[int, bool]:
    with ExitStack() as stack:
        _, blockers, links = _scan_installs(stack, target)
        return _apply_installs(links), not blockers


def _reclaim_by_version(links: list[InstallLink]) -> list[dict]:
    pending = {}
    versions: dict[str, dict] = {}
    for item in links:
        group = versions.setdefault(item.install_version, {"files": 0, "estimated_reclaim": 0})
        group["files"] += 1
        info = item.destination_info
        inode = (info.st_dev, info.st_ino)
        pending[inode] = remaining = pending.get(inode, info.st_nlink) - 1
        if remaining == 0:
            group["estimated_reclaim"] += info.st_blocks * 512
    return [{"version": version, **versions[version]} for version in sorted(versions)]


def estimate_installs(homes: list[Path]) -> int | None:
    """Report an estimate only. No approval signature or executable plan is returned."""
    with ExitStack() as stack:
        _, blockers, links = _scan_installs(stack, None, observe=homes)
        if blockers:
            return None
        return sum(group["estimated_reclaim"] for group in _reclaim_by_version(links))


def inspect_installs(target: Path | None = None, *, expected: str | None = None) -> dict:
    """Estimate using the same immutable-file allowlist and hashes as execution."""
    target = target.resolve() if target is not None else None
    with ExitStack() as stack:
        homes, blockers, links = _scan_installs(stack, target)
        versions = _reclaim_by_version(links)
        result = {
            "homes": [str(home) for home in homes],
            "blockers": blockers,
            "targets": [
                {"source": str(item.source), "path": str(item.destination),
                 "bytes": item.destination_info.st_size}
                for item in links
            ],
            "versions": versions,
            "estimated_reclaim": sum(item["estimated_reclaim"] for item in versions),
        }
        identities = [(str(home), home.stat().st_dev, home.stat().st_ino)
                      if home.is_dir() else (str(home), None, None) for home in homes]
        identities_by_link = [(_file_version(item.source_info), _file_version(item.destination_info))
                    for item in links]
        result["signature"] = hashlib.sha256(
            json.dumps([result, identities, identities_by_link], sort_keys=True).encode()
        ).hexdigest()
        if expected is not None:
            if expected != result["signature"] or blockers:
                raise RuntimeError("安装范围变化或被占用，请重新预览。")
            result["saved"] = _apply_installs(links, strict=True)
        return result


def run_dedup(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="codex-a dedup-installs", allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("-e", "--execute", action="store_true", help="执行安装文件去重")
    mode.add_argument("--dry-run", action="store_true", help="只估算可去重的安装文件（默认）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--home", type=Path, help="仅改动这个受管理 Home 的重复文件")
    parser.add_argument("--expect", help="只执行与指定签名相同的预览")
    args = parser.parse_args(argv)
    if args.expect is not None and not args.execute:
        parser.error("--expect 需配合 --execute")
    try:
        target = args.home.expanduser().resolve() if args.home else None
        result = inspect_installs(target)
        if args.execute:
            expected = args.expect if args.expect is not None else result["signature"]
            result = inspect_installs(target, expected=expected)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            for reason in result["blockers"]:
                print(reason, file=sys.stderr)
            if not args.execute:
                print(f"待去重 {len(result['targets'])} 个文件，预计回收 {result['estimated_reclaim']} 字节。")
                for version in result["versions"]:
                    print(f"{version['version']} · {version['files']} 个文件 · {version['estimated_reclaim']} 字节")
                print("使用 -e 执行。")
            else:
                print(f"已去重安装文件，回收 {result['saved']} 字节。")
        return 2 if result["blockers"] else 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
