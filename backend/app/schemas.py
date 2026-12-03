"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    data: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    # 允许把 samples/inspections/adoptions 等领域参数平铺在动作体里，
    # 路由会把额外字段并入 context 交给领域服务。
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None
    # 领域动作的结构化上下文（如交回样品清单、验样登记、采用段选择）。
    context: dict[str, Any] = Field(default_factory=dict)
