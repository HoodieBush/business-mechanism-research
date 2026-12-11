# 项目、实验与版本的统一管理

研究主线保持为问题/假说的提出、检验、修订和有据结题。管理层使用稳定编号连接工作目的、实际版本、运行现场与证据；不参与Agent的科学裁决，不增加模型调用，也不产生新的费用授权。


## 层次与唯一记录

|对象|职责|权威记录|
|---|---|---|
|项目，例如`PROJ-BMR`|长期研究目标、需求与版本路线|私有登记中的project；需求继续使用已有BMR编号|
|项目研究问题，例如`RQ-002`|项目组需要回答的学术问题、范围与研究贡献|`docs/research/01_program/`；不是运行内部业务问题的重编号|
|项目理论命题与经验假说，例如`TH-001`、`HYP-002`|命题版本、前提、推理、竞争解释及经验预测|`docs/research/02_theory/records/`保留内容版本；`current.json`维护当前状态并关联日期裁决，生成总表|
|变更，例如`CHG-20261109-INHERIT`|问题、设计、代码变动、验收及版本影响|`docs/evolution/reports/YYYY-MM-DD/NNN-*.md`；登记change关联该报告与需求|
|实验，例如`ENG-20261109-INHERIT`或旧`SCI-077`|一个能力问题、比较条件、独立单位、判据、曝光及停止规则|不可变study协议和冻结事件；旧编号保留，沿用不能重编号成新样本|
|运行，例如`RUN-20261109-INHERIT`|一次具体执行，绑定实验、工作区、实际源身份与证据|run登记及原工作区中的原生账本、检查点、操作/核验原件|
|Agent阶段与业务假说|被测运行内部研究进展和科学对象谱系|工作区原有stage与H/P/R/A/Q/B/K等记录；不被项目TH/HYP表替代，不另建重复运行事实库|

Markdown报告解释事实、决定和限制；登记提供机器可查的关系、冻结与事件索引；运行原件提供实际发生的证据。运行看板由登记生成，不手工维护另一份运行状态。项目理论判断由独立的理论登记及其裁决依据维护，不能假装现有数据库已包含逐项科学判断。旧`runs/`索引和报告保留；迁入登记只追加引用和来源，不移动旧现场或改变原费用。

建议私有登记统一使用`runs/research-management/registry.sqlite`。工作区、私有协议/附件、冻结副本、配置、日志和原始结果留在Git忽略目录；公开材料可包含管理规则、可分享理论记录、合成研究设计、日期报告和必要汇总。已有`studies/`内可公开开发协议保留，公开可见不代表允许被测Agent读取。完整私有原件继续按内容哈希归档，不随公开发布带出。

## 状态、冻结与勘误

1. 登记项目、变更与实验协议。实验写明问题、比较、独立单位、成功判据、停止条件和开发/历史回放/留出属性；真实模型授权另行提供并引用，登记不代替授权。
2. 正式比较前用freeze把实际代码/配置/协议复制到登记目录的内容寻址对象中，并记录SHA256和原路径。同一字节内容去重；后续源码编辑不改写旧冻结副本。探索性的开发检查可以先做，报告明确为开发过程。
3. 登记实际运行工作区，自动核对其源身份；记录running只是操作者声明，进程是否存活仍需实际观测。运行与父实验均须冻结，暂停后保留原身份和费用续接。
4. 分别追加engineering、scientific、availability结果和证据。工程passed不会自动写入科学supported；报告产出也不会自动证明全天可用。
5. 实验收束后记closed。协议/源版本有实质改变时，新建supersedes_id指向旧条目的后继，不重启已关闭身份，不把恢复次数当独立样本。
6. 事实或解释有误时追加correction，引用原报告/事件及新证据；登记和旧日期报告不覆写。冻结副本及结果证据的变化会由verify报告，不能靠更新旧哈希消除。


登记使用SQLite事务、唯一事件编号、追加事件哈希链和禁止更新/删除的触发器；重复提交同一事件返回原记录，不重复计入。它用于防止管理漂移和检查文件变化，主机管理员仍可修改数据库，不能据此宣称具备外部公证能力。

## 本地入口

以下都不调用模型：

```sh
business-research manage ./runs/research-management init
business-research manage ./runs/research-management register --spec ./runs/project-spec.json
business-research manage ./runs/research-management register --spec ./runs/study-spec.json
business-research manage ./runs/research-management freeze ENG-EXAMPLE \
  --event-id ENG-EXAMPLE-FREEZE --reason '正式检查前固定协议与源码快照' \
  --file ./runs/protocol.json --file ./runs/source-identity.json
business-research manage ./runs/research-management board
business-research manage ./runs/research-management verify
```

project-spec.json最小内容：

```json
{"id":"PROJ-BMR","kind":"project","title":"商业机制发现框架"}
```

study-spec.json最小内容：

```json
{
  "id":"ENG-EXAMPLE","kind":"study","parent_id":"PROJ-BMR",
  "title":"历史原件继承验收","requirement_ids":["BMR-007"],
  "protocol":{
    "category":"engineering","question":"历史原文和访问边界能否保持？",
    "comparison":"导出前后原件字节与两个角色读取结果",
    "independent_unit":"隔离的合成工作区",
    "success_criteria":"哈希、原文、角色访问和迁移检查通过",
    "stop_conditions":"任一检查失败即保留失败并修复，不调用真实模型",
    "exposure":"development"
  }
}
```

运行登记使用`kind=run`、`parent_id=实际实验ID`、`workspace=真实工作区路径`。变更登记使用`kind=change`、项目或实验父ID、`report=日期报告路径`与需求ID。`--spec`的完整字段由`management.Entry`定义，未知字段拒绝。

追加结果示例：

```sh
business-research manage ./runs/research-management record ENG-EXAMPLE \
  --event-id ENG-EXAMPLE-ENGINEERING --kind outcome \
  --dimension engineering --value passed \
  --reason '实际工程检查通过；科学效果另验' --file ./runs/acceptance/result.json
```

数据库须先使用停机一致性快照或合法历史导出；freeze保存文件字节，不代替SQLite事务导出或付费恢复。费用、请求、未知预留和截止仍以运行账本为准。登记不能通过填写状态启动实验、清扫未决内容、补造许可或清零计数。

## 与当前工作方式接轨
