# 证据闭环与核验接续（0.1.6.dev12，未发布）

本版修复核验派发、有限检查、原始反馈绑定及最终请求容量。固定engine、隔离边界、共享费用和原截止保持；工程可用性、科研判断质量与24小时持续运行分别验收。

## 核验队列

研究者用`get_verification_queue`读取完整队列的一页：

```json
{"offset":0,"limit":20}
```

返回总数和`next_offset`，区分待委托、已委托、缺少分析spec、执行阻塞与旧目标。队列发现覆盖全部档案，活动上下文只显示有限入口。

工作流先为研究者保留一次明确决定委托、停止或交接的请求机会，再补齐漏委托；目标已到登记收尾边界或活跃工作结束时直接接续。此机会持久登记，重启不会重复获得。已委托的有限审查优先完成，原意见需要研究者回应时先处理回应。显式执行交接、局部配额阻塞、旧目标和被撤回/隔离的版本不会因此自动重开。任务进入队列、被委托及核验完成分别记录。

## 跨收尾边界的有限检查

质疑者在收尾前用`plan_review_check`登记确切操作。每个冻结review最多两项不同检查；底层工具为`query_data`、`run_python`、`start_data_job`，`arguments`必须满足该工具的真实schema。

```json
{
  "purpose":"独立核对当前主张在原样本范围的最小值",
  "source_refs":["A_EXAMPLE"],
  "tool":"query_data",
  "arguments":{
    "sql":"SELECT MIN(value) FROM observations",
    "purpose":"教学示例；替换为实际表、字段和冻结条件"
  }
}
```

取得真实`review_check:`引用后，单独调用`execute_review_check`：

```json
{"check_ref":"review_check:EXAMPLE"}
```

同一检查即使以新的操作编号重试，也只执行一次底层操作，返回相同JSON内容的实际回执。`actual_receipt.action_ref`指向底层计算；外层登记或执行动作不能充当数值覆盖证据。完整计划和结果可用`read_memory(ref=check_ref, offset=0, limit=12000)`分页读取。

收尾时停止登记新检查，允许执行已登记检查、读取结果、处理已有讨论及提交意见。排队SQL仍由运行时在下一次模型请求前执行。工具的时间、内存、行数及沙箱限制保持，检查失败不构成科学反证。局部请求上限、共享额度与原截止不增加；无法完成时提交真实的`insufficient_evidence`及未查范围。

## 原始条件与定向复审

新冻结的`review_contract.original_hypothesis_contracts`包含完整原预测、否证、已登记goal及原版本。质疑者需要对照字段字典、计算口径和原始主张，分别判断计算复现、测量有效性和机制解释。

`read_memory(ref="review_feedback:original", offset=0, limit=12000)`分页返回收到的完整父审查和研究者回应，包含总长度、后续页及内容版本，不产生摘要。

新定向快照采用`original-feedback-v1`契约：提交`complete + consistent_in_checked_scope`前，必须用`prior_issue_updates`明确解决或撤回仍影响当前主张的父审查阻塞意见。保持`still_open`或遗漏处理时，预检、草稿提交和直接提交均拒绝放行；可以保留`changes_needed`或`insufficient_evidence`。只影响另一个旧知识对象的意见不被扩大成当前结论的通用否决。

活动上下文与`get_review_contract.submission_format.parent_feedback_requirements`使用同一份实际父意见ID及处理要求，提交说明、预检和校验保持一致。迁移保留旧核验时，核对整个ResearchWorkspace类、覆盖与重放函数及证明相关文件；只兼容新增原条件显示字段，再逐条重放旧证明。证据要求变化或重放失败时保留原件并使该clearance失效。

这些检查保障原问题得到显式处理；解决理由、实际检查的充分性和测量理解仍需质疑者判断及独立审计。迁移不会改写已经消费的旧快照，也不会把新要求追溯伪装成旧版已完成的核验。

## 原文讨论与上下文

讨论仍为实验性可选功能。启用后，显式`rebut`的定向复审可以自动进入原文讨论分支，不生成或转述双方消息。首次激活至多两次模型请求，消息往返、时间和资源继续有界。`report_result`必须引用真实合法记录或产物，不能只有修复承诺；讨论不授予clearance。

活动视图对大原文提供明确未读标记及原件入口，原文始终可分页回读。最终容量检查包含实际工具定义、阶段追加和执行通知。超限时只移出完整历史轮次，保留当前视图与最近完整轮次，精确历史先归档到角色自己的`own_context:`。不能容纳固定内容时，在付款前停止并写入各部分字节数和原件入口。既有付费请求按不可变原请求恢复。

质疑者固定上下文无法容纳时，记录该任务的局部执行阻塞并交还研究者，保留原争议，不授予clearance。历史计算复用继续逐文件核对公开输入SHA256，改为分块读取，避免将整个大型SQLite载入内存；未启用可能过期的哈希缓存。开发候选同时继承公开v0的SQLite堆限制、Mac父进程RSS监督及资源监测失败保护。

## 更新验收

```bash
python -m unittest discover -s tests -p 'test_*.py'
python tests/update_compatibility.py --output ./runs/acceptance/evidence-closure/update
```

使用新输出目录。适配检查同时验证提示示例、可执行schema、完整原预测、原意见读取、实际收尾工具、检查的真实执行/重放及最终请求预算。真实部署前仍需对实际前序项目执行[副本迁移与部署检查](UPDATE_COMPATIBILITY.zh-CN.md)；本地工程检查不替代科学质量或真实长运行验证。
