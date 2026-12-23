# 2026-12-23 日更

本轮冻结窗口为 12 月 22–23 日，含首尾。北京时间 12 月 23 日 07:04:21 开始登记，07:19:24 生成覆盖记录。13 刊全类型目录及元数据对账均已完成。各刊以实际读到的页面为限，之后上线和回填的条目仍可能遗漏。

## 目录与审核

- 脚本未能读取的页面由浏览器补核。Science 检查 First Release 和 394 卷 6830、6829 期，Science Advances 检查在线先发入口和 12 卷 51、50 期。PNAS 最新目录首屏 11 条为 12 月 22 日，后 9 条已到 21 日，另核对 123 卷 50–52 期和 124 卷第 1 期。PRX、PRL 各自核对正式和接收目录，逐页依据见 collection-log.jsonl。
- 登记 198 条。窗外 86 条 PNAS 均有历史判断。窗内 112 条来自 NC 54、PRL 33、PNAS 11、Nature 7、NMI 3、PRX 3、NEE 1。90 条首次判断，19 条比对历史接收记录并更新状态，另 3 条按 APS 缺摘要规则延期。109 条判断中 105 条排除，2 条核心，2 条保留原应用分类及历史移出决定。无未处理的人工队列和跨轮阻塞。
- 98 条判断依据明确摘要，APS 浏览器材料只缓存文字节选，数学排版可能不完整。另有 5 条按可见短评审读，其中环境 DNA 评论只读到出版方在线可见的引言，6 条按出版方类型排除。NEE 的 Research Briefing 结合作者、编辑与专家解读栏目核定为研究亮点。三篇改题论文及一篇符号间距变化的身份核对见审核日志。
- 19 条状态更新中，15 条仍排除。森林图剪枝和自旋弛豫两篇沿用原分类，并维持精选清单的 E，不恢复展示。网站无新 DOI，两篇在架 PRL 于 12 月 22 日正式发表，分别为[高阶相位耦合](https://journals.aps.org/prl/abstract/10.1103/hgpw-33pw)和[生态系统自抑制](https://journals.aps.org/prl/abstract/10.1103/3wr7-t9hm)，07:22:12 核对正式版。
- 馆藏回选 León 等的高阶相位耦合论文，逐页读过 APS 正式版 9 页、图 1–4 与文末推导。选择规则针对显式多体作用的一阶弱耦合约化。未复核补充材料、运行代码或独立复现。
- 今天不例行检查综述，三刊沿用 12 月 21 日周检。

## APS 接收状态跟踪

下列时间均为本日北京时间。前四篇仍为在架接收稿，后四篇为历史延期跟踪，继续等待正式发表。PRE 仅跟踪既有 DOI。

| DOI | 接收日 | 核对时间 |
|---|---|---|
| [10.1103/lx3y-38hg](https://journals.aps.org/prx/accepted/10.1103/lx3y-38hg) | 12-15 | 07:18:46 |
| [10.1103/q8v8-gtdd](https://journals.aps.org/prl/accepted/10.1103/q8v8-gtdd) | 12-03 | 07:17:53 |
| [10.1103/dhmz-wlwh](https://journals.aps.org/prl/accepted/10.1103/dhmz-wlwh) | 11-25 | 07:17:53 |
| [10.1103/89fs-hyw5](https://journals.aps.org/prl/accepted/10.1103/89fs-hyw5) | 11-16 | 07:18:20 |
| [10.1103/57fp-dg3l](https://journals.aps.org/prl/accepted/10.1103/57fp-dg3l) | 12-14 | 07:18:20 |
| [10.1103/7xh9-y1ql](https://journals.aps.org/prl/accepted/10.1103/7xh9-y1ql) | 12-14 | 07:18:46 |
| [10.1103/nmb2-2y4d](https://journals.aps.org/pre/accepted/10.1103/nmb2-2y4d) | 12-15 | 07:18:20 |
| [10.1103/yzry-9g3b](https://journals.aps.org/prx/accepted/10.1103/yzry-9g3b) | 12-18 | 07:18:46 |

本轮新增三条延期记录，均为 12 月 22 日接收。浏览器正常加载后，[bygc-g696](https://journals.aps.org/prl/accepted/10.1103/bygc-g696) 和 [gb4w-nvmp](https://journals.aps.org/prl/accepted/10.1103/gb4w-nvmp) 的摘要栏为空（07:28:29），[dvp8-n3ld](https://journals.aps.org/prl/accepted/10.1103/dvp8-n3ld) 明示无摘要（07:24:30）。自动渠道未取得可用摘要，脚本 403 与浏览器观察分开留存。三条均未作科学判断。

冻结依据见 inputs/。原始书目及覆盖见 candidates.json 和 coverage.json。逐条判断、作者、跨轮审计及发布绑定见 screening-log.jsonl、author-metadata.json、evidence/cross-run-audit.json 和 publication.json。
