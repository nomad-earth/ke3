# ke3

每天把一批 RSS 源装成一本（或多本）EPUB，推到 Kindle。纯标准库，无第三方依赖。

这是「KindleAir」内核的第三代实现：不是给旧项目打补丁，而是按 1395 条历史需求重写的一层内核。

## 它每天只做五件事

1. **读源** —— 从 `profile.json` 读源清单，逐条抓 RSS/Atom
2. **去旧** —— 只留上次「完整发送」之后的新条目，其余按账本剔除
3. **装书** —— 按板块装成 EPUB；一天内容太多就按册切，每册独立语言/书号/目录
4. **发书** —— 发邮件到 Kindle（SMTP），或落本地发件箱；逐册确认回执
5. **记账** —— 一次性写进 `state.db`：发了哪些条目、出了哪几册、这轮成功还是失败

## 设计上的硬边界

- **内核不认识任何具体源名**。源只活在 `profile.json` 里；代码里出现源名就是 bug（有自检脚本）。
- **只有一个写入口** `state.apply(ops)`，别处一律只读。任何脚本想改库，只能生成 ops 交给它。
- **失败必须显式**。抓 0 条、发不出去、记账写不进，一律 `failed`，绝不写成 `success`。
- **一期只许一本书**。同一期重跑复用成品，不会生成第二本内容不同的书。
- **本仓库不含任何订阅源、配置、令牌、状态库**。那些在私有配置库，或只活在运行机器上。

## 用法

```bash
python3 -m ke3.cli \
  --profile profile.json \
  --state  state.db \
  --issue  2026-12-28 \
  --build-dir build \
  --outbox outbox \
  --book  KindleAir
```

`--items-per-volume 60` 控制每册最多多少条（0 = 不分册）。

`--deliver auto|outbox|smtp` 决定怎么发：`auto` 在设了 `KE3_SMTP_HOST` 时真发信，否则落本地 `outbox/` 目录。

发信需要这些环境变量（绝不写进文件）：

```
KE3_SMTP_HOST  KE3_SMTP_PORT(默认465)  KE3_SMTP_USER  KE3_SMTP_PASS
KE3_MAIL_FROM(默认同 USER)  KE3_KINDLE_TO(收件地址，可逗号分隔多个)
KE3_MAIL_SUBJECT_PREFIX(默认 [KE3])
```

首次运行会做启动前对账：profile 与状态库不一致（有账外订阅、地址漂移）直接拒跑，不带病上线。

## 目录

```
ke3/
  state.py     状态层：五张表 + 唯一写入口 + 契约违规自检
  profile.py   清单校验：字段白名单、同址重复拦截、对账
  capture.py   抓取与解析：正文取 content:encoded 与 description 中更长的一份
  build.py     装配：EPUB2 + NCX、双语目录、锚点回链、分册
  deliver.py   投递：存在性/过小/体积上限/回执校验
  runner.py    编排：预对账 → 抓 → 去重 → 装配 → 逐册投 → 记账
  cli.py       命令行
tests/         57 项夹具，python3 tests/test_*.py 直接跑
docs/          契约、不可谈判项、profile schema、验收清单、反向核验报告
```

## 跑测试

```bash
for f in tests/test_*.py; do python3 "$f"; done
```

## 与旧项目的关系

旧仓库（`kindleear-rss-push`）仍在线上运行，本仓库**不改它、不碰它**。这里是并行新建的一层内核，等它在本仓库通过全部验收、并接真实源跑通之后，才谈切换。

迁移路径：源清单 → 私有配置库的 `profile.json`；历史账本 → `state.db`（迁移工具另置，不进本仓库）。

## 导源：名单 → profile.json

内核不认源名，源名只出现在 `profile.json`。从一份人工名单生成它是机械活，交给 `tools/import_sources.py`：

```bash
python3 tools/import_sources.py 名单.tsv --out profile.json --check
```

名单是 TSV，一行一源，`#` 开头为注释：

```
名称<TAB>地址<TAB>板块（可省）
```

它做四件事：生成合规 `source_id`、按规范化地址查重（同址 active 只留一条）、`--check` 真抓一遍报 HTTP 状态与条目数（死的源当场标死而不是留到跑的时候才失败）、与已有 profile 合并时把 `paused/dropped` 行原样保留。`--dry-run` 只体检不写文件。

## 分卷：每册最多多少条，反推每册放多少源

```bash
python3 tools/plan_volumes.py 名单.tsv --out profile.json --per-volume 1000 --workers 16
```

先并发量一遍每个源 24 小时的实际产出，再按名单顺序装卷（源不劈卷），装到超过 `--per-volume`
就开下一卷；抓不到的源标 `paused` 留在 profile 里（不删行）。跑的时候：

```bash
python3 -m ke3.cli --profile profile.json --issue 2026-12-28 --workers 16 --items-per-volume 1000
```

`--workers` 是并发抓取数：源上千个时串行跑不完一期。并发只改变"谁先抓到"，结果集合与顺序不变。
