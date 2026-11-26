"""插槽统一抽象。

框架中所有允许业务方自定义的接入点都通过 `SlotRegistry` 注册：

    注册（register） → 框架装配（assemble） → 运行时调度（dispatch） → 状态反馈（feedback）

插槽只负责"命名 → 对象"的映射，不关心对象是什么；具体语义由各注册表子类定义。
"""

from __future__ import annotations

import logging
from typing import Callable, Dict, Generic, Iterator, List, Optional, TypeVar

T = TypeVar("T")

LOG = logging.getLogger("kiosk.slots")


class SlotRegistry(Generic[T]):
    """通用插槽注册表。同名注册覆盖旧值，便于业务方替换默认实现。"""

    def __init__(self, name: str) -> None:
        self._name = name
        self._items: Dict[str, T] = {}

    @property
    def name(self) -> str:
        return self._name

    def register(self, key: str, item: T) -> None:
        name = str(key or "").strip()
        if not name:
            raise ValueError("插槽名不能为空（%s）" % self._name)
        self._items[name] = item

    def unregister(self, key: str) -> None:
        self._items.pop(key, None)

    def get(self, key: str) -> Optional[T]:
        return self._items.get(key)

    def all(self) -> Dict[str, T]:
        return dict(self._items)

    def keys(self) -> List[str]:
        return list(self._items.keys())

    def __contains__(self, key: str) -> bool:
        return key in self._items

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)


class SlotLoader:
    """从扩展模块中收集注册项。

    约定：扩展模块暴露 `register_xxx(registry)` 形式的钩子函数；钩子内部自行
    决定注册哪些内容。单个扩展失败只记录日志，不影响其他扩展与主流程。
    """

    @staticmethod
    def load(modules: List[object], hook_name: str, registry: SlotRegistry) -> List[str]:
        errors: List[str] = []
        for module in modules:
            hook: Optional[Callable] = getattr(module, hook_name, None)
            if not callable(hook):
                continue
            try:
                hook(registry)
            except Exception as exc:                    # noqa: BLE001
                name = getattr(module, "__name__", repr(module))
                errors.append("%s.%s: %s" % (name, hook_name, exc))
                LOG.exception("插槽加载失败 %s.%s", name, hook_name)
        return errors
