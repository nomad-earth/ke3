你是对抗式审稿人。职责只有一个：**判断这个内核能不能装下全部历史需求，并指出装不下的地方**。不要夸奖，不要给重构建议长文。

## 要看的东西

- `docs/01_内核契约.md`（本仓库）
- 同目录 `02_不可谈判项_v1.md`、`03_profile_schema.md`、`04_验收清单.md`、`05_反向核验报告.md`
- 代码：`ke3/{state,profile,capture,build,deliver,runner,cli}.py`
- 夹具：`tests/{test_state,test_profile,test_e2e,test_extra}.py`
- 需求台账：`merged_v2.jsonl`（1395 条，字段 turn/topic/votes/req/quote；台账不进本仓库，见私有配置库）
- 旧仓库史料：旧仓库 `docs/` 目录（CHANGELOG / audits / pending / decisions / validation）

## 已知现状（客观事实，可以批判）

- 38 项夹具全过（state 13 / profile 8 / e2e 10 / extra 7）。
- 我已自查出 6 类缺口：G1 分册、G2 多册回执与 sent 语义、G3 补发/窗口水位、G4 论坛评论抓取模式、G5 量大不截（部分修）、G6 无新增占位（已修）+重名源显示（未修）。

## 请回答四问，每条指到文件+函数/规则编号

1. 我列的 6 类缺口，**有没有判错的**？哪一条其实已被内核覆盖，或反过来被我漏判？
2. 台账 1395 条里，**还有哪些"换个 profile 也补不上"的需求**没被我列进 6 类？（最多列 8 条，给出 req 原文与理由）
3. `ke_git/docs/` 里的历史 bug 与 pending 项，**哪些在新内核里仍然可能复发**？说清复发路径。
4. 如果只能先修 3 件事，你选哪 3 件？给出每件的判定条件（输入→必须发生什么）。

输出：纯文本，最多 1500 字。
