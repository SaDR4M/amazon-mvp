from __future__ import annotations

import os
import shutil
import tempfile
import threading
from pathlib import Path

import yaml

from app.egress_config import EgressConfig
from app.errors import ConfigConflictError, ConfigNotFoundError, ConfigValidationError


class ConfigStore:
    """Reads and writes the egress YAML file atomically.

    The file contains local proxy ports, which may include credentials. It is
    written with mode 0600 and a .bak copy is kept next to it.
    """

    def __init__(self, path: str | Path, *, allow_remote_proxy: bool = False) -> None:
        self.path = Path(path)
        self.allow_remote_proxy = allow_remote_proxy
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def load(self) -> list[EgressConfig]:
        with self._lock:
            if not self.path.exists():
                return []
            try:
                data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError) as exc:
                raise ConfigValidationError(f"Could not read {self.path}: {exc}") from exc

            items = data.get("egresses") if isinstance(data, dict) else None
            if items is None:
                return []
            if not isinstance(items, list):
                raise ConfigValidationError("egresses must be a list")

            configs: list[EgressConfig] = []
            names: set[str] = set()
            for index, item in enumerate(items):
                try:
                    config = EgressConfig.from_dict(
                        item, allow_remote_proxy=self.allow_remote_proxy
                    )
                except ConfigValidationError as exc:
                    raise ConfigValidationError(
                        f"egresses[{index}]: {exc.message}"
                    ) from exc
                if config.name in names:
                    raise ConfigConflictError(f"Duplicate egress name: {config.name}")
                names.add(config.name)
                configs.append(config)
            return configs

    def save(self, configs: list[EgressConfig]) -> None:
        with self._lock:
            payload = {"egresses": [config.to_dict() for config in configs]}
            self.path.parent.mkdir(parents=True, exist_ok=True)

            if self.path.exists():
                backup = self.path.with_suffix(self.path.suffix + ".bak")
                try:
                    shutil.copy2(self.path, backup)
                    os.chmod(backup, 0o600)
                except OSError:
                    pass

            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=str(self.path.parent),
                text=True,
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    yaml.safe_dump(
                        payload,
                        handle,
                        sort_keys=False,
                        allow_unicode=True,
                        default_flow_style=False,
                    )
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(tmp_name, 0o600)
                os.replace(tmp_name, self.path)
                os.chmod(self.path, 0o600)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)

    def add(self, config: EgressConfig) -> EgressConfig:
        with self._lock:
            validated = EgressConfig.from_dict(
                config.to_dict(), allow_remote_proxy=self.allow_remote_proxy
            )
            configs = self._load_unlocked()
            if any(existing.name == validated.name for existing in configs):
                raise ConfigConflictError(f"Egress already exists: {validated.name}")
            configs.append(validated)
            self._save_unlocked(configs)
            return validated

    def update(self, name: str, patch: dict) -> EgressConfig:
        with self._lock:
            configs = self._load_unlocked()
            for index, existing in enumerate(configs):
                if existing.name != name:
                    continue
                merged = existing.to_dict()
                merged.update(patch)
                updated = EgressConfig.from_dict(
                    merged, allow_remote_proxy=self.allow_remote_proxy
                )
                configs[index] = updated
                self._save_unlocked(configs)
                return updated
            raise ConfigNotFoundError(f"Egress not found: {name}")

    def remove(self, name: str) -> None:
        with self._lock:
            configs = self._load_unlocked()
            kept = [config for config in configs if config.name != name]
            if len(kept) == len(configs):
                raise ConfigNotFoundError(f"Egress not found: {name}")
            self._save_unlocked(kept)

    def get(self, name: str) -> EgressConfig | None:
        return next((config for config in self.load() if config.name == name), None)

    def _load_unlocked(self) -> list[EgressConfig]:
        if not self.path.exists():
            return []
        try:
            data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigValidationError(f"Could not read {self.path}: {exc}") from exc
        items = data.get("egresses") if isinstance(data, dict) else None
        if items is None:
            return []
        if not isinstance(items, list):
            raise ConfigValidationError("egresses must be a list")
        configs: list[EgressConfig] = []
        names: set[str] = set()
        for index, item in enumerate(items):
            try:
                config = EgressConfig.from_dict(
                    item, allow_remote_proxy=self.allow_remote_proxy
                )
            except ConfigValidationError as exc:
                raise ConfigValidationError(f"egresses[{index}]: {exc.message}") from exc
            if config.name in names:
                raise ConfigConflictError(f"Duplicate egress name: {config.name}")
            names.add(config.name)
            configs.append(config)
        return configs

    def _save_unlocked(self, configs: list[EgressConfig]) -> None:
        payload = {"egresses": [config.to_dict() for config in configs]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            try:
                shutil.copy2(self.path, backup)
                os.chmod(backup, 0o600)
            except OSError:
                pass

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            dir=str(self.path.parent),
            text=True,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                yaml.safe_dump(
                    payload,
                    handle,
                    sort_keys=False,
                    allow_unicode=True,
                    default_flow_style=False,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
            os.chmod(self.path, 0o600)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
