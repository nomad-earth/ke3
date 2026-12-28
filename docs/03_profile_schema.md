# profile schema v1（只定义字段，一个具体源都不填）

profile 是**唯一**允许出现具体源的地方。core 不认识任何源名；一切源级差异都靠这张表表达。

文件格式：单个 JSON，UTF-8。

```json
{
  "version": 1,
  "defaults": { "window_hours": 720 },
  "sources": []
}
```

## 一条源的字段

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `source_id` | 是 | slug（小写字母/数字/`-`/`_`） | 建成即不可变。改名不改 id，改址走 `feed` 并留变更记录 |
| `name` | 是 | 字符串 | 显示名（中文优先） |
| `name_en` | 否 | 字符串 | 英文名，用于 TOC 双语（C1） |
| `feed` | 是 | http/https URL | 实际抓取地址，**永不改写** |
| `variant` | 否 | 字符串 | 同一地址的不同玩法（摘要/全文/仅标题等），默认空 |
| `group` | 否 | 字符串，`父/子` | 归属板块，决定 TOC 层级（C3） |
| `volume` | 否 | 整数或短字符串 | 分卷号。同一卷的源装成同一本书；不给就沿用「一期一书/按条数切册」。按「每册 ≤ N 条」反推源数用 `tools/plan_volumes.py` |
| `status` | 否 | `active`/`paused`/`dropped` | 默认 `active` |
| `window_hours` | 否 | 整数 ≥ 24 | 单源去重窗口（B4），默认 720（30 天，对齐契约 I4）；24 是下限不是默认 |
| `max_items` | 否 | 整数 1–50 | 单源单期条数上限（B5），默认 15，防某源一次刷出上百条 |
| `note` | 否 | 字符串 | 停用/删除原因，必须写清楚 |

## 三条硬约束

1. **白名单校验**：出现表外字段直接报错。这条是防"profile 变成 core 的 if 后门"——想在 profile 里塞一个新开关来改行为，必须先改这份 schema。
2. **一条源只出现一次**，同 `source_id` 重复即报错。
3. **同址 active 只能有一条**：按规范化地址比对，重复即报错（I3 前移到进库之前）。

## 启动行为（关键验收点）

- `sources` 为空，或全是非 active：**core 必须启动不了**，报 `无源可跑`，不许静默空跑跑出一期空书。
- profile 里每条 active 源都必须能落到 `sources` 表；反过来，表里有而 profile 没有的 active 源，一律视为**账外订阅**并报错（I2）。
- `paused`/`dropped` 源留在 profile 里存档，不进书、不抓取、不删行（A2）。

## 与旧台账的关系

旧 `sources/registry.tsv` 的 `id/status/group/category/name_en/name_cn/feed/variant/added/note` 能一一映射到上表；`items/latest/live_feed` 属于运行态，进 `runs`/`delivered`，不进 profile。**什么时候导、导多少，本轮不决定。**


## 分卷（volume）与「每册不超过 N 条」

用户口径：每册按信息条数算上限（如 1000 条），反过来推每册放多少源。

- `volume` 写在源上，不写在 core 里：core 不认识「册」，只认识「这一卷」。
- 同一 `volume` 的源 + 板块装成一本书，每卷独立书号、独立 language、独立完整目录。
- 卷内条数超过 `--items-per-volume` 仍会拆成 `(续)` 部分，但源不会被劈到两卷——
  劈源会让读者在卷 1 看到半截、卷 2 再看到半截。
- 分卷方案由 `tools/plan_volumes.py` 实测产出后贪心装箱给出：先量每个源 24 小时能出多少条，
  再按名单顺序装卷，装到超上限就开下一卷；探活失败的源标 `paused` 并保留行。
