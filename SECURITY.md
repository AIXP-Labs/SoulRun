# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability, please report it privately through GitHub Security Advisory:

**[Report a vulnerability](https://github.com/AIXP-Labs/SoulRun/security/advisories/new)**

Please do not disclose the issue publicly until a fix is available. A defect inside the engine is fixed in
the engine and brought in with `tools/upgrade_engine.py`; see [GOVERNANCE.md](GOVERNANCE.md).

## Scope

This software is **experimental** and provided **as-is** for research and educational purposes. There is no guaranteed response time, no SLA, and no bug bounty. The authors will review reports on a best-effort basis.

For full terms, see [LICENSE](LICENSE) (Apache 2.0).

## Handling a Suspected Disclosure

1. Stop sharing the affected output. Preserve only the minimum necessary investigation evidence in a private,
   access-restricted location; use synthetic examples in public reports, not user messages or run caches.
2. Revoke or rotate any exposed credential at its issuer. Deleting a file, masking a response or isolating a
   local copy does not revoke that credential.
3. Review the relevant source, historical revisions, packages, logs, backups and provider sessions. Scope any
   cleanup explicitly, preserve unrelated evidence and do not claim that remote copies have disappeared.
4. Record what was inspected, changed and left unresolved. Local cleanup does not prove that a credential was
   unused or that no disclosure occurred elsewhere; follow the private reporting process above.

## Supported Versions

Security fixes target the current `main` branch and latest published release
unless a release note explicitly says otherwise. Older releases do not receive
guaranteed backports. Confirm the installed version and the engine it carries with
`soulrun --version` and verify the engine files with `soulrun --verify-engine`;
review [CHANGELOG.md](CHANGELOG.md) before reporting or deploying a fix.

## Deployment Baseline

- SoulRun itself opens no network connection and calls no model. A host may send the opening
  instruction, `ctx.text` and the user's words to a provider. A host-supplied transport, registry
  script or program tool may also send data. Check each destination, approved inputs, retention
  and permissions independently. A capability flag does not grant permission.
- Run data in `soulrun_cache_dir` holds the conversation: the user's messages, the
  model's reports, gate questions and answers. `.soulrun/entries/<N>.txt` keeps the
  full text of a turn printed by the command line. SoulRun does not encrypt any of
  it. Restrict filesystem access, keep the folder out of shared or synchronized
  locations, and use encrypted storage where the data classification requires it.
- SoulRun attempts to write a `.gitignore` of `*` when it creates a run folder,
  or takes one for the first time that has none; verify it exists, since the write is best effort. After
  that the owner's choice stands. Use a dedicated run folder. On first use, unrelated files
  are refused; existing run data, the ignore file and certain system files are allowed. Once
  `.soulrun` is present, the first-use check no longer protects against mixing in unrelated data.
  A folder holding an engine program is refused. On Linux and macOS SoulRun requests `0700`
  when creating the run root. Check actual permissions; `soulrun --doctor` can warn about
  access by other users.
- Windows retains the same `0o700` creation policy. Python 3.11.10 / 3.12.4 and later minor series can apply a
  protected DACL that a restricted token cannot use. This limitation remains in 1.0.4 (S1).
  There is no automatic inheritance or ACL widening. A pre-created directory must already be permitted
  by the host and suitable for sensitive data; neither pre-creation nor `.gitignore` proves privacy. A parent
  write probe in `--doctor` does not test a nonexistent child's later access or any other user's permissions.
- `session_id` separates conversations; it is not authentication. Hosts that serve
  mutually untrusted users must give each trust domain its own `soulrun_cache_dir`
  (or agent folder) and enforce access themselves. With `SOULRUN_MANAGED_CACHE_PARENT`, allocate
  a private parent per trust domain. The digest separates engine builds, not people.
- Treat public blocks as visible to the intended user, not to everyone. Before expanding references,
  authorize the requester for the target runs. `host.expand_refs` uses the parent of `cache_dir` to
  find runs; it does not restrict references to that one run or check a session ID. For reports,
  also pass the authorized `session_id` to `host.execution_report`. A matching digest verifies
  content, not the reader's rights. See [host integration](docs/guide/02-soulbot-integration.md#rules-a-host-must-keep).
- CLI `--json` is a transport format, not a redaction mode. A question can contain paths or session
  identifiers in its structured fields. Even if terminal output was shortened or an answer was
  rejected, a saved `full_text_file` can contain the original input. Do not attach it to a public issue.
- On the command line SoulRun reads the user's words from a file or standard input,
  not from a message argument in the process list. A user's shell command that creates
  that file or supplies input can still retain the words in history; avoid embedding secrets there.
  The same file-based transport holds for a human's answer given through
  `soulrun(cmd="gate-answer", answer=...)`: the tool receives the temporary file's path, not the answer
  in its arguments. Use an access-controlled temporary directory. Cleanup is best effort; interruption
  or a failed deletion can leave the answer on disk. Check locally for residual files. The examples read the
  user's words from a file or standard input too. Once a command-line turn has its run, SoulRun tries to move
  the input file into `_soulrun/message.<n>.txt` under that run; check the original path if the move fails.
  If only the message file blocks first use of the run root, the CLI can temporarily move
  it into `soulrun-message-*/`. Without a run it tries to put it back. Check private temporary
  storage after interruption. `--keep-message-file` disables both moves; keep the file outside
  the cache root. Neither option prevents the run from recording the message.
  Use standard input or a private file for sensitive text. On a command line SoulRun also prints,
  after engine replies, the text of the blocks meant for the human, for the model to show: the run's own public
  text, which a host program would show the human anyway.
- In an agent folder, `aiap/aiap_list.py` and `aisp/aisp_list.py` (registry scripts)
  are run by the engine at every run, with the interpreter running SoulRun, and
  rewrite the JSON lists beside them: keep only scripts you trust there (`soulrun
  --doctor` names them). A program folder with its registry script is used only
  through its agent folder, so the script cannot be bypassed by naming the folder.
- The bundled engine and every AIAP/AISP program, including their Python tools,
  are executable trust boundaries. The model runs the commands its text names: in
  the slim form (the default) SoulRun's launcher with the interpreter running
  SoulRun, in the entry-path form the engine's scripts with the `python` its shell
  finds, and in either form the program's own tools; in either form, too, a sub-agent
  runs the engine's scripts with the `python` its shell finds. Process-level
  sandboxing and the model program's permission rules are the host's and provider's
  responsibility, not SoulRun's.
- `cmd` runs one of the bundled engine's own tools with the interpreter running
  SoulRun, and nothing else. `soulrun.host.engine(name)` imports an engine module
  into the host process: treat it as trusted in-process code. `soulrun --report`
  (`host.execution_report`) reads only inside that run's own folder (its index, its
  execution-report records and the report file), checks that the report is bound to
  the run and to the link's digest, and refuses symbolic links (`REPORT_PATH_UNSAFE`).
- Besides the program folders and the run folder, the engine reads the files (and
  lists the folders) a node's evidence names as its artifacts or sources, wherever
  the path points, to record their SHA-256 and size and to check what the node
  claims about them; the run records then hold those paths and digests. One
  diagnostic also reads a local file outside the run folder: `next_node.py
  --observe-dispatch-return` (run by a model or a host, never by SoulRun itself)
  may read the Claude Code session record of a dispatched sub-agent under
  `~/.claude/projects` (`.jsonl` only, at most 64 MB) to report what it saw. What
  it reports is diagnostic only and never lets a run continue.
- The engine's tools use plain top-level module names (`lib`, `prepare_cache` ...).
  In a host process those names belong to the engine once SoulRun loads it: a module
  of the same name from elsewhere is refused (`ENGINE_NAME_CLASH`), never used.
- Verify an installed copy with `soulrun --verify-engine`: every bundled engine file
  is compared with the SHA-256 recorded in `engine_manifest.json`, and a changed,
  missing, or extra file is reported, and so is a manifest whose file list no longer
  gives the digest it records. The manifest is installed with the engine, so this
  cannot prove that nobody changed files, list and digest together: against that,
  compare `soulrun --engine-info`'s `installed_digest_now` - worked out from the
  files themselves - with a digest obtained independently for the intended build. This is
  different from checking the SHA-256 of the downloaded archive. `--engine-info` and `--doctor`
  can include local paths; share only the fields needed for a report.
- `tools/check_dist.py` fails a build whose engine folder is not exactly the files
  the manifest installs, that misses one of SoulRun's own required files, that
  carries a cache, run data, a kept engine, a repository folder or a `.env` file,
  declares a runtime dependency, carries any file SoulRun does not ship (the wheel
  holds only `src/soulrun`'s files, the source archive only what pyproject.toml's
  sdist list includes, plus the `PKG-INFO`, `pyproject.toml` and `.gitignore` the
  build backend adds itself), or holds a credential, a home-folder path, an unexpected
  e-mail address, or a user name in an archive header (the rules in
  `tools/privacy_rules.py`, shared with the documentation check).
- `.engine_backups/`, kept by `tools/upgrade_engine.py`, is local only and is never
  packaged.
- SoulRun has no runtime dependency. The `dev` and `release` extras are for tests and
  packaging only; dependency scans of a development environment do not prove that a
  program, a model-generated action, or the host is safe.

## Before sharing a workspace or package

Share a clean copy, not a working agent directory. Include only reviewed program files and required
resources. Keep the run cache, message files, reports and provider profiles private: they can contain
the original request, replies and local paths. Check the actual files in the copy and each built archive.
For a reproducible example, replace real inputs with synthetic ones and run it in a fresh directory.

## Repository and Tooling Hygiene

- Ignore local environment variants, provider profiles, private keys, raw logs and build outputs. Keep the
  sanitized `.env.example` and legitimate public JSON examples reviewable. Ignore rules do not remove tracked
  files, clean history, encrypt records or provide access control; review actual public inputs and built packages.
- Local authentication stores such as `.ssh`, `.aws`, `.docker`, the gcloud/gh directories under `.config`,
  and `.npmrc` are ignored and refused in distribution archives. Public examples with distinct names remain
  reviewable. Only the explicit project/neutral email allow-list applies; diagnostics do not print the matched
  credentials, personal paths or unapproved email addresses.
- Keep quick-start messages outside the checkout. Only the root names `msg.txt` and `message.txt` are
  ignored as a precaution; the same names in examples and fixtures remain visible. Never put real inputs
  in those files. The `.env.example` exception is for a sanitized file, not a directory or a content exemption.
  The source build skips ignored directories. Templates belong in reviewed sources, not in the wheel.
- Keep credential backups outside the checkout. The rules cover common backups of login files, pip settings
  and private keys, not arbitrary backup names. Use placeholders in database URLs.
- Run the documentation checker only on public paths inside the checkout. Privacy checks scan the original
  text as well as compatibility-normalized Unicode and one layer of percent encoding. They do not decode
  every possible format. Review the actual inputs, not just the scan result.
- Keep release archives free of local metadata. Review unexpected ZIP comments or extra fields, gzip
  filenames or comments, tar owner IDs and extended headers before rebuilding from a clean source tree.
  Do not strip fields from a verified package and reuse its old digest.
- Keep raw JUnit XML, session exports and databases in a private directory outside the checkout. The ignore rules
  cover common report names, rotated logs, SQLite sidecars, `.private-evidence/` and SoulRun's temporary
  `soulrun-answer-*.txt` files and `soulrun-message-*/` folders. Arbitrary names are not covered. Source and
  distribution checks reject JUnit reports and SQLite databases by content; public fixtures must be synthetic.
- Keep pip configuration, shell histories and temporary engine copies private. If an engine update stops
  partway through, check for `src/soulrun/soulrun_aiap.new/` and `src/soulrun/soulrun_aiap.old/` before
  retrying. These directories are ignored; preserve them separately if needed. Verify the active engine.
- Before staging, check both `git status --short` and `git ls-files -ci --exclude-per-directory=.gitignore`.
  The second command should print nothing. Review any hits privately. CI checks out with read-only repository
  permissions and does not persist checkout credentials. For local checks, `SOULRUN_PRIVACY_WORDS` accepts
  comma-separated private markers such as a build machine's name. Do not put the values in a committed file.
- Do not put credentials in command arguments, issue reports, screenshots or test fixtures. Use synthetic
  values in public regressions and keep raw evidence private. A file being consumed, moved or deleted is not
  evidence of secure erasure. Provider/host logs and program tools have their own retention and network policies.
- The SDK attempts to remove its temporary answer file even if writing or preparing the command fails.
  Use a private temporary directory: abrupt termination or a failed unlink can still leave a copy.
  Do not forward raw command errors to public logs. Even a failed JSON parse can include a tool's last
  stderr line in the SDK exception. Share the error code and a sanitized summary instead.
- `human_turn` and host capability values are assertions a trusted caller must supply truthfully, not
  independently authenticated identities. A report or writable proof file cannot by itself establish the
  original child's identity. Default diagnostic reports must not be treated as execution authorization.
- A scan without matches is bounded evidence for the inspected inputs, not proof about all history, ignored
  directories, remote copies or future files. Record exclusions and artifact SHAs; never publish raw private
  paths or original sessions just to demonstrate a successful privacy check.

---

# 安全政策

## 报告漏洞

如发现安全漏洞，请通过 GitHub Security Advisory 私下报告：

**[报告漏洞](https://github.com/AIXP-Labs/SoulRun/security/advisories/new)**

在修复发布之前请勿公开披露问题。引擎内部的缺陷在引擎里修复，再用 `tools/upgrade_engine.py` 换进来；见
[GOVERNANCE.md](GOVERNANCE.md)。

## 范围

本软件为**实验性**软件，按"现状"提供，仅供研究和教育用途。无响应时限承诺、无 SLA、无 Bug Bounty。作者将尽力审阅报告。

完整条款见 [LICENSE](LICENSE)（Apache 2.0）。

## 疑似泄露的处置

1. 停止共享受影响输出。仅在访问受限的私有位置保留调查所需的最少证据；公开报告使用合成示例，不附用户消息或运行缓存。
2. 到发行方撤销或轮换任何暴露的凭据。删除文件、掩码响应或隔离本机副本不等于撤销凭据。
3. 核查相关源码、历史修订、安装包、日志、备份和服务商会话。清理须明确范围、保全无关证据，不声称远端副本已消失。
4. 记录已检查、已修改和尚未解决的事项。本机清理不能证明凭据未被使用或未在别处泄露；按上文流程私下报告。

## 支持版本

除非发布说明另有声明，安全修复面向当前 `main` 分支和最新正式版本；旧版本不保证回补。报告或部署修复前，
用 `soulrun --version` 确认安装的版本和它带着的引擎，用 `soulrun --verify-engine` 核对引擎文件，并检查
[CHANGELOG.md](CHANGELOG.md)。

## 部署基线

- SoulRun 本身不建立网络连接，也不调用模型。宿主可能把开场指令、`ctx.text` 和用户原话发送给提供方。
  宿主绑定的传输、登记脚本和业务程序工具也可能发送数据。应分别核对各自的目的地、获准输入、留存和权限。
  声明支持某项能力不等于获得使用许可。
- `soulrun_cache_dir` 里的运行数据就是对话本身：用户的消息、模型的报告、门的问题和回答。`.soulrun/entries/<N>.txt` 保存命令行
  打印过的那一轮的全文。SoulRun 不加密其中任何内容。应限制文件系统权限，不把这个目录放在共享或同步的位置，并在数据分级要求时
  使用加密存储。
- SoulRun 新建运行目录、或第一次接管一个没有忽略文件的目录时，尝试写入内容为 `*` 的 `.gitignore`；这是尽力而为，须核对它确实存在。
  之后归目录的主人决定。
  应使用专用运行目录。首次使用时拒绝无关文件，允许已有运行数据、忽略文件和部分系统文件。
  目录中已有 `.soulrun` 时不再用首次检查阻挡混入的其他数据。存放引擎程序的目录仍被拒绝。
  在 Linux、macOS 上创建运行根时请求 `0700`。请核实实际权限；`soulrun --doctor` 可提醒其他用户的访问风险。
- Windows 保持 `0o700` 创建策略。Python 3.11.10 / 3.12.4 及以后次版本可能应用受限令牌无法使用的受保护 DACL。
  1.0.4 仍有此限制（S1），不自动继承或放宽 ACL。预建目录必须本来就被宿主允许且适合敏感数据；预建和 `.gitignore` 均不证明私有。
  `--doctor` 的父目录写入探针不验证尚不存在的子目录后续访问能力，也不验证其他用户的权限。
- `session_id` 只用来区分对话，不是身份认证。服务互不信任用户的宿主，必须给每个信任域单独的 `soulrun_cache_dir`（或代理目录），
  并自行做访问控制。使用 `SOULRUN_MANAGED_CACHE_PARENT` 时，为每个信任域单独准备受限父目录。摘要区分构建，不区分用户。
- 公开块是给指定用户展示的内容，并非任何人都能读取。展开引用前，宿主必须核实请求者对引用所指运行的访问权限。
  `host.expand_refs` 用 `cache_dir` 的父目录查找运行，不会把引用限制在该场，也不校验会话编号。
  读取报告时还应给 `host.execution_report` 传入已核验的 `session_id`。摘要用于核对内容，不鉴定读者权限。
  见[宿主接入规则](docs/guide/02-soulbot-integration.md#rules-a-host-must-keep)。
- 命令行的 `--json` 是传输格式，不是脱敏模式。提问的结构化字段可能带路径或会话标识。即使终端输出已截短或答复被拒绝，
  `full_text_file` 指向的文件仍可能含原始输入，不要将它附到公开 issue。
- 在命令行上，SoulRun 从文件或标准输入读用户的话，不把消息放进进程参数；但用户为创建文件或提供输入写的 shell 命令仍可能留下历史，
  不要把秘密嵌进去。经
  `soulrun(cmd="gate-answer", answer=...)` 交的回答也一样：工具参数里仅有临时文件路径，不含答复正文。
  请限制临时目录访问权限。清理只是尽力而为；中断或删除失败可能留下原文，请在本机核查残留。两个示例也从文件或
  标准输入读用户的话。命令行上的一轮有了运行以后，SoulRun 尝试把输入文件移到该场的 `_soulrun/message.<n>.txt`；
  迁移失败时核对原路径。若首次使用只受消息文件阻挡，命令行可能把原件暂移到 `soulrun-message-*/`，
  未创建运行时尝试放回。发生中断还须核对私有临时目录。`--keep-message-file` 禁用两次移动；
  原件应放在缓存根之外。无论是否保留原件，运行中都可能记录消息。
  敏感文字应使用标准输入或私有文件。在命令行上，SoulRun 还会在引擎回复后面打印要给人看的块的
  正文，由模型展示给人：这是运行自己的公开内容，有宿主程序时宿主同样会展示给人。
- 代理目录里的 `aiap/aiap_list.py`、`aisp/aisp_list.py`（登记脚本）会被引擎在每场运行里用运行 SoulRun 的解释器执行，并改写旁边的
  JSON 名单：那里只放你信得过的脚本（`soulrun --doctor` 会列出来）。带登记脚本的程序目录只能经它的代理目录用，点名这个目录绕不过脚本。
- 带着的引擎和每个 AIAP/AISP 程序（包括它们的 Python 工具）都是可执行代码信任边界。模型运行交给它的文字里写的命令：简装形式
  （默认）下是用运行 SoulRun 的解释器运行 SoulRun 的启动文件，入口路径形式下是用它的命令行找到的 `python` 运行引擎的脚本，两种
  形式下都会运行程序自己的工具；不管哪种形式，子代理也都用它的命令行找到的 `python` 运行引擎的脚本。进程级沙箱和模型程序的权限规则
  由宿主和服务商负责，不在 SoulRun 的保证范围内。
- `cmd` 只用运行 SoulRun 的解释器运行带着的引擎自己的一个工具，不运行别的。`soulrun.host.engine(name)` 会把一个引擎模块导入
  宿主进程：应把它当作受信任的进程内代码。`soulrun --report`（`host.execution_report`）只读那一场自己的运行目录里的东西（它的
  索引、它的执行报告记录和报告文件），要求报告和这一场、和链接里的摘要都对得上，并拒绝符号链接（`REPORT_PATH_UNSAFE`）。
- 除了程序目录和放运行的目录，引擎还会读节点的证据里点名为产物或来源的文件（是目录时列出其中的文件），不论路径指向哪里，
  用来记下它们的 SHA-256 和大小、核对节点关于它们的说法；运行记录里会留下这些路径和摘要。另有一项诊断会读放运行的目录以外的本机文件：
  `next_node.py --observe-dispatch-return`（由模型或宿主运行，SoulRun 自己从不调用）可能读 `~/.claude/projects` 下某个被派发的
  子代理的 Claude Code 会话记录（只读 `.jsonl`，最多 64 MB），报告它看到了什么。报告的内容只作诊断，从不让运行因此接着走。
- 引擎的工具用很普通的顶层模块名（`lib`、`prepare_cache` 等）。SoulRun 载入引擎以后，宿主进程里这些名字归引擎：别处来的同名模块
  会被拒绝（`ENGINE_NAME_CLASH`），绝不拿来用。
- 用 `soulrun --verify-engine` 核对装好的副本：每个引擎文件都和 `engine_manifest.json` 里记下的 SHA-256 比对，改动、缺少或多出的
  文件都会报出来；清单里的文件列表算不出它记下的总摘要时也会报出来。清单是和引擎一起装上的，所以它证明不了没人同时改了文件、
  列表和总摘要；请将 `soulrun --engine-info` 的 `installed_digest_now`（从文件本身计算）与独立取得的目标构建摘要比对。
  这与下载归档的 SHA-256 核对是两件事。`--engine-info` 和 `--doctor` 可能包含本机路径；反馈时只分享必要字段。
- 下面这些情况 `tools/check_dist.py` 会让构建失败：引擎文件夹里的文件不正好是清单要装的那一批；缺了 SoulRun 自己必需的文件；
  带进了缓存、运行数据、留底的引擎、仓库文件夹或 `.env` 文件；声明了运行时依赖；带了 SoulRun 不发的文件（wheel 里只能有
  `src/soulrun` 的文件，源码包里只能有 pyproject.toml 的 sdist 名单里的，加上构建工具自己加的 `PKG-INFO`、`pyproject.toml`、
  `.gitignore`）；有凭据、本机用户目录路径、意外的邮箱地址，或者归档头里带用户名（规则在 `tools/privacy_rules.py`，和文档检查共用）。
- `tools/upgrade_engine.py` 保留的 `.engine_backups/` 只在本机，从不打进安装包。
- SoulRun 没有运行时依赖。`dev` 和 `release` 两组额外依赖只用于测试和打包；对开发环境做依赖扫描，不能证明某个程序、某个模型
  生成的操作或宿主是安全的。

## 共享工作区或软件包前

单独准备一份干净副本，只放入审查过的程序文件和必要资源，不直接共享正在使用的代理目录。
运行缓存、消息文件、报告和服务商配置可能包含请求原文、答复和本机路径，应私有保留。
逐项检查副本和每份构建归档的实际内容。需要提供可复现示例时，改用合成输入并在新目录中试跑。

## 仓库与工具卫生

- 凭据备份也请放在仓外。规则覆盖登录文件、pip 配置和私钥的常见备份名称，不能穷举任意命名。数据库连接地址请用占位符。
- 文档检查只指定仓内公开路径。隐私检查保留原文扫描，另查 Unicode 兼容规范化和一层百分号编码，
  不能识别所有编码方式。仍须审查实际输入，不能只看扫描结果。
- 发行包不应携带本机元数据。发现异常 ZIP 注释或扩展字段、gzip 文件名或注释、tar 属主编号和扩展头时，
  先核实来源，再从干净源码重新构建。不要修改已验制品后沿用原摘要。
- 忽略本机环境变体、服务商配置、私钥、原始日志和构建输出；保留脱敏 `.env.example` 和合法公开 JSON 示例可审。
  ignore 不移除已跟踪文件、不清历史、不加密、不提供访问控制；仍须审查实际公开输入和构建包。
- 快速开始的消息文件应放在仓外。为防误提交，只额外忽略仓库根目录的 `msg.txt` 和 `message.txt`。
  示例和夹具目录中的同名文件仍可见，不能放真实输入。`.env.example` 例外仅适用于脱敏模板文件，
  不放行同名目录，也不免除正文检查。构建源码包时跳过已忽略的目录；模板可保留在已审源码中，不装入 wheel。
- 忽略并拒绝把本机 `.ssh`、`.aws`、`.docker`、`.config` 下的 gcloud/gh 目录和 `.npmrc` 等认证材料打入发行归档。
  使用不同名称的公开示例仍可审。只保留明确的项目和中性邮箱允许名单；诊断不回显匹配的凭据、个人路径或未授权邮箱。
- 原始 JUnit XML、会话导出和数据库应写到仓外私有目录。忽略规则覆盖常见报告名、轮转日志、SQLite 伴随文件、
  `.private-evidence/` 和 SoulRun 临时生成的 `soulrun-answer-*.txt`、`soulrun-message-*/`，不能识别任意命名的文件。
  源码和发行包检查均按内容拒绝 JUnit 报告和 SQLite 数据库。公开测试只用合成夹具。
- pip 配置、终端历史和引擎临时副本应私下保管。引擎更新中断时，在重试前检查
  `src/soulrun/soulrun_aiap.new/` 与 `src/soulrun/soulrun_aiap.old/`。这两处均被忽略，
  有保留需要时先在仓外单独备份，再核对实际使用的引擎。
- 暂存前核对 `git status --short` 和 `git ls-files -ci --exclude-per-directory=.gitignore`。后者应无输出；
  如有命中，在本机私下核对。CI 仅读取仓库，不保留检出凭据。本地检查可通过 `SOULRUN_PRIVACY_WORDS` 提供
  构建机名等私有标记，多个值用逗号分隔，不把实际值写入提交文件。
- 不把凭据放进命令参数、Issue、截图或测试夹具。公开回归用合成值，原证据私有保留。文件被消费、移动或删除不证明安全擦除。
  服务商、宿主日志和业务工具有各自的留存与联网政策。
- SDK 即使在写入回答或准备命令时报错，也会尝试清理自己的临时回答文件。进程突然终止或删除失败仍可能留下副本，
  请使用私有临时目录。不要把原始错误转发到公开日志。命令输出无法解析为 JSON 时，SDK 异常也可能包含工具标准错误的
  最后一行。对外只提供错误码和脱敏摘要。
- `human_turn` 与宿主能力由受信调用者如实声明，不是独立认证的身份。报告或可写证明文件本身不能证明原 child 身份，
  默认诊断报告不能当成执行授权。
- 扫描未命中只说明本次检查过的输入，不证明所有历史、忽略目录、远端副本或未来文件安全。记录排除范围和制品 SHA；
  不为证明扫描通过而公开私人路径或原始会话。

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: SoulRun V1.0.4. www.soulrun.dev
