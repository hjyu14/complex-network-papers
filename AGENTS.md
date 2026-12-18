# Complex Network Papers

## 目的与规则来源

- 公开、免注册的网络科学文献网站。网络结构、网络上的动力学或可迁移网络科学理论／方法须为主要贡献；一般非线性动力学单独不收录。
- `config/sources.json` 是当前期刊 ISSN 白名单、采集窗口与 Spotlight 展示名单；科学、日期、类型及证据规则见 `docs/screening-protocol.md`。规则的实质变化须先取得用户确认。
- 每周一（Asia/Shanghai）在日更任务中检查 `sources.json.review_journals` 的最新网络科学综述，按 `docs/review-collection.md` 独立登记、逐篇审读并接入综述页；其他日期不要求检查，也不以未完成综述检查阻断普通日更。历史选集或普通采集器成功不代替周检。
- 按任务阅读文档：采集用 `docs/collection-workflow.md`；取证与审读用筛选规程和 `docs/evidence-data-features.md`；发布用 `docs/publication.md`。

## 数据与目录

- 所有路径以本项目根目录为准。采集轮存于 `reports/runs/<run-id>/`，封存后复议存于 `reports/reviews/<review-id>/`。目录职责、归档和恢复见 `docs/repository-layout.md`；先读该文档再创建新输出。冻结的 `inputs/` 是该轮规则依据，不能以当前全局配置重新解释旧判断。
- 原始候选、覆盖、采集日志不可改写；正式审核日志串行追加，保存旧证据、判断与输入哈希。失败、截断或限流如实留痕。
- 完整摘要仅存本项目 Git 忽略的 `.private/abstract-cache/v9/`，保存 DOI、来源、时间、明确摘要依据、哈希及旧版本。核验缓存后再请求。
- 默认不保存正文、HTML、PDF、cookie 或凭据；用户提供或明确授权留存的全文 PDF 可归档到 Git 忽略的 `.private/fulltext-library/`，按 DOI 保存版本、来源与哈希，不进入公开报告或部署。授权的无摘要短评论可在线审读，只留简短观察。完整摘要不得进入 Git、普通报告或 `site/`。
- `.private/work/<run-id>/` 放中转及可重建报告；`.private/history/` 放本地开发历史。历史正式文件可经授权无损迁移／归档，保留哈希和新旧映射；不靠重写事件掩盖变化。正式来源、判断与规则快照留在仓库。

## 执行与审读

- 先整刊登记、再核对覆盖、再逐篇科学筛选；不以网络关键词裁剪目录候选。
- 默认 4 个文献取证任务并行，每批最多 100 篇；遵守各来源更低的上限。Crossref 同时最多 1 请求、启动间隔至少 0.25 秒；429 停止后续任务和渠道。
- 主代理实际逐篇审读并保存判断；程序不作自动语义分类。可用标志、长度、关键词与哈希不能替代阅读。
- APS 接收稿经官方核实缺摘要且无可用摘要时，按 `docs/publication.md` 登记并随日更跟踪 DOI，正式发表后再判断。
- 每批全部保存判断或明确延期才进入下一批；中断先恢复已缓存未审读项。未审读、已读未决、访问失败与未启动分别记录。
- 独立有据排除可停止非必要元数据补核；纳入须通过全部必要身份、类型和日期检查。具体例外以规程为准，不自动推广单篇用户裁决。

## 验证与发布

- Python：`python -m unittest discover -s tests -v`；发布一致性：`python scripts/publish_snapshot.py --check`。
- 前端：`node --check site/app.js`、`node --test tests/test_app.cjs`；界面变更还需浏览器检查。
- `config/release.json` 明确选择完成的原始轮并钉住 `publication.json`；直接声明修订，不嵌套发布视图。重复 DOI 冲突必须解决，不以最新记录静默覆盖。执行 `manage_runs.py check-layout` 和归档核验；不保留多套 `final` 派生结果。
- `site/` 是唯一部署目录，只含允许的元数据与短说明。用户主动请求及已授权的每日定时文献更新按 `docs/publication.md` 的条件授权收尾；其他 Git 推送、正式部署及部署配置修改须有当前任务授权。北京时间每日07:00定时更新和本轮经核验临时文件删除的持续授权见发布文档及目录规范。
- 常规文献更新可用项目技能 `.agents/skills/netsci-literature-update/SKILL.md`；它引用现行规程，不是另一套科学规则。
- 社交材料按 `docs/social-media.md` 分别判断。X 仅准备当天新增的 Spotlight 论文，小红书在每周五日更上线后汇总上周六至本周五的新增。各自统计期无新增时跳过，网站每日荐读照常更新。

## 文档维护

- 本文件只保存稳定、每次工作都需要的约束；仅在新增规则或工作约束改变时调整。
- 详细执行方法放项目文档；数量、批次、性能试验和开发过程不加入本文件。历史叙述本地归档，不上传新副本；不改写既有 Git 历史。
- 面向读者的网站更新日志维护规则见 `docs/publication.md`：重要上线变更同步记录，普通文献增量由首页更新汇总展示，不新增日志条目。
