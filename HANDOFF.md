# HANDOFF · Student Secretary（2026-12-04 晚）

COMS 4995-15 Designing LLM Agents 期末项目。本文件给接手的人（或 agent）用：现在到哪了、在 Windows 上怎么跑、接下来按什么顺序做。

## 时间

- **12/7 课上随机抽组演示**，没抽到的 12/14 演示。按周一要上台准备。
- 12/14 前交最终代码和设计文档。

## 当前状态

- 仓库：https://github.com/sj3484/student-secretary-tool-probe
- 工作分支：`review-fixes`（最新 `6923c0c`），`main` 停在 `d348159`。`review-fixes` 还没合并回 `main`。
- `review-fixes` 相比 `main` 新增：
  - **输出校验**（`secretary_agent.py`）：lookup 回答里的日期必须来自 `find_tasks` 结果，且不能声称已添加/确认/删除；否则替换为由工具结果生成的列表，Activity 显示替换。
  - **真实模型 end-to-end 评估**：`agent_eval.py` + `evaluation/agent_cases.json`（22 例：10 intended / 5 edge / 7 adversarial），`evaluate.py --live` 运行。
  - **离线测试** `test_agent_eval.py`：验证判分器本身，以及"永远要求 create_task 的模型在只读用例里也写不进数据库"。
  - 新界面（`app.py`、`.streamlit/config.toml`）、更新后的 `README.md` 和 `DEMO.md`。
- 已有证据：parser benchmark 32 例，precision 1.0 / recall 0.958 / 明确日期准确率 0.944（`evaluation/results.json`）；3 份真实运行记录（`evaluation/transcripts.json`）。
- **还没有** `evaluation/agent_results.json`，即真实模型评估还没跑过。

## 架构速览

- **UI** `app.py`（Streamlit）：chat、任务面板（日/周/月过滤、完成状态）、Study plan（Confirm / Cancel / Replan）、Activity 和 tool trace。
- **Process** `secretary_agent.py`：Pydantic AI + Gemini（`gemini-3.5-flash-lite`，备用 `gemini-3.1-flash-lite`），三个工具 `find_tasks` / `create_task` / `propose_plan`，每轮最多 1 次工具调用、2 次请求。规则先拦截"在 chat 里确认计划"和待补日期的回复。
- **Data** `course_source.py`（抓公开课程表，失败回退 `course_snapshot.json`）、`tasks.py`（SQLite：`tasks` 和 `plans` 两张表，保存来源和计划快照）。
- 排程是确定性代码，不是 LLM 规划：每任务 1 小时，截止早的优先。确认时在事务内比对快照，不一致则 `stale`，可按原时间段 Replan。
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

注意：`.venv/` 目前不在 `.gitignore` 里，提交前先加上。`.local/`、`.env*`、OAuth 凭据文件已经被忽略。

## 下一步（按优先级）

1. **跑通离线测试**：`python evaluate.py --tests`，确认在 Windows 上全部通过。
2. **跑真实模型评估（必须）**：设置 `$env:GEMINI_API_KEY`，运行 `python evaluate.py --live --trials 2`（额度紧就 `--trials 1`），生成 `evaluation/agent_results.json` 并提交。这是"评估"项从 Partial 到 Pass 的关键证据，也要进设计文档和展示。
3. **用真实模型完整走一遍 `DEMO.md`**，看界面是否顺；演示前一晚录屏做备用（生成计划草案必须调模型）。
4. **改设计文档**（`output/` 被 git 忽略，PDF 不在仓库里，在 Mac 本地）：
   - Threat model 按 Week 8 格式补 asset → adversary → path → control，加上 T4（错误内容被持久化 / memory poisoning），来源追溯就是现成的 control。
   - 评估部分加入真实模型结果（按层次和类别的通过率、失败用例）。
   - 每个组件补替代方案和权衡：为什么不用 RAG（数据是结构化字段，Week 4）、为什么每轮只调一个工具（deterministic first，Week 6/8）。
5. **演示细节**：先导入课程表再导入样例邮件时，`HW 3` 和 `Homework 3` 同时出现，容易混淆；新用户不知道要先点 Import，界面上加提示。
6. 合并 `review-fixes` 到 `main`（或开 PR 让组员 review）。
7. Gmail 导入：`gmail_source.py` + **Import from Gmail** 按钮已写好，有离线测试（`test_gmail_source.py`）。权限只有 `gmail.readonly`，token 只放在内存里，正文只走正则解析，不进 LLM。测试邮箱 `4995student@gmail.com` 里已经有 3 封 `Student Secretary Test - …` 邮件。**还差真实登录跑一次**：要在 Google Cloud 建 Desktop OAuth 客户端，把测试邮箱加为 test user，再设置 `$env:STUDENT_SECRETARY_GMAIL_CLIENT` 指向仓库外的 JSON。另外要和 Proposal 对一遍范围（Proposal PDF 还不在仓库里）。

## 已知限制（展示时主动说）

- 演示日期固定为 12/4，相对日期都按它算。
- 只支持一种课程表格式；每次只排一个学习时段。
- 输出校验会把 "1/2" 这类分数误当日期，结果只会更保守（替换为任务列表），不会放过错误内容。
- agent 只做一步路由，Replan 由用户点按钮触发，不是 agent 自主发起。
