# 研究图与经营证据工作台

在同一目录维护问题前沿、可访问的原件版本、研究依赖和经营案卷。SDK 的 `create`、`run`、`status` 和 `report` 继续用于运行研究者和独立质疑者。`workbench` 由本地操作员提交有来源的研究与证据。它可接收 SDK 导出的科学记录。

## 先跑一遍

示例是合成数据，所有步骤在本机进行。先安装软件，再从源代码根目录执行：

```sh
business-research workbench ./work/cabinet init --config examples/workbench/config.json
business-research workbench ./work/cabinet apply --expected-sequence 1 --operations examples/workbench/open.json
business-research workbench ./work/cabinet case rotate --actor researcher
business-research workbench ./work/cabinet apply --expected-sequence 2 --operations examples/workbench/receive.json
business-research workbench ./work/cabinet view --actor researcher
business-research workbench ./work/cabinet case rotate --actor researcher
```

案卷先是 `missing`，回件后两项历史条件为 `met`。状态仅评价所列范围、窗口、动作及阈值。需要真实费后贡献时，应把它列为单独指标，并提供同范围费用账。是否试点及扩展由运营者确认。

## 操作与持久性

`apply` 按所给顺序提交一组操作。工作空间不存在时由 `init` 创建。若当前序号变化、字段非法或其中任何一项被拒绝，整批不提交。操作输出的引用包含 `id` 和 `version`。借 `view` 分页读卡片、图边和当前前沿，按需用 `read` 记录原件读取，用 `case` 读取案卷明细。

|操作|用途|
|---|---|
|`put`、`frontier`、`link`、`read`|新建或按 `previous` 修订同作者研究卡，列出当前问题，绑定精确版本的原件和前提。必要前提边使用 `necessary_premise` 并标明论证组。|
|`commit`、`share`|保留研究者的独立初判，明确指定受众和 `byte_limit` 后共享对应版本。|
|`attach_history`|用 `archive`、`source_ref`、`id` 和 `scope` 从 `history-export` 产物接入一条科学原件。检查归档及原件哈希，以历史知识记录。|
|`open_case`、`request_evidence`|登记比较和测量要求。补证写明两种相反结果会怎样改变判断。|
|`file_receipt`、`file_gap`|资料执行者返回精确证据或登记当前缺档。相近站点、窗口、动作或会计口径可保留供核对，不进入原案判据。|
|`grant_review`、`withdraw`、`review_case`|作者可将确切版本交独立质疑者审查。原作者或获准阅读的质疑者可撤回，重新检查直接证据和必要前提。复议要求现版本的核查摘要哈希和同一作者，保留旧签理由。|

各角色是由本机可信操作员配置的工作身份。工作目录应由操作员保管。CLI 不向外提供身份认证服务。证据为用户登记内容，历史筛查不会授予现场执行权。工作台不会替 Agent 启动长跑、调用付费模型或执行经营动作。研究原型的低频规划、异步协作和经营增益对照继续单独评估。
