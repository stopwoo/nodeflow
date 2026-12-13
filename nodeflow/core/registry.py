"""노드 종류 등록부: type 문자열 -> 클래스 (딕셔너리 디스패치)."""

from __future__ import annotations

import importlib
import importlib.util
import pkgutil
import sys
from pathlib import Path

from nodeflow.core.node import Node


class RegistryError(Exception):
    pass


_REGISTRY: dict[str, type[Node]] = {}
_LOADED_FILES: set[str] = set()


def register(type_name: str):
    """클래스 위에 붙여 공구함에 넣는다. 같은 이름을 두 번 넣으면 오류."""

    def deco(cls: type[Node]) -> type[Node]:
        if not (isinstance(cls, type) and issubclass(cls, Node)):
            raise RegistryError(f"'{type_name}': Node를 상속한 클래스만 등록할 수 있습니다")
        existing = _REGISTRY.get(type_name)
        if existing is not None and existing is not cls:
            raise RegistryError(
                f"노드 종류 '{type_name}'가 두 번 등록되었습니다: "
                f"{existing.__module__}.{existing.__qualname__} / {cls.__module__}.{cls.__qualname__}"
            )
        cls.type = type_name
        _REGISTRY[type_name] = cls
        return cls

    return deco


def get(type_name: str) -> type[Node] | None:
    return _REGISTRY.get(type_name)


def all_types() -> dict[str, type[Node]]:
    return dict(sorted(_REGISTRY.items()))


def load_builtin() -> None:
    import nodeflow.nodes as pkg

    for info in pkgutil.iter_modules(pkg.__path__):
        importlib.import_module(f"{pkg.__name__}.{info.name}")


def load_plugins(folder: Path) -> list[str]:
    """folder 안의 .py 파일을 모두 읽어 @register가 붙은 노드를 등록한다."""
    loaded = []
    folder = Path(folder)
    if not folder.is_dir():
        return loaded
    for file in sorted(folder.glob("*.py")):
        if file.name.startswith("_"):
            continue
        key = str(file.resolve())
        if key in _LOADED_FILES:
            continue
        mod_name = f"nodeflow_plugins.{file.stem}"
        spec = importlib.util.spec_from_file_location(mod_name, file)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)
        except RegistryError:
            sys.modules.pop(mod_name, None)
            raise
        except Exception as e:
            sys.modules.pop(mod_name, None)
            raise RegistryError(f"플러그인 '{file.name}'을 읽다가 오류: {type(e).__name__}: {e}") from e
        _LOADED_FILES.add(key)
        loaded.append(file.name)
    return loaded
