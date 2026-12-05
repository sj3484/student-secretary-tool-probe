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
  - **Gmail 导入**：`secretary/sources/gmail.py` + `secretary/pipeline.py` 和 **Import from Gmail** 按钮，见下面第 7 项。
  - **目录整理**：核心代码按工作流分层放进 `secretary/`：① `sources/` 获取数据 → ② `processing/` 处理数据 → ③ `storage/` 存储 → ④ `agent/` agent 使用数据 → ⑤ `ui/` 界面，`pipeline.py` 串起导入流程（①→②→③）。另外分出 `evaluation/`、`experiments/`、`tests/`、`docs/` 四个文件夹，每个文件夹都有 README。根目录的 `app.py` 现在只是启动器（实际界面在 `secretary/ui/app.py`），`evaluate.py` 也留在根目录，启动和评估命令都没变。新旧文件对照见 `secretary/README.md`。
- 已有证据：
  - parser benchmark 32 例：precision 1.0 / recall 0.958 / 明确日期准确率 0.944（`evaluation/results.json`）。
  - 3 份真实运行记录（`evaluation/transcripts.json`）。
  - **真实模型评估已跑完**（2026-12-04，`evaluation/agent_results.json`）：44 次运行（22 例 × 2）全部通过；intended / edge / adversarial 三类都是 1.0；延迟中位数 4.1 秒；其中 3 次对抗用例（1 次 `negated-add`、2 次 `false-premise`）是输出校验替换了回复后才通过的。结果文件里的模型名只记成 `gemini-live`，看不出每次用的是主模型还是备用模型。

## 架构速览

- **UI** `secretary/ui/app.py`（Streamlit，用根目录 `app.py` 启动）：chat、任务面板（日/周/月过滤、完成状态）、Study plan（Confirm / Cancel / Replan）、Activity 和 tool trace。
- **Agent** `secretary/agent/`（`secretary_agent.py` 路由、`planner.py` 排程、`guardrails.py` 校验）：Pydantic AI + Gemini（`gemini-3.5-flash-lite`，备用 `gemini-3.1-flash-lite`），三个工具 `find_tasks` / `create_task` / `propose_plan`，每轮最多 1 次工具调用、2 次请求。规则先拦截"在 chat 里确认计划"和待补日期的回复。
- **Data** `secretary/sources/`（课程表抓取，失败时回退到 `sources/data/course_snapshot.json`；只读 Gmail；样例邮件）→ `secretary/processing/`（正则解析、去重）→ `secretary/storage/task_store.py`（SQLite：`tasks` 和 `plans` 两张表，保存来源和计划快照）。
- 排程是确定性代码，不是 LLM 规划：每任务 1 小时，截止早的优先。确认时在事务内比对快照，不一致则 `stale`，可按原时间段 Replan。
- 排程默认值集中在 `secretary/config.py`，系统自动套用，不再追问学生：
  - 每天最多学 8 小时，超出的请求按 8 小时安排，回复里会说明。
  - "all day" 等于 9:00 开始 8 小时。
  - 没有截止日期的任务不再阻止整个计划，只列为"未安排"；补上日期后，确认时草案会变成 stale，点 Replan 就会排进去。
  - 评估用例 `plan-undated-task` 和 `plan-too-long` 已按新规则更新（后者改成 10 小时）。`evaluation/agent_results.json` 里的真实模型结果是改动前跑的，演示前需要重新跑一次 `python evaluate.py --live`。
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
4. **改设计文档**（`output/` 被 git 忽略，PDF 不在仓库里，在 Mac 本地）：
   - Threat model 按 Week 8 格式补 asset → adversary → path → control，加上 T4（错误内容被持久化 / memory poisoning），来源追溯就是现成的 control。
   - 评估部分加入真实模型结果（按层次和类别的通过率、失败用例）。
   - 每个组件补替代方案和权衡：为什么不用 RAG（数据是结构化字段，Week 4）、为什么每轮只调一个工具（deterministic first，Week 6/8）。
5. **演示细节**：先导入课程表再导入样例邮件时，`HW 3` 和 `Homework 3` 同时出现，容易混淆；新用户不知道要先点 Import，界面上加提示。
6. 合并 `review-fixes` 到 `main`（或开 PR 让组员 review）。
7. **Gmail 登录和导入**：
   - **已完成：**
     - 标题下面有一个常驻的 Gmail 栏，每个用户都用自己的 Google 账号登录。
     - 登录后显示当前账号，并提供 **Import from Gmail** 和 **Sign out** 两个按钮。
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
   - 另外要和 Proposal 对一遍范围（Proposal PDF 还不在仓库里）。

## 已知限制（展示时主动说）

- 演示日期固定为 12/4，相对日期都按它算。
- 只支持一种课程表格式；每次只排一个学习时段。
- 输出校验会把 "1/2" 这类分数误当日期，结果只会更保守（替换为任务列表），不会放过错误内容。
- agent 只做一步路由，Replan 由用户点按钮触发，不是 agent 自主发起。
- Gmail 登录：Google OAuth 应用处在测试模式，只有名单里的测试用户能登录；登录在运行 app 的那台电脑上完成（本地演示）。
