"""Where projects live: one folder per project under a single root, named by a validated slug.

Nothing a client sends ever becomes a path except through ``ProjectStore.path``, which accepts
only ``SLUG_PATTERN`` (lowercase letters, digits, ``-`` and ``_``).

Resource safety (the API treats clients as untrusted):

* Writers to one project are serialised with a per-project lock that **fails fast** (``BusyError``)
  instead of queueing, so waiting requests cannot pile up and starve the thread pool.
* Heavy work (decoding a map, simulating) is limited to a few at a time; further requests get
  ``OverloadedError`` rather than exhausting memory.
* Loaded projects sit in a small LRU cache keyed by the file's modification stamp, so a map is
  decoded once rather than on every request, and external edits are picked up.
* The number of projects is capped.
"""

import re
import threading
from collections import OrderedDict
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mapsimulation.project import Project, ProjectError
from mapsimulation.storage import PROJECT_FILE, is_ours, load_project, peek_name, save_project

SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
_SLUG = re.compile(SLUG_PATTERN)
MAX_PROJECTS = 100
CACHE_SIZE = 6  # loaded projects kept warm (each can hold a map of up to 50 MB plus its regions)
MAX_HEAVY = 3  # simulations / decodes running at once


class NotFoundError(LookupError):
    """No such project (or other named thing)."""


class ExistsError(ProjectError):
    """A project with that name already exists."""


class BusyError(ProjectError):
    """Another request is changing this project right now."""


class OverloadedError(ProjectError):
    """The server is already doing as much heavy work as it will take on."""


class ProjectStore:
    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve()
        self._locks: dict[str, list[Any]] = {}  # slug -> [lock, number of users]
        self._guard = threading.Lock()
        self._cache: OrderedDict[str, tuple[tuple[int, int], Project]] = OrderedDict()
        self._names: dict[str, tuple[tuple[int, int], str]] = {}
        self._work = threading.BoundedSemaphore(MAX_HEAVY)
        self.heavy_timeout = 20.0  # seconds a request waits for a heavy-work slot

    # ---- names and paths ---------------------------------------------------------------------

    def path(self, slug: str) -> Path:
        """The folder for ``slug`` (which need not exist yet). Raises on an invalid slug."""
        if not _SLUG.fullmatch(slug):
            msg = "project names use lowercase letters, digits, '-' and '_' (at most 64)"
            raise ProjectError(msg)
        path = self.root / slug
        if path.parent != self.root or path.is_symlink():
            msg = "invalid project folder"
            raise ProjectError(msg)
        return path

    def _stamp(self, slug: str) -> tuple[int, int] | None:
        try:
            info = (self.path(slug) / PROJECT_FILE).stat()
        except FileNotFoundError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def exists(self, slug: str) -> bool:
        return (self.path(slug) / PROJECT_FILE).is_file()

    # ---- loading and saving ------------------------------------------------------------------

    def load(self, slug: str) -> Project:
        stamp = self._stamp(slug)
        if stamp is None:
            raise NotFoundError(f"project {slug!r}")
        with self._guard:
            hit = self._cache.get(slug)
            if hit is not None and hit[0] == stamp:
                self._cache.move_to_end(slug)
                return hit[1]
        with self.heavy():  # a cache miss decodes the map and builds regions: limit how many
            project = load_project(self.path(slug))
            project.region_map()
        self._remember(slug, stamp, project)
        return project

    def _remember(self, slug: str, stamp: tuple[int, int], project: Project) -> None:
        with self._guard:
            self._cache[slug] = (stamp, project)
            self._cache.move_to_end(slug)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)

    def save(self, slug: str, project: Project) -> None:
        if not self.exists(slug):
            raise NotFoundError(f"project {slug!r}")
        save_project(project, self.path(slug))
        stamp = self._stamp(slug)
        if stamp is not None:
            self._remember(slug, stamp, project)  # keeps its decoded map and regions warm

    def create(self, slug: str, project: Project) -> None:
        if self.exists(slug):
            msg = f"a project named {slug!r} already exists"
            raise ExistsError(msg)
        if self.count() >= MAX_PROJECTS:
            msg = f"this server holds at most {MAX_PROJECTS} projects"
            raise ProjectError(msg)
        save_project(project, self.path(slug))
        stamp = self._stamp(slug)
        if stamp is not None:
            self._remember(slug, stamp, project)  # primes the cache

    def count(self) -> int:
        return sum(
            1
            for e in self.root.iterdir()
            if _SLUG.fullmatch(e.name) and e.is_dir() and not e.is_symlink()
        )

    def names(self) -> list[tuple[str, str]]:
        """(slug, display name) for every readable project, sorted by slug (maps are not loaded)."""
        found: list[tuple[str, str]] = []
        for entry in sorted(self.root.iterdir()):
            if not _SLUG.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir():
                continue
            stamp = self._stamp(entry.name)
            if stamp is None:
                continue
            cached = self._names.get(entry.name)
            if cached is not None and cached[0] == stamp:
                found.append((entry.name, cached[1]))
                continue
            try:
                name = peek_name(entry)
            except ProjectError:
                continue  # not a project (or damaged): leave it alone
            self._names[entry.name] = (stamp, name)
            found.append((entry.name, name))
        return found

    def delete(self, slug: str) -> None:
        """Remove a project's own files, if the folder holds nothing else (checked first)."""
        folder = self.path(slug)
        if not self.exists(slug):
            raise NotFoundError(f"project {slug!r}")
        entries = list(folder.iterdir())
        foreign = [e.name for e in entries if not is_ours(e.name) or e.is_dir()]
        if foreign:
            msg = "the project folder contains other files; remove them by hand first"
            raise ProjectError(msg)
        for entry in entries:
            entry.unlink()
        folder.rmdir()
        with self._guard:
            self._cache.pop(slug, None)
            self._names.pop(slug, None)

    # ---- concurrency -------------------------------------------------------------------------

    @contextmanager
    def lock(self, slug: str) -> Generator[None]:
        """Exclusive access to one project; raises ``BusyError`` at once if someone else has it."""
        with self._guard:
            entry = self._locks.setdefault(slug, [threading.Lock(), 0])
            entry[1] += 1  # users of this entry; it is dropped with the last one
        try:
            if not entry[0].acquire(blocking=False):
                msg = "this project is being changed by another request; try again in a moment"
                raise BusyError(msg)
            try:
                yield
            finally:
                entry[0].release()
        finally:
            with self._guard:
                entry[1] -= 1
                if entry[1] == 0:
                    del self._locks[slug]

    @contextmanager
    def heavy(self) -> Generator[None]:
        """A slot for work that takes a lot of memory or CPU; refuses when all slots are taken."""
        if not self._work.acquire(timeout=self.heavy_timeout):
            msg = "the server is busy with other worlds; try again shortly"
            raise OverloadedError(msg)
        try:
            yield
        finally:
            self._work.release()
