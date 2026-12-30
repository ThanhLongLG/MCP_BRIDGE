# codex-bridge

[Tiếng Việt](README.md) · **English**

An MCP server written in Python that lets **Claude** (Claude Code or Claude Desktop) plan and review while the **Codex CLI** writes the code.

```
You ──► Claude: reads the code, splits the work, writes a plan
            │  codex_run_plan(plan)
            ▼
         Codex: edits code, runs tests, writes a report ──► .codex-bridge/*.md
            │  report + session_id + list of changed files
            ▼
        Claude: codex_review_changes → correct? → tells you
                                    └─ wrong → codex_followup(session_id, "fix X…")
```

You talk to Claude in plain language; Claude calls the tools itself.

- **Three ways to delegate**: a single Codex, a team of roles that loops until the tests pass, or several tasks in parallel on separate branches.
- **You can go back**: every round of a team run has a checkpoint you can restore files from.
- **Visual progress**: a local HTML page shows the plan, the diffs and what Codex is doing.
- **Guardrails**: Codex always runs in a sandbox, the bridge never merges or pushes, and secrets are masked in logs.
- **Gemini (optional)**: as reviewer or implementer through the Antigravity CLI, only when you ask for it.

> **Language note:** tool descriptions, error messages and the plan view page are in Vietnamese. Claude still answers you in your own language. This guide quotes the Vietnamese messages with a translation where you may run into them.

**Contents:** [Installation](#installation) · [Try it](#try-it) · [Choosing how to delegate](#choosing-how-to-delegate) · [Customization](#customization-model-reasoning-effort-gemini) · [Results and logs](#results-and-logs) · [Plan view](#visual-progress-plan-view) · [Tools](#tools) · [Environment variables](#environment-variables) · [Safety](#safety) · [Troubleshooting](#troubleshooting) · [Development](#development)

---

## Installation

You need:

- **Python 3.10+**
- The **Codex CLI** (installing it with npm needs **Node.js**) and an account that can use Codex
- **git**
- Claude Code or Claude Desktop

The bridge is used for real on Windows. The test suite runs on both Windows and Linux; macOS has not been tried.

### 1. Install the Codex CLI and log in

```powershell
npm install -g @openai/codex
codex login
codex exec "say hi"      # if Codex answers, you are good
```

### 2. Get the repo and install the dependencies

```powershell
git clone https://github.com/ThanhLongLG/MCP_BRIDGE.git codex-bridge
cd codex-bridge
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

macOS/Linux: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`

### 3. Register it with Claude

Replace `<projects folder>` with the folder that holds the projects Codex may work on, for example `D:\Projects`. Separate several folders with `;` on Windows, `:` on macOS/Linux.

**Claude Code**: run this inside the `codex-bridge` folder:

```powershell
# Windows (PowerShell)
claude mcp add codex-bridge --scope user -e CODEX_ALLOWED_ROOTS="<projects folder>" -- "$PWD\.venv\Scripts\python.exe" "$PWD\server.py"
```

```bash
# macOS/Linux
claude mcp add codex-bridge --scope user -e CODEX_ALLOWED_ROOTS="<projects folder>" -- "$PWD/.venv/bin/python" "$PWD/server.py"
```

Check with `claude mcp list`: `codex-bridge` must show as connected. If you move the repo folder, register it again.

**Claude Desktop**: open `%APPDATA%\Claude\claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`), add the block below, then restart Claude Desktop. Replace `<repo>` with the full path to `codex-bridge`; in JSON, write `\` as `\\`.

```json
{
  "mcpServers": {
    "codex-bridge": {
      "command": "<repo>\\.venv\\Scripts\\python.exe",
      "args": ["<repo>\\server.py"],
      "env": { "CODEX_ALLOWED_ROOTS": "<projects folder>" }
    }
  }
}
```

### 4. (Optional) Make Claude always follow the workflow

Copy the content of [`CLAUDE.en.md.example`](CLAUDE.en.md.example) (Vietnamese version: [`CLAUDE.md.example`](CLAUDE.md.example)) into the `CLAUDE.md` of **the project you are working on**, not this repo. Claude then plans and delegates to Codex without being reminded.

### Updating

```powershell
cd codex-bridge
git pull
.venv\Scripts\pip install -r requirements.txt
```

Then **restart Claude Code / Claude Desktop**: a running server keeps using the old code until it is reopened.

---

## Try it

Open Claude Code in your project folder and say, for example:

> Add a CSV export for the stock report. Write the plan, have Codex do it through codex-bridge, review the result, then tell me.

Or type `/` and pick the built-in prompt **`plan_for_codex`**.

Claude reads the code, writes a plan, calls Codex, looks at the diff, asks Codex for fixes if needed, then gives you a summary. Plans and reports are saved in `<project>/.codex-bridge/` (the folder ignores itself in git).

> **Use git, and commit before you delegate.** The diff is how Claude checks Codex's work. If you do not like the result, `git restore .` drops every unstaged change in tracked files, including your own edits; new files created by Codex must be deleted separately. Without git, `codex_run_plan` still works, but there is no diff to review.

For a step-by-step diagram, download the repo and open [`docs/luong-hoat-dong.html`](docs/luong-hoat-dong.html) in a browser (Vietnamese and English; add `?lang=en` to the address or press **English**).

---

## Choosing how to delegate

| Situation | Way | Tell Claude, for example |
|---|---|---|
| Small or medium work, you want Claude to control each step | **One Codex**: `codex_run_plan` | "have Codex do it" |
| There is a clear check command (tests, build) and you want it to loop until it passes | **Team of roles**: `codex_run_team` | "use the Codex team, check with `pytest -q`" |
| Several independent tasks that do not touch the same files | **Parallel**: `codex_run_parallel` | "run these 3 tasks in parallel" |

### 1. One Codex: `codex_run_plan`

1. Claude writes a plan (goal, context, steps, done criteria, check command) and calls `codex_run_plan`.
2. Codex finishes and returns a short report, a `session_id` and the list of changed files.
3. Claude reads the diff with `codex_review_changes`.
4. If something is wrong or Codex has a question, Claude calls `codex_followup` with the `session_id`: Codex continues **in the same session** and remembers what it did.

Options, for both `codex_run_plan` and `codex_followup`:

- **Send images** (`images`): for work that has to be looked at, such as UI, drawings or video. Up to 4 `.png`, `.jpg`, `.jpeg` or `.webp` images, 20 MB each, inside the project. For example, say "send `out/bug.png` along so Codex can see it".
- **Analyse only, change nothing** (`sandbox="read-only"`): say "let Codex read only, no edits".
- **Limit where it may edit** (`allowed_paths`): see [Safety](#safety).

### 2. Team of roles: `codex_run_team`

```
implementer follows the plan ─► tester writes tests ─► server runs verify_cmd
        ▲                                               │
        │                          fail ◄───────────────┤ pass
        │                            │                  ▼
        │                            │        reviewer reads the diff (read-only)
        │                            │                  │ CHANGES_REQUESTED
        └── implementer fixes in the same session ◄─────┘          APPROVE ─► done
```

#### Roles

- **implementer** (may edit files): follows the plan.
- **tester** (may only write test files):
  - Names files the way the project does (`test_*.py`, `*.test.ts`, `FooTest.java`, `FooTests.cs`, a `tests/` or `*.Tests/` folder...). It is told to add at most 10 tests.
  - Works from the goal and plan and **does not see the implementer's report**, so the tests check the requirement instead of copying what the code happens to do.
  - Touching a source file stops the run with `tester_touched_source`.
- **reviewer** (read-only): reads the diff and concludes with `VERDICT: APPROVE` or `VERDICT: CHANGES_REQUESTED`.
  - **Runs only when the check has passed.** While tests fail, the implementer fixes them directly and no review turn is spent.
  - Every issue is `[blocking]` (wrong behaviour, missing requirement, security hole...) or `[minor]` (small remark). **Only `blocking` issues force another round**; the number of minor ones is in `review.minor_issues` for Claude to decide on.
  - The diff sent to the reviewer includes the content of new files. Past 20,000 characters, files that do not fit are listed for the reviewer to open, and returned in `review.diff_omitted` so Claude can check them.
  - Files you were already editing before the task are reported separately, so the reviewer does not ask Codex to drop them.

#### Check command

- **`verify_cmd`** is any command where exit code 0 means pass: `pytest -q`, `npm test`, `python scripts/check.py`... The server runs it, so it costs no Codex turn. The last 60 lines are returned; the full log is in `.codex-bridge/*-verify-*.log`.
- It does not go through a shell, so `&&` and `|` do not work: write a script if you need several steps. The program must be listed in `CODEX_VERIFY_ALLOW`.
- **`quick_verify_cmd`** (optional) is a fast command used in every round, for example only the related tests. Once it passes, the full `verify_cmd` runs once at the end.

#### Limits and stop reasons

At most `max_rounds` = 3 rounds and `max_codex_calls` = 8 turns (Gemini turns included). After 1 hour no new agent turn starts. The team also stops early if the implementer changes nothing or the same failure repeats. The reason is in `status`:

| `status` | Meaning |
|---|---|
| `passed` | The check passed and the reviewer approved (if review is on) |
| `max_rounds_reached` | Out of rounds without passing |
| `stuck_no_changes` / `stuck_same_failure` | The implementer changed nothing / same failure as the previous round |
| `tester_touched_source` | The tester edited a source file (not reverted; see `tester_source_files`) |
| `verify_timeout` / `final_verify_failed` | The check timed out / the full command at the end failed |
| `codex_budget_exhausted` / `time_budget_exhausted` | Out of turns / out of time |
| `outside_allowed_paths` | A role edited a file outside `allowed_paths` (not reverted; see `outside_files`) |
| `implementer_failed`, `tester_failed`, `reviewer_failed`, `no_session_id` | Codex failed or no session could be read |
| `error` | Unexpected error midway (see `error`); finished steps are still in `steps` |

To save turns, switch off `write_tests` (no tests written) or `review` (no review). Even when `status` is `passed`, Claude should still read the diff before reporting to you. Without git the team still runs, but it cannot detect being stuck, cannot tell which files the tester edited, and has no checkpoints.

#### Going back when Codex breaks something

The bridge takes a snapshot before Codex runs (`checkpoint_start`) and at the start of each round (`rounds[i].checkpoint`). Just say "go back to round 1": Claude calls `codex_restore_checkpoint` to preview which files would change, asks you, and only then does it (`apply=true`).

- Every file in `working_dir` returns byte for byte to the snapshot: later edits are replaced (including your own) and files created later are deleted. The current state is saved first, so you can undo it with the `undo` checkpoint in the result.
- Branches, commits, what you have already added with `git add`, and git-ignored files are not touched.
- Checkpoints of the last 5 runs are kept. No snapshot is taken when `working_dir` (without git-ignored files) is larger than 200 MB; the result then has `checkpoint_error`.
- Checkpoints live in `refs/codex-bridge/`: a normal `git push` does not send them, but `git log --all` shows them. Delete them all with `git for-each-ref --format="delete %(refname)" refs/codex-bridge/ | git update-ref --stdin`.

#### Letting the agent look at the result and fix it (optional)

For UI, drawings and video: a check command knows whether something runs, not whether it looks good. Pass `preview_images`, the images your check command creates on every run, such as a contact sheet of frames:

```json
"verify_cmd": "node render.mjs", "preview_images": ["out/sheet.png"], "visual_rounds": 1
```

- Once the check has passed (and the reviewer approved), the implementer looks at the images, fixes the worst spots, and everything is checked again. Works with both Codex and Gemini.
- Each look costs one more agent turn. `visual_rounds` defaults to 1, at most 3, and does not count against `max_rounds`. If the agent sees nothing to fix, it stops there.
- The images must be inside `working_dir` and freshly created by the check command (best kept in a git-ignored folder). If an image is missing or old, this step is skipped, the reason is in `look.skipped`, and the result is still `passed`.
- The same happens if the look turn fails before changing any file. If it had already changed something, `status` reports the failure and there is a `look.failed`, because that version has not been checked again; use that round's checkpoint to return to the version that passed.

### 3. Parallel: `codex_run_parallel`

```
shop/                      main (untouched)
shop.codex-wt/login/       branch codex/login       ◄── Codex 1 ┐ at the same time
shop.codex-wt/csv-export/  branch codex/csv-export  ◄── Codex 2 ┘ (2 by default)
```

- Each task runs in its own **git worktree** next to the repo, on branch `codex/<name>`. At most 6 tasks per call.
- Worktrees are created from the last commit (HEAD): uncommitted changes in the main folder are **not** in them (the server warns you). The repo needs at least one commit.
- A task with a `verify_cmd` runs as the team above and has the same `status` values. Without one, a single implementer does one turn and `status` is `done`, `codex_failed`, `outside_allowed_paths` or `error`.
- Each result is committed to its own branch (`chore(codex): <name>`) unless `commit=false`. `overlapping_files` lists files edited by several tasks (likely merge conflicts).
- If `working_dir` is a subfolder (for example `backend/` in a monorepo), Codex and `verify_cmd` run in that same subfolder of the worktree, and only changes inside it are committed. A worktree is a copy of the whole repo, so `CODEX_ALLOWED_ROOTS` must contain the **repo root**, not just the subfolder.
- There are no checkpoints and no look step: each task has its own branch, so you can simply drop it.
- Parallel is **faster, not cheaper**: every Codex shares your account's quota.

**The server never merges.** What happens next: Claude reviews each branch with `codex_review_branch` → asks you → you (or Claude, once allowed) merge → `codex_worktree_cleanup` removes the worktrees. Branches are kept; delete one with `git branch -d codex/<name>` when you no longer need it.

---

## Customization: model, reasoning effort, Gemini

**Nothing to set by default**: the bridge passes no model or reasoning effort, and Codex uses its own configuration.

If you want something else, tell Claude, for example "use high effort" or "use model gpt-…". Order of precedence:

> the role's own setting (`role_settings`) > call parameter > environment variable (`CODEX_MODEL`, `CODEX_REASONING_EFFORT`) > Codex default

**Per role** (`codex_run_team`, `codex_run_parallel`): for example a light reviewer and a strong implementer:

```json
"role_settings": {"reviewer": {"reasoning_effort": "low"}, "implementer": {"reasoning_effort": "high"}}
```

When Codex keeps getting something wrong, you can raise the effort in `codex_followup`.

### Gemini (optional): reviewer or implementer

Needs the [Antigravity CLI](https://antigravity.google) (`agy`) installed and logged in. For both roles:

- The bridge **never picks** Gemini by itself: only when you ask (or your project's `CLAUDE.md` says so).
- The tester role cannot use Gemini, because the tester has to run tests.
- Codex's shared `model`/`reasoning_effort` do not apply. List model names with `agy models`, or set a default with `AGY_MODEL`.
- If agy fails or runs out of quota, that role switches to Codex **for the rest of the run**; the failed step is marked with `fallback`. The failed agy turn still counts against `max_codex_calls`.

#### Gemini as reviewer

A different model may catch different mistakes. Tell Claude "have Gemini review it", which is the same as:

```json
"role_settings": {"reviewer": {"engine": "agy", "model": "gemini-4-carbon-medium"}}
```

An agy reviewer always runs read-only (`--mode=plan --sandbox`).

#### Gemini as implementer, for example to build a UI

Tell Claude "have Gemini build the UI", which is the same as:

```json
"role_settings": {"implementer": {"engine": "agy"}}
```

- agy runs with `--mode=accept-edits --sandbox`: it edits files in the project but **cannot run commands** (build, tests, dev server). The server still runs `verify_cmd`; tester and reviewer are still Codex, unless you also pick Gemini for the reviewer.
- **It cannot delete or rename files.** agy lists files to delete in the questions section of its report; Claude reads that and deletes them, or hands it to Codex.
- Writing a file **outside** the project is blocked by agy: the turn stops with `cần quyền "write_file"` (needs the "write_file" permission), then the role switches to Codex.
- Fix rounds continue the same agy session. When it has to switch to Codex, the bridge opens a new session and resends the full goal and plan.
- Files edited by agy appear in the plan view with the label `(agy)`. In `steps`, agy steps have `"engine": "agy"`.
- The plan should say who creates which file and how tests are written. For example "only edit index.html; the tester writes `test_*.py` with unittest, check with `python check_ui.py`". Writing "create no other files" keeps the tester from writing tests; leaving out the test type may give you browser tests that `verify_cmd` cannot run.

Tried for real with agy 1.6.1 and Codex CLI 0.179.0 on a scratch repo (building a to-do page in HTML/JS).

---

## Results and logs

Everything a tool returns goes into Claude's context, so the bridge keeps the output short:

| Content | Returned at most |
|---|---|
| Codex report | 2,000 characters. Longer ones lose the middle and keep the head and tail (where the questions and the `VERDICT` line are) |
| Diff | 12,000 characters (`max_chars`). Longer ones return only `diff_stat`; Claude then reads file by file with `paths` |
| File lists | 100 entries, with the total in `<name>_total` when cut |
| Check output | The last 60 lines, and only for the last round |
| `codex_run_team` | Only the last step and the last review have a `report`; other steps have a `brief` (questions/issues section) |
| `codex_run_parallel` | A `brief` per task |

- **Full versions** are in `<project>/.codex-bridge/`, with paths in `report_log`, `plan_log` and `log`. `codex_history` lists recent plans and reports with their first 500 characters. Old logs are zipped by month into `archive-YYYYMM.zip`.
- **If git fails or times out** the result has `git_error`, so it is not mistaken for "no changes".
- **Diffs and detailed progress** are written to the [plan view](#visual-progress-plan-view) page; tools only add its path as `plan_view`.

**Codex token usage** (when the Codex CLI reports it):

- `codex_run_team` has `usage` for the whole run and for each step; `codex_run_parallel` has it per task and in total.
- `codex_run_plan` / `codex_followup` return `session_usage`, which is **cumulative for the whole session**.
- `cached_input_tokens` is the part of `input_tokens` that was reused from the cache.
- Gemini turns have no numbers.

---

## Visual progress (plan view)

A local HTML page where you can see what Claude plans to change, what Claude and Codex have changed and why, and how far Codex is, without asking Claude. The data is written to a file, so diffs and progress cost no Claude tokens. The page itself is in Vietnamese.

### Opening the page

- Any project: `<project>/.codex-bridge/plan-view.html`. It exists after the first Codex run through the bridge, or after Claude writes a plan if the hook is on. Its path is in `plan_view` in the tool result.
- In this repo: `docs/plan-view.html`.

Open it directly in a browser; no server is needed. The page refreshes every 5 seconds (untick **Tự làm mới**, "auto refresh", to stop).

### What is on the page

| Section | Content |
|---|---|
| **Đang làm** (in progress) | The delegated task: which role is running and for how long, Codex's 5 latest actions (commands, files just edited, messages) and the plan it was given. With nothing running, it shows the last run. agy does not report single actions |
| **Các bước** (steps) | Claude's plan, with each step to do / in progress / done. Click a step to filter the folder tree by its files; the **Xem … file đã sửa** button jumps to the step's diffs |
| **Cây thư mục** (folder tree) | The project's real tree (from `git ls-files`), coloured by state: to edit, editing, done, affected. Edited files show `+added −removed`; click one to open its diff. Untouched folders are dimmed |
| **Tiến độ Codex** (Codex progress) | Every delegation is a run. Team: one row per round, `implementer → test → reviewer`. Parallel: one chip per task. Click a chip for the report, test output, `VERDICT` and token count |
| **Chỗ đã sửa** (edits) | Grouped by step, with the step's name as the purpose. Each file is labelled `Claude` or `Codex · <role/task>`; click to open the diff against HEAD |
| **Vừa sửa** (recent) | The last 30 edits |

### Who writes the data

Everything is in `<project>/.codex-bridge/plan.js`:

- **The plan**: Claude writes it before each multi-step task and updates the status as steps start and finish (`CLAUDE.en.md.example` tells it to).
- **Codex's edits and progress**: written by the server. Only files that changed during that run count (hashes before and after), so Claude's earlier edits are not credited to Codex.
- **Claude's edits**: the hook `scripts/plan_touch.py`, enabled as shown below. It only writes when `plan.js` already exists.

### Enabling the hook for Claude's edits (optional)

Add this to the project's `.claude/settings.local.json` (change the path to your codex-bridge repo), then open `/hooks` or restart Claude Code:

```json
{
  "hooks": {
    "PostToolUse": [{
      "matcher": "Edit|Write|MultiEdit|NotebookEdit",
      "hooks": [{
        "type": "command",
        "command": "python \"D:/path/to/codex-bridge/scripts/plan_touch.py\" 2>/dev/null || true",
        "timeout": 10
      }]
    }]
  }
}
```

The hook does not interrupt Claude (errors are ignored). For git-ignored files only the name is recorded, never the content.

### Limits

- Each file's diff is kept up to 8,000 characters; past 1 MB, `plan.js` drops the diffs of the oldest edits (keeping file names and line counts). The last 10 Codex runs are kept.
- A plan with no step in progress that is older than the latest commit is moved to `<date time>-plan.js`; reopen it with the "Mở kế hoạch khác…" (open another plan) button.
- The hook only sees edits made with Claude's Edit/Write tools, not edits made by shell commands.
- Edits are attached to the step in progress. A file missing from the step's `files` is labelled **ngoài file của bước** (not in the step's files). If there has been a commit since the step first received an edit, the step counts as forgotten: new edits go to "Ngoài kế hoạch" (outside the plan) with the label **bước cũ chưa cập nhật** (stale step).
- Diffs are against HEAD, so when two steps edit the same file, the later one also shows the earlier one's changes.
- "Codex ghi: …" (Codex says) is Codex's own claim; the diff is the evidence.

---

## Tools

| Tool | What it does |
|---|---|
| `codex_run_plan(plan, working_dir, sandbox, model, reasoning_effort, timeout_sec, allowed_paths, images)` | Give Codex a plan, wait, return the report + `session_id` + changed files |
| `codex_followup(session_id, message, working_dir, ...)` | Continue in the same Codex session (fixes, answers). Same options as above; they are not remembered from the previous call |
| `codex_review_changes(working_dir, paths, max_chars)` | `git diff` against HEAD (staged changes included) + names of new untracked files, inside `working_dir` only |
| `codex_history(working_dir, limit)` | List recent plans/reports in `.codex-bridge/` |
| `codex_run_team(goal, plan, working_dir, verify_cmd, ...)` | An implementer / tester / reviewer team that loops until it passes |
| `codex_restore_checkpoint(working_dir, checkpoint_ref, apply)` | Preview, then return files to a `codex_run_team` checkpoint (the current state is saved first so it can be undone) |
| `codex_run_parallel(tasks, working_dir, max_parallel, commit, ...)` | Several independent tasks at once, each with its own worktree + branch `codex/<name>` |
| `codex_review_branch(working_dir, branch, paths, max_chars)` | Diff of a branch from where it left HEAD, like a PR |
| `codex_worktree_cleanup(working_dir, names, force)` | Remove the worktrees in `<repo>.codex-wt`, keeping the branches. Skips worktrees you created elsewhere, and those with uncommitted changes unless `force` |
| Prompt `plan_for_codex(task, working_dir)` | Workflow template: read code → plan → delegate → review → fix → summarize |

---

## Environment variables

All optional. Set them with `-e NAME=value` in `claude mcp add`, or under `env` in Claude Desktop.

| Variable | Default | Meaning |
|---|---|---|
| `CODEX_ALLOWED_ROOTS` | (empty = any folder) | Only work inside these folders. **Recommended** |
| `CODEX_BIN` | found in PATH | Path to codex, for example `C:\Users\<name>\AppData\Roaming\npm\codex.cmd` |
| `CODEX_MODEL` | (Codex's own) | Default model for Codex |
| `CODEX_REASONING_EFFORT` | (Codex's own) | Default reasoning effort: `low`, `medium`, `high`... |
| `CODEX_TIMEOUT_SEC` | 1800 | Maximum time per agent turn (seconds) |
| `CODEX_VERIFY_TIMEOUT_SEC` | 300 | Maximum time per run of the check command (seconds) |
| `CODEX_VERIFY_ALLOW` | `pytest,python,python3,py,npm,npx,node,pnpm,yarn,ffprobe,make,cargo,go,dotnet,mvn,gradle` | Programs allowed as check commands (comma-separated) |
| `CODEX_TEAM_MAX_SEC` | 3600 | After this long, `codex_run_team` starts no new agent turn (seconds) |
| `CODEX_MAX_PARALLEL` | 2 | Tasks running at the same time in `codex_run_parallel` |
| `CODEX_LOG_KEEP` | 50 | Newest logs kept as they are; older ones are zipped in batches |
| `CODEX_LOG_MAX_MB` | 50 | Total size of the zip files; past it the oldest zip is deleted (the newest is always kept) |
| `AGY_BIN` | found in PATH | Path to `agy` |
| `AGY_MODEL` | (agy's own) | Default model when a role runs on Gemini |

**On timeout, or when you press Esc**, Codex is stopped completely, child processes included. Finished work stays; if there is a `session_id`, ask Claude to continue with `codex_followup`.

---

## Safety

### What Codex may do

- **Sandbox**: Codex only runs as `workspace-write` (may edit inside the project folder) or `read-only`. The bridge does **not** allow `danger-full-access`. Codex is told not to commit or push.
- **Set `CODEX_ALLOWED_ROOTS`**: if it is empty, the bridge accepts any folder.
- **Limit edits with `allowed_paths`**, for example `["src/pay", "README.md"]` (relative to `working_dir`, no `*`, needs git). Codex is told first, then the bridge compares files before and after. Edits outside are returned as `outside_files`; `codex_run_team` and that task of `codex_run_parallel` stop with `outside_allowed_paths`. The tester may still add test files elsewhere. The bridge **does not revert anything** and cannot see git-ignored files.
- **Quota**: every Codex (and Gemini) turn uses your account's quota.

### Check commands run outside the sandbox

`verify_cmd` runs **with your permissions**, on code Codex has just written (tests, `conftest.py`, scripts...). `CODEX_VERIFY_ALLOW` only prevents calling the wrong program by accident; it is not a security barrier: `python`, `node` and `npx` can run any code. Only use `verify_cmd` on projects whose tests you are willing to run.

### Agent output is untrusted

- A `session_id`, model name or branch name starting with `-` is rejected, so it cannot become a CLI flag (such as one that turns off the sandbox).
- None of the bridge's git commands run **git hooks** (husky, pre-commit...), because Codex can edit hooks stored in the repo.
- If `.codex-bridge/` is a symlink/junction, the bridge refuses to write logs; log files that are symlinks are skipped.
- At most 16 MB of a child process's output is kept per stream; numeric parameters such as `timeout_sec`, `max_chars`, `limit` and `max_parallel` are clamped to sensible ranges.

### Secret masking

Before writing logs, writing the plan view page and returning reports / check output / errors to Claude, secrets are replaced with `[REDACTED]`: OpenAI, Anthropic, GitHub, Google, AWS and Slack keys, JWTs, private keys, passwords in URLs, and the values of names such as `API_KEY`, `SECRET`, `TOKEN`, `PASSWORD`. Keep in mind:

- Only common formats are recognised, so still keep secrets in a git-ignored `.env`, not in code or plans.
- Plans sent to Codex, and the diffs of `codex_review_changes` / `codex_review_branch` / the reviewer, are **not masked**: a reviewer must see the real code to spot a leaked secret.
- Logs written by older versions (before this feature) are not rewritten on disk.

---

## Troubleshooting

| Symptom | What to do |
|---|---|
| `claude mcp list` does not show `codex-bridge`, or shows it as failed | Register again (step 3) with the **full paths** to `python.exe` in `.venv` and to `server.py`; run `.venv\Scripts\python server.py` to look for import errors |
| `codex` cannot be started | Point `CODEX_BIN` to `codex.cmd` (see `where.exe codex`) |
| "… nằm ngoài CODEX_ALLOWED_ROOTS" (outside the allowed folders) | Add the project folder to `CODEX_ALLOWED_ROOTS` and register the server again |
| "… không nằm trong CODEX_VERIFY_ALLOW" (not an allowed check program) | Use a program from the list, or add yours to `CODEX_VERIFY_ALLOW` |
| "… có ký tự đặc biệt của cmd.exe" (contains cmd.exe special characters) | On Windows, `npm`/`npx`/`yarn` go through cmd.exe, so `verify_cmd` must not contain `& \| < > ^ % "`. Move the command into a `package.json` script |
| The result has the `warning` "Không đọc được session_id" (could not read session_id) | The Codex CLI may have changed its output format; `codex_followup` does not work for that run. Delegate again with `codex_run_plan` and report it to this repo |
| `timed_out: true` | The task is too long: split the plan, or raise `timeout_sec` / `CODEX_TIMEOUT_SEC`; if there is a `session_id`, use a followup to continue |
| A reviewer or implementer step has `fallback` | agy is not installed, not logged in, out of quota, or was denied a permission; the role has already switched to Codex. See the step's `errors` and check with `agy --version` |
| "Repo chưa có commit nào" (the repo has no commits) when running in parallel | Commit once before using `codex_run_parallel` |
| "Đã có thư mục …" / "Nhánh codex/… đã tồn tại" (folder / branch already exists) | Call `codex_worktree_cleanup`, merge or delete the old branch, or rename the task |
| "… là symlink hoặc trỏ ra ngoài dự án" (is a symlink or points outside the project) | Delete `<project>/.codex-bridge` (the symlink/junction) and run again |
| You just updated but nothing changed | Restart Claude Code / Claude Desktop |
| The console prints a `cp1252` error on Vietnamese text | It is a console display problem, not a code problem: set `PYTHONIOENCODING=utf-8` |

---

## Development

```
server.py                   entry point: creates the server, then mcp.run() over stdio
codex_bridge/
  app.py                    creates FastMCP, registers tools + prompt, sends periodic progress
  tools.py                  the 9 MCP tools: only wires the parts below together
  prompts.py                the plan_for_codex prompt
  parallel.py               runs several tasks at once, reports overlapping files
  worktree.py               creates / commits / removes git worktrees
  team.py                   the multi-role loop and its guardrails
  checkpoint.py             per-round checkpoints of codex_run_team: save and restore
  roles.py                  the roles: instructions + sandbox; per-role settings
  verify.py                 runs the check command (allowlist, no shell)
  scope.py                  limits which files a task may edit (allowed_paths)
  images.py                 checks images sent to agents; instructions for the look step
  viz.py                    writes progress and diffs to plan.js for the plan view page
  codex.py                  calls `codex exec`, reads JSONL   ← the only part tied to the Codex CLI
  agy.py                    calls the Antigravity CLI (Gemini)
  git.py                    git status / diff (read-only), change fingerprint
  workspace.py              folder checks; writes/reads/zips logs in .codex-bridge/
  redact.py                 masks secrets
  process.py                runs child processes: stdin, timeout, stops the whole process tree
  config.py                 environment variables, PLAN_HEADER, limits
scripts/plan_touch.py       Claude Code hook: records Claude's edits in plan.js
docs/plan-view.html         the plan view page (the server copies it to a project's .codex-bridge/)
docs/luong-hoat-dong.html   workflow diagram (Vietnamese / English)
CLAUDE.md.example           snippet for the CLAUDE.md of projects using the bridge
CLAUDE.en.md.example        the same, in English
tests/                      tests with a fake Codex/agy (no quota used)
```

**Running the tests** (free, no real Codex calls):

```powershell
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
```

GitHub Actions runs the same suite on Windows (Python 3.12) and Ubuntu (Python 3.10, 3.12).

**Extending:**

- New tool: an `async` function in `tools.py`, added to `ALL_TOOLS`. The signature becomes the schema and the docstring becomes the description Claude reads, so write it carefully.
- New role: define a `Role` and add its name to `RoleName` in `roles.py`, then call it in the loop in `team.py` (and add it to the role lists in `check_settings`).
- Another agent: a module next to `codex.py` that returns the same dict shape (`exit_code`, `session_id`, `codex_report`, `errors`, `stderr_tail`), like `agy.py`.

**Conventions:** Conventional Commits (`fix(team): ...`). Docstrings and error messages are in Vietnamese, instructions sent to Codex in English. The README has two versions: when you change `README.md`, change `README.en.md` too.

## License

MIT. See [LICENSE](LICENSE).
