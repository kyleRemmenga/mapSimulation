"""Where projects live: one folder per project under a single root, named by a validated slug.

Nothing a client sends ever becomes a path except through ``ProjectStore.path``, which accepts
only ``SLUG_PATTERN`` (lowercase letters, digits, ``-`` and ``_``). Writers to one project are
serialised with a per-project lock (the storage layer does not support concurrent writers).
"""

import re
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from mapsimulation.project import Project, ProjectError
from mapsimulation.storage import PROJECT_FILE, load_project, save_project

SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
_SLUG = re.compile(SLUG_PATTERN)


class NotFoundError(LookupError):
    """No such project."""


class ExistsError(ProjectError):
    """A project with that name already exists."""


class ProjectStore:
    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve()
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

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

    def exists(self, slug: str) -> bool:
        return (self.path(slug) / PROJECT_FILE).is_file()

    def load(self, slug: str) -> Project:
        if not self.exists(slug):
            raise NotFoundError(slug)
        return load_project(self.path(slug))

    def save(self, slug: str, project: Project) -> None:
        if not self.exists(slug):
            raise NotFoundError(slug)
        save_project(project, self.path(slug))

    def create(self, slug: str, project: Project) -> None:
        if self.exists(slug):
            msg = f"a project named {slug!r} already exists"
            raise ExistsError(msg)
        save_project(project, self.path(slug))

    def names(self) -> list[tuple[str, str]]:
        """(slug, display name) for every readable project, sorted by slug."""
        found: list[tuple[str, str]] = []
        for entry in sorted(self.root.iterdir()):
            if not _SLUG.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir():
                continue
            try:
                found.append((entry.name, load_project(entry).config.name))
            except ProjectError:
                continue  # not a project (or damaged): leave it alone
        return found

    def delete(self, slug: str) -> None:
        """Remove a project's own files; refuses if the folder holds anything else."""
        folder = self.path(slug)
        if not self.exists(slug):
            raise NotFoundError(slug)
        for entry in folder.iterdir():
            ours = entry.name == PROJECT_FILE or entry.name.startswith(("map-", ".tmp-"))
            if ours and (entry.is_file() or entry.is_symlink()):
                entry.unlink()
        try:
            folder.rmdir()
        except OSError as exc:
            msg = "the project folder contains other files; remove them by hand"
            raise ProjectError(msg) from exc

    @contextmanager
    def lock(self, slug: str) -> Generator[None]:
        with self._guard:
            lock = self._locks.setdefault(slug, threading.Lock())
        with lock:
            yield
