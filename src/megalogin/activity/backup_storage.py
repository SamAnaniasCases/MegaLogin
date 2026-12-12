"""Local, create-only ciphertext storage for the isolated rehearsal."""

import os
from pathlib import Path
from typing import Protocol
from uuid import UUID


class Storage(Protocol):
    def create(self, name: UUID, payload: bytes) -> None: ...
    def read(self, name: UUID) -> bytes: ...
    def delete(self, name: UUID) -> None: ...


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root.resolve()
        repo = Path(__file__).resolve().parents[3]
        if (
            not root.is_absolute()
            or self.root.is_relative_to(repo)
            or self.root == Path(self.root.anchor)
        ):
            raise ValueError(
                "Use a dedicated absolute directory outside the application."
            )
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _path(self, name: UUID) -> Path:
        path = self.root / (UUID(str(name)).hex + ".sealed")
        if path.is_symlink():
            raise ValueError("Unexpected storage entry.")
        return path

    def create(self, name: UUID, payload: bytes) -> None:
        with self._path(name).open("xb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())

    def read(self, name: UUID) -> bytes:
        with self._path(name).open("rb") as source:
            return source.read(20_000_049)

    def delete(self, name: UUID) -> None:
        self._path(name).unlink(missing_ok=True)
