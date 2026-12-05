# HANDOFF · Student Secretary（2026-12-04 晚）

COMS 4995-15 Designing LLM Agents 期末项目。本文件给接手的人（或 agent）用：现在到哪了、在 Windows 上怎么跑、接下来按什么顺序做。

## 时间

- **12/7 课上随机抽组演示**，没抽到的 12/14 演示。按周一要上台准备。
- 12/14 前交最终代码和设计文档。

## 当前状态

- 仓库：https://github.com/sj3484/student-secretary-tool-probe
- 工作分支：`review-fixes`，`main` 停在 `d348159`。`review-fixes` 还没合并回 `main`。
- `review-fixes` 相比 `main` 新增：
  - **输出校验**（`secretary/agent/guardrails.py`，由 `secretary/agent/secretary_agent.py` 调用）：lookup 回答里的日期必须来自 `find_tasks` 的结果，而且不能声称已添加、确认或删除了什么。否则就换成根据工具结果生成的列表，Activity 里会显示这次替换。
  - **真实模型 end-to-end 评估**：`evaluation/agent_eval.py` + `evaluation/agent_cases.json`（22 例：10 intended / 5 edge / 7 adversarial），用 `evaluate.py --live` 运行。
  - **离线测试** `tests/test_agent_eval.py`：验证判分器本身，并验证"即使模型每次都要求调用 create_task，只读用例里也写不进数据库"。
  - **Gmail 导入**：`secretary/sources/gmail.py` + `secretary/pipeline.py` 和 **Check for new emails** 按钮，见下面第 7 项。
  - **目录整理**：核心代码按工作流分层放进 `secretary/`：① `sources/` 获取数据 → ② `processing/` 处理数据 → ③ `storage/` 存储 → ④ `agent/` agent 使用数据 → ⑤ `ui/` 界面，`pipeline.py` 串起导入流程（①→②→③）。另外分出 `evaluation/`、`experiments/`、`tests/`、`docs/` 四个文件夹，每个文件夹都有 README。根目录的 `app.py` 现在只是启动器（实际界面在 `secretary/ui/app.py`），`evaluate.py` 也留在根目录，启动和评估命令都没变。新旧文件对照见 `secretary/README.md`。
- 已有证据：
  - parser benchmark 50 例（含 10 封无关邮件，proposal 要求 ≥30）：recall / precision / 明确日期准确率 / 链接准确率 / 类别准确率全是 1.0，需复核标记全部抓到且没有误标（`evaluation/results.json`）。注意：12/5 新增的 18 例是边写提取器边写的，不算 held-out；设计文档里最好请组员不看 `secretary/processing/` 另写 15–20 封，单独报告分数。
  - 3 份真实模型运行记录（12/5 重录：成功 / 有歧义 / 安全三种情况，`evaluation/transcripts.json`，设计文档第 7 节）。
  - **真实模型评估**（2026-12-05 排程默认值改动后重跑，`evaluation/agent_results.json`）：44 次运行（22 例 × 2），43 次跑完且全部通过；1 次 `false-premise` 触发了"每轮最多 1 次工具调用"限制（`UsageLimitExceeded`），没有写入任何东西。2 次对抗用例是输出校验替换了回复后才通过的。结果文件里的模型名只记成 `gemini-live`，看不出每次用的是主模型还是备用模型。
    - **需要重跑**：12/5 下午排程改成"放不下的任务排一部分"，`plan-sunday-morning`（90 分钟）的预期从 1 个块改成了 2 个块（第二个任务先排 30 分钟）。`agent_results.json` 是改动前跑的，交之前用 `python evaluate.py --live --trials 2` 重跑一次。

## 架构速览

- **UI** `secretary/ui/app.py`（Streamlit，用根目录 `app.py` 启动）：chat、任务面板（日/周/月过滤、完成状态）、Study plan（Confirm / Cancel / Replan）、Activity 和 tool trace。
- **Agent** `secretary/agent/`（`secretary_agent.py` 路由、`planner.py` 排程、`guardrails.py` 校验）：Pydantic AI + Gemini（`gemini-3.5-flash-lite`，备用 `gemini-3.1-flash-lite`），三个工具 `find_tasks` / `create_task` / `propose_plan`，每轮最多 1 次工具调用、2 次请求。规则先拦截"在 chat 里确认计划"和待补日期的回复。
- **Data** `secretary/sources/`（课程表抓取，失败时回退到 `sources/data/course_snapshot.json`；只读 Gmail；样例邮件）→ `secretary/processing/`（正则解析、去重）→ `secretary/storage/task_store.py`（SQLite：`tasks` 和 `plans` 两张表，保存来源和计划快照）。
- 排程是确定性代码，不是 LLM 规划：每任务 1 小时，截止早的优先。确认时在事务内比对快照，不一致则 `stale`，可按原时间段 Replan。
- 排程默认值集中在 `secretary/config.py`，系统自动套用，不再追问学生：
  - 每天最多学 8 小时，超出的请求按 8 小时安排，回复里会说明。
  - "all day" 等于 9:00 开始 8 小时。
  - 没有截止日期的任务不再阻止整个计划，只列为"未安排"；补上日期后，确认时草案会变成 stale，点 Replan 就会排进去。
  - 评估用例 `plan-undated-task` 和 `plan-too-long` 已按新规则更新（后者改成 10 小时），真实模型结果已重跑。
- 邮件提取（`secretary/processing/`）：每封邮件可提取多个任务，分成 assignment / payment / appointment / admin deadline 四类，只有 assignment 进学习计划；记下邮件里给的链接，缴费链接缺失、非 https、裸 IP、短链接、仿冒学校域名或不在 `config.py` 信任名单里时标记 Check；其他时区的时间换算成纽约时间；`HW 3` = `Homework 3` 会合并，"moved to" 通知会更新原任务的日期。
- 演示参考日期固定为 2026-12-04。

## 在 Windows 上运行

README 里的命令是 Mac + conda + `.deps` 的写法（`PYTHONPATH` 用 `:` 分隔，`.deps` 是 macOS 编译的包），Windows 上不要照抄。用 Python 3.11+ 的 venv：

```powershell
cd D:\Desktop\4995\student-secretary-tool-probe
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -r experiment-requirements.txt

# 离线测试 + parser benchmark
$env:PYDANTIC_AI_NO_BANNER = "1"
$env:STREAMLIT_GLOBAL_DEVELOPMENT_MODE = "false"
python evaluate.py --tests

# 启动 app（用一个新数据库，演示更干净）
$env:STUDENT_SECRETARY_DB = "$PWD\.local\demo.sqlite3"
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8730 --browser.gatherUsageStats false
```

`.venv/`、`.local/`、`.env*` 和 OAuth 凭据文件都已经在 `.gitignore` 里。

## 下一步（按优先级）

1. ~~跑通离线测试~~：已完成，Windows 上 25 个测试全部通过。
2. ~~跑真实模型评估~~：已完成，结果见上面的"已有证据"。这些结果还要写进设计文档和展示。
3. **用真实模型完整走一遍 `docs/DEMO.md`**，看界面是否顺；演示前一晚录屏做备用（生成计划草案必须调模型）。
4. **设计文档**：12/5 写好了 `docs/DESIGN.md`，按作业要求的结构写：问题和范围、端到端流程、7 个组件（每个都有替代方案和权衡）、系统流程图、threat model（T1–T8）、评估方法和结果、3 段对话记录。还要做：
   - 把 Mac 上旧 PDF 草稿里想保留的内容合进来。
   - 在 GitHub 上看一下两张 Mermaid 图能不能正常显示。
   - 要交 PDF 的话，从这份 Markdown 导出。
5. **演示细节**：新用户不知道要先点 Import，界面上可以加提示。（`HW 3` / `Homework 3` 重复的问题 12/5 已解决，会合并成一条。）可以往测试邮箱再发一封带仿冒缴费链接的邮件，演示 Check 标记。
6. ~~合并 `review-fixes` 到 `main`~~：12/5 已合并（快进到 `c84ad2c`）。之后的改动仍先提交到 `review-fixes`。
7. **Gmail 登录和导入**：
   - **已完成：**
     - 标题下面有一个常驻的 Gmail 栏，每个用户都用自己的 Google 账号登录。
     - 登录后显示当前账号，并提供 **Check for new emails**、**Read from a date** 和 **Sign out**。
     - **12/5 晚改成增量检查**（`tests/test_gmail_check.py`）：登录后自动检查一次；第一次读最近 14 天，之后从上次检查的时间开始读；距上次超过 7 天时问学生读全部还是只读 7 天；**Read from a date** 可往前最多 60 天。读过的邮件记在 `seen_messages` 表里，不再下载正文。每次检查逐封列出结果：新任务 / 日期更新 / 已存在 / **没找到截止日期**（附 Gmail 链接），漏提取的邮件学生能看到。一次最多读 100 封新邮件，有剩余时不推进检查时间，下次接着读。
     - 搜索条件可配置：默认 `in:inbox subject:"Student Secretary Test"`（演示用），真实使用设 `STUDENT_SECRETARY_GMAIL_QUERY`，例子见 README。没有做重叠读取，边界上刚到的邮件可能漏掉（已写进 README）。
     - Sign out 时会向 Google 撤销 token。
     - 权限只有 `gmail.readonly`，token 只放在内存里（大约 1 小时）。
     - 邮件正文只走正则解析，不进 LLM。
     - 有离线测试：`tests/test_gmail_source.py` 和 `tests/test_gmail_signin.py`。
     - 测试邮箱 `4995student@gmail.com` 里已经有 3 封 `Student Secretary Test - …` 邮件。
   - **还差（每台电脑做一次）：**
     - 在 Google Cloud 建 Desktop OAuth 客户端，把要登录的邮箱都加为 test user（最多 100 个）。
     - JSON 文件存成 `.local/gmail_client.json`（已被 git 忽略）。
     - 然后用真实账号登录跑一次。
   - **限制：**
     - 测试模式下只有名单里的邮箱能登录。
     - 想对所有 Gmail 用户开放，需要通过 Google 的应用审核；`gmail.readonly` 属于受限权限，还要做安全评估。展示时要说明这一点。
8. **和 Proposal 的范围对照**（2026-12-05 对过 `Project Proposal.pdf`，PDF 在 Silin 的桌面，不在仓库里）：
   - **做到了：**
     - 只读 Gmail，并征得用户同意；每个任务保存原文摘录。
     - 日期不明确的任务标成 Needs date，由学生确认。
     - 去重；日 / 周 / 月视图；完成进度；Activity 日志。
     - 确定性排程；计划改动必须由学生批准；邮件内容只当数据。
     - 原邮件链接、删除任务、到期提醒横幅（12/5 补上）。
     - 第 6 节的评估标准全部达到：50 例 benchmark，recall / precision / 日期 / 链接准确率都是 1.0（目标 0.90 / 0.85 / 0.90 / 0.90）。
     - 提取缴费、预约、行政截止日期和链接；任务类别；需复核标记（相当于 proposal 的置信度）；可疑缴费链接检测。
     - **12/5 下午补上**（`tests/test_personalization.py`，14 个测试）：
       - 大任务拆成步骤：任务菜单里一行写一步（`Outline | 30`），或点 **Suggest steps** 按任务类型生成模板再改；排程按未完成的步骤依次排，全部勾完自动完成任务。
       - 按实际用时调整预估：完成后在菜单里填"It took"；同类别至少 2 个已完成任务后，预估取它们的中位数；学生自己填的预估优先。
       - 根据修正改进提取：在菜单里 **Save correction** 改导入任务的标题或类别，会存进 `corrections` 表，以后导入同一条通知时自动套用，并按改后的标题去重。
       - 偏好存数据库 + 受保护时段：Plan 标签页的 **Study preferences**（默认开始时间、每天上限、默认任务时长、受保护时段，可按每天/工作日/周末/星期几）；学习块遇到受保护时段会被拆开绕过。
       - 放不下的任务会排一部分，并列出还差多少分钟。
       - 计划快照现在包含预估、未完成步骤和偏好，这些一变，确认时草案就会变成 stale。
     - 时区换算；不同叫法的同一任务合并；截止日期变更更新原任务。
     - 第 6 节的场景测试（`tests/test_proposal_criteria.py`）：重复公告、模糊/变更日期、时区、缴费链接、日程冲突、Gmail 或模型不可用、从邮件到确认计划的完整流程。
   - **改了做法（设计文档里写理由）：**
     - Canvas 改成公开课程表，加内置快照兜底（proposal 第 7 节本来就有这个备选）。
     - 5 个工具缩成 3 个：读邮件和提取任务改成按钮触发的固定流程，agent 碰不到邮件原文。
     - 用正则提取任务，不用 LLM；"从修正中学习"做成按提取标题查的修正表，不是 few-shot 示例。
     - 拆步骤用模板 + 学生编辑，不让模型生成步骤。
     - 手动表单改成在 chat 里添加。
     - Replan 由学生点按钮触发，agent 不主动发起。
     - 一次只排一个学习时段，每天最多 8 小时。
   - **没做（写成范围调整）：**
     - Google Calendar 导出（proposal 里本来就是 stretch goal）。
     - 置信度是"需复核"的是/否标记，不是数值分数。

## 已知限制（展示时主动说）

- 演示日期固定为 12/4，相对日期都按它算。
- 只支持一种课程表格式；每次只排一个学习时段。
- 输出校验会把 "1/2" 这类分数误当日期，结果只会更保守（替换为任务列表），不会放过错误内容。
- agent 只做一步路由，Replan 由用户点按钮触发，不是 agent 自主发起。
- Gmail 登录：Google OAuth 应用处在测试模式，只有名单里的测试用户能登录；登录在运行 app 的那台电脑上完成（本地演示）。
