# 2026-12-24 至 25 日普通馆藏更新

12 月 30 日恢复并封存。保留 25 日冻结窗口及输入。北京时间 30 日 07:04–07:09 核对 Nature 旗下八刊年度目录，补齐 Nature Communications 11 条、Nature Human Behaviour 3 条，逐篇审读后均排除。13 刊目录覆盖完成。Science 两篇书评在 Crossref 另附书目信息，已按官网主标题和 DOI 核实，严格元数据一致性仍记为未通过。

共登记 142 个 DOI。窗内 83 篇，82 篇排除，纳入 Paul Bertin 比较致谢关系与合著关系的 PNAS 来信 1 篇。59 条出窗记录均已关联既往判断。核对两条 Nature 更题和一条 PRL 接收转发表的身份变化。跨轮审计的 8 项状态变化含排除项，既有馆藏接收转正式发表为 0。未审读、未决和跨轮阻塞均为 0。荐读回选 12 月 25 日已读的 PRL 正式版（10.1103/rvlj-fmf9）。

见[跨轮审计](evidence/cross-run-audit.json)、[审读日志](screening-log.jsonl)、[发布清单](publication.json)。覆盖截至各来源实际读取时间。12 月 25 日起的后续观察另轮重叠补查。

## 中断时的记录

本轮从上一成功轮的 12 月 24 日重叠回扫。北京时间 2026 年 12 月 25 日 07:01 开始采集，截至 07:32 的最后一组目录回查，Science、Science Advances、PNAS、PRL、PRX 已核对官方目录及日期边界。Nature、Nature Physics、Nature Communications、Nature Machine Intelligence、Nature Computational Science、Nature Human Behaviour、Nature Cities、Nature Ecology & Evolution 的年度目录持续返回 HTTP 503，无法核对条目、分页和下界。不得视为零新增。

当前登记 128 个 DOI，其中 59 条出窗记录均找到既往判断。69 条窗内记录均已初读，暂列 1 篇纳入、68 篇排除。Science 的两篇书评已核对官网主标题及 DOI，Crossref 题名附有书目，原始差异保留。上述数量仅对应当前已登记记录，未完成全刊覆盖和正式跨轮审计，不能用于发布。

冻结依据见 `inputs/`，原始请求和目录观察见 `collection-log.jsonl`，当前覆盖和登记见 `coverage.json` 与 `candidates.json`。恢复时复用原始轮次，待目录补齐后逐条核对材料和记录哈希，再绑定正式审核、作者和发布依据。

北京时间 09:44–09:49 再次通过内置浏览器逐一检查上述八刊年度目录，均显示 HTTP 503。09:47 恢复原轮采集，八刊请求结果相同。Nature 首页及再次刷新后的 Nature 和 Nature Communications 目录也未恢复。已核对冻结输入与初读记录，候选数量未变化。当前等待官方目录恢复，未封存或发布。

北京时间 19:33–19:39 继续回查。八刊全类型目录均返回 HTTP 503，内置浏览器刷新 Nature 和 Nature Communications 年度页、检查后者单篇出版页及两刊 RSS 仍未恢复。八刊 10 个 ISSN 的补充在线日期查询未返回条目，检索线索中的 6 个明确 DOI 暂未由 Crossref 精确查询证实。线索仅作恢复核对用，不据此推断零新增或代替正式目录。当前仍未封存。

12 月 26 日北京时间 10:51 恢复原轮，冻结窗口仍为 12 月 24 至 25 日。采集日志第 453 至 502 条记录了本次回查，八刊目录仍均返回 HTTP 503。补查 Nature 与 Nature Communications 年度入口结果相同。已核对原日志前缀、冻结文件和候选哈希，69 条初读记录通过私有回放校验。待官方目录恢复后补齐本轮，完成发布再从 12 月 25 日起重叠补查至实际运行日。
