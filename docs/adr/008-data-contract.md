# ADR-008 — 数据契约：文件即接口 + 用代数类型区分「待确认」

**状态**：accepted
**日期**：2026-12-06
**关联**：plan §5 领域模型与存储；[ADR-006](006-step-abstraction.md)（步骤抽象）
**影响范围**：跨步骤产物格式、SKU 归属类型、落盘目录布局

> 从原 ADR-006 决策 3 拆出。它是独立决策（"跨步骤怎么传数据"），与"步骤怎么抽象"正交。

---

## 背景

跨步骤契约需要两件事：**落盘格式**（步骤可能隔数天、由人重启），和**"待确认"怎么表达**。

原设计 `FrameMatch` 是 `sku: str | None` + `needs_confirm: bool` —— **两字段组合无意义**：`sku=None` 与 `needs_confirm=True` 可以同时为假，下游无法判断到底是哪种状态。

## 决策

### 1. 文件即接口，内存用 frozen dataclass

- 跨步骤契约 = 落盘 JSON；
- 内存契约 = `frozen dataclass + slots`；
- 每个产物配 `Manifest` dataclass + 显式 `validate()`。

**不引 pydantic**（新依赖 + mypy strict 额外配置，产物只有 5 个）。

### 2. 用代数类型区分「待确认」，不用 `str | None` + bool

```python
@dataclass(frozen=True, slots=True)
class Confirmed:
    sku: str

@dataclass(frozen=True, slots=True)
class NeedsConfirm:
    candidates: tuple[tuple[str, float], ...]   # (sku, score) × Top3

SkuAssignment = Confirmed | NeedsConfirm
```

**收益**：下游 `cut` / `compose` 入参只收 `Confirmed`，拿到 `NeedsConfirm` 时 **mypy 直接报错** —— 不可能误传。

**落盘**：`{"status": "confirmed", "sku": "..."}` / `{"status": "needs_confirm", "candidates": [...]}`。

### 3. 目录隔离作第二道防线

```
clips/<id>/<sku>/                    # 已确认
clips/<id>/_pending/<起>-<止>/        # 待确认（只有 Top3、无确定 SKU）
```

### 4. 已确认的归属落盘后不重跑改写

与审核结论同性质。幂等键 `(replay_id, sku, cfgver)`。

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| 代数类型要求下游显式分支 | 每个消费点都要 `match` / `isinstance` | 这正是目的 —— 强制处理"待确认"路径，而不是让它静默穿透 |
| 落盘 JSON 多一层 `status` 包装 | 比裸 `sku` 字段冗余 | 换来的是"状态不可误读"；JSON schema 变更成本低于类型误传 |
| `_pending/` 目录增加布局复杂度 | 一个片段可能落在两个位置之一 | 目录名以 `_` 开头，glob 时易排除；报告里显式列两类的数量 |

## 最可能错的地方

**如果"待确认"实际很少出现（匹配几乎总能确认），那么这套类型分化就是过度设计。** 但当前证据相反：ADR-007 实测样本只有 2 个视频、且"库外商品"是明确存在的分支 —— 待确认不是罕见路径。

## 不在本 ADR 范围内

- **步骤签名与注册表**：ADR-006。
- **匹配算法本身**（何时产出 Confirmed vs NeedsConfirm）：ADR-007。
- **上传账本**的幂等语义：plan §6 + 待决项 P-7。
