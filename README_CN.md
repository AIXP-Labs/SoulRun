# SoulRun

**不绑定宿主的 AISOP 执行引擎，运行 AIAP 程序与 AISP 技能**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green.svg)](LICENSE)
[![CI](https://github.com/AIXP-Labs/SoulRun/actions/workflows/ci.yml/badge.svg)](https://github.com/AIXP-Labs/SoulRun/actions/workflows/ci.yml)

[English](README.md) | 中文文档

[快速开始](#快速开始) · [Python API](#用法) · [CLI](#命令行) · [宿主](#给宿主用的入口) ·
[接续运行](#接着一场运行) · [隐私](#隐私与本机文件) · [已知限制](#已知限制) ·
[当前验收](#soulrun-104-本地验收范围) · [文档地图](docs/README.md)

> **SoulRun 1.0.4 · 2026-12-16** · SDK 1.0.4，内置内核 1.0.4
>
> [安装](#安装) · [版本变化](CHANGELOG.md#104---released-2026-12-16) · [GitHub v1.0.4](https://github.com/AIXP-Labs/SoulRun/releases/tag/v1.0.4) · [PyPI 1.0.4](https://pypi.org/project/soulrun/1.0.4/)

## SoulRun 是什么？

SoulRun 执行以 **AIAP 程序包**（`*_aiap`）或 **AISP 技能**（`*_aisp`）交付的 AISOP 流程。
它一次交付一个节点，把已接受的结果记在本机磁盘上。需要人做决定时，流程暂停等待答复。
运行中断后，宿主可以在引擎核验通过后，从已记录的进度继续。

**SoulRun 负责执行。** 宿主管理会话、工具权限和用户界面；[SoulACP](https://soulacp.dev) 等连接层负责接入模型。
SoulRun 自己不调用模型。

- **只想试用？** [安装](#安装)后运行 `python -m soulrun` 看本地帮助，不需要模型或业务程序。
- **从终端使用？** [命令行](#命令行)准备一轮请求或执行一条引擎命令。完整流程需要宿主接入模型和工具。
- **接入自己的应用？** 先判断这一轮该交给谁。下面是假设已有匹配程序的宿主代码片段：

```python
import soulrun

message = "生成本周工作报告"
ctx = soulrun(user_message=message, session_id="conversation-1", host_tools={"agent": False})
if ctx.doubt or ctx.kind == "guide":         # 人的问题或本地帮助，不问模型
    show_to_the_human(ctx.text)
elif ctx.kind in ("program", "text_only") and ctx.cache_dir is not None:
    reply = send_to_your_model(ctx.system_prompt, ctx.text + "\n\n" + message)
```

`send_to_your_model` 和 `show_to_the_human` 是宿主提供的占位函数。上例只演示如何判断该把内容交给谁。
展示回复和记录送达的完整步骤见[第一次调用](#第一次调用)，也可以直接运行[不调用真实模型的宿主示例](examples/minimal_host.py)。

SoulBot、[SoulAgent](https://soulagent.dev)、脚本和终端都可以接入同一套 SDK。
具体程序能否运行，取决于宿主是否提供所需的工具、权限和人机交互能力。

### 核心特性

- **统一入口。** 调用 `soulrun(...)` 准备新一轮或接续已有对话。不带参数时返回使用说明，不创建运行。
- **人做决定。** 选择不明确时，引擎会询问用户，不会代答。见[公理 0](#soulrun-里的公理-0)。
- **本地保存。** 引擎随包安装，运行数据单独保存在 `soulrun_cache_dir`，默认是程序旁的 `.soulrun_cache`。请将其作为私有数据保护。
- **按需交付。** 默认只把当前步骤所需的引擎指令交给主对话。这种[简装形式](#程序形式)不限制文件访问，不能代替沙箱。
- **宿主接入。** `soulrun.host` 支持送达记账、中断处理和子代理事件报告。不同对话可并行，同一对话的消息按顺序处理。
- **零运行时依赖。** SDK 和引擎只用 Python 3.11+ 标准库。用 `soulrun --verify-engine` 核对内核资源，用 `soulrun --doctor` 检查代理环境。

### 1.0.4 有哪些变化？

- **逐题确认。** “不保存”不授权写入；选择“不导出”后，程序仍可继续收尾。同一节点有多道题时，
  中断恢复后每个答复仍对应原题。澄清需求或同意换人不能代替批准。
- **文字答复。** 宿主须先展示待答题目并登记送达，再提交文字。命令执行成功不等于答复已被接收。
  菜单编号仍代表选项；要提交数字原文或明确的空串，请使用宿主的原生文字输入。
- **输入与证据。** 支持的 AISP 内联子图可通过 `context_filter` 缩小输入范围。确认前核实断言失败时，
  程序可走已声明的错误分支，但不能据此认定用户同意。Markdown 表格不再把邻格的百分数或小数误作论据数量。
  已核验论据的编号和标签仍须同格。文件操作要核对实际写入和读回，不能只看终答。
- **隐私。** 即使准备命令失败，SDK 也会尝试清理临时回答文件。部分错误减少了原文回显，
  但[日志和运行文件](#隐私与本机文件)仍可能包含敏感信息。

### SoulRun 里的公理 0

[人类主权与福祉](https://hsaw.dev)要求宿主把需要决定的事项交给人，并传回人的真实答复。SoulRun 执行以下规则：

| 规矩 | SoulRun 怎么做 |
|---|---|
| **先问再运行** | 指定程序不存在、指定运行不匹配、未完成的运行与本次请求或内核构建冲突时，人的回合收到 `ctx.doubt`，不新建运行。没有消息却同时指定 AIAP 和 AISP 时也会先问人。 |
| **从不替用户编话** | 没有话、点名了一个程序时，用空消息运行它；需要话的程序经引擎的人类主权疑惑门去问人。SoulRun 从不替人写请求。 |
| **从不替人选** | 指定的程序就用指定的，绝不悄悄换掉；哪个候选合用户的话由引擎判断，拿不准就交给人。 |
| **从不替人答** | 原样展示问题。对于 `ctx.doubt`，按用户所选选项指定的动作处理。对于运行中的门，将用户的实际答复作为消息传回。机器回合（`human_turn=False`）不能代答（`HUMAN_REPLY_REQUIRED`）。 |
| **不悄悄改目录** | 显式指定的缓存位置不可用时会报错，不静默换目录。引擎设置另有默认值，请核对 `--doctor` 的警告。 |
| **运行数据留在本机** | SoulRun 自己不建立网络连接，宿主和程序工具可能发送数据。请保护运行目录，并在使用消息文件后核对原路径。见[隐私与本机文件](#隐私与本机文件)。 |
| **记录执行依据** | 每场运行都记录实际使用的目录及其选择依据。`soulrun --doctor` 报告本地运行条件和警告。 |

引擎在一场运行里遵循同一条公理：用户门和人类主权疑惑门会让运行停下，直到人回答；人按停止，这一轮就结束。

---

## 快速开始

### 前置条件

| 需要 | 说明 |
|---|---|
| Python 3.11+ | 这是最低版本，不代表所有更新的解释器都已验收。见[已验证测试基线](#已验证测试基线)。 |
| 模型所在环境能找到 `python` 命令 | 默认简装形式的主对话使用运行 SoulRun 的解释器；入口路径形式、子代理和业务程序可能按名称调用 `python`。`soulrun --doctor` 会检查两者，找不到 `python` 时报告失败。 |
| 需要模型时有可接入模型的宿主 | 宿主发送指令和用户消息，提供所需工具并展示回复。查看帮助、核对安装不需要模型。 |
| Windows 上的具名时区 | 若 `--doctor` 提示缺少数据，在相应解释器中安装 `tzdata`（见[已知限制](#已知限制)） |

### 安装

使用宿主实际运行的 Python 解释器从 PyPI 安装。全新环境执行：

```bash
python -m pip install soulrun
```

如需固定到本版，改用 `python -m pip install "soulrun==1.0.4"`。对应的 GitHub 标签是 `v1.0.4`。
从源码安装请固定该标签或已核验的完整提交；`main` 是开发源码。详见[安装选项](INSTALL.md#十一安装方式速查)。

**升级前还有未完成的运行？** 请保留原环境和原缓存根。即使版本号相同，其他构建也无法
[接续或取消](#接着一场运行)这些运行。请把新版本装到独立环境，再核对宿主实际加载的构建：

```bash
python -m soulrun --version        # SDK 版本和内置引擎版本
python -m soulrun --verify-engine  # 核对已装引擎与本地清单
python -m soulrun --engine-info    # 在本地查看，输出包含安装路径
```

SDK 1.0.2 和 1.0.3 都显示内核 1.0.3。请将 `installed_digest_now` 与所选构建的可信内核摘要比对。
这不是 wheel 或源码包的 SHA-256。

要改 SoulRun 本身、跑它的测试，在本仓库的一份检出里可编辑安装：`python -m pip install -e ".[dev]"`；构建和发布见 [INSTALL.md](INSTALL.md)。

### 第一次调用

SoulRun 自带执行引擎，不附带业务程序。从代理目录运行以下命令。先把可信程序放在 `aiap/<名称>_aiap/`
或 `aisp/<名称>_aisp/` 下。将用户请求写进私有的 UTF-8 文件 `msg.txt`，放在代理目录，**不要放进新缓存根**。

```bash
python -m soulrun --doctor
```

检查通过并核实警告后，才准备第一轮。这里假定宿主不能派子代理：

```bash
python -m soulrun --session-id conversation-1 --user-message-file msg.txt --keep-message-file --host-tool agent=false
```

返回的可能是给用户的问题，也可能是模型指令。命令不会连接模型，也不代表程序已经完成。
`--keep-message-file` 保留原文件，运行记录中仍可能有正文。需要通过打字回答问题时，请先接好[菜单送达](#人看到的是什么)。

**使用 Python 接入时**，`message` 是用户原话。展示、保存和调用模型的函数由宿主提供，每个对话使用稳定的 `session_id`。

```python
import soulrun

from soulrun import host

ctx = soulrun(user_message=message, session_id="conversation-1",
              host_tools={"agent": False})   # 照实说宿主能做什么：不给时引擎当作能派子代理
if ctx.doubt or ctx.kind == "guide":          # 原样给人看，不调用模型
    show_to_the_human(ctx.text)
elif ctx.kind in ("program", "text_only") and ctx.cache_dir is not None:
    reply = send_to_your_model(ctx.system_prompt, ctx.text + "\n\n" + message)   # 先开场指令，再这一轮的文字
    shown = host.expand_refs(reply, cache_dir=ctx.cache_dir)
    if "⟦engine:" in shown:
        raise RuntimeError("Unresolved engine reference; delivery not recorded")
    show_to_the_human(shown)
    store_reply(reply)                      # 由宿主保存
    host.after_turn(ctx.cache_dir, reply)    # 宿主已展示并保存该场回复后记账
```

本例假设宿主不能管理子代理。`host_tools={"agent": False}` 只声明这项能力，不会禁用模型命令行自己的工具。
只有允许在主对话执行的节点才能这样运行。要求子代理的原生 AISP 入口可能返回 `AISP_AGENT_CAPABILITY_UNAVAILABLE`。

示例要求展示或保存失败时中止流程，不能静默返回成功。展示不完整时不要调用 `host.after_turn`；
若已完整展示但宿主不保存对话，省去 `store_reply`，调用时传 `response_persisted=False`。
它只描述是否保存，不控制送达。见[可运行示例](examples/README.md)。

本例假定所有用户处在同一信任域。`session_id` 不是身份认证，`host.expand_refs` 从选定的缓存根读取，
不能代替会话访问检查。
服务互不信任用户的宿主，须为每个信任域分配独立缓存根，并在读取、展开或展示引用前完成权限核验。见[安全基线](SECURITY.md#部署基线)。

包带类型标注（`py.typed`），但类型检查器认不出「模块可以调用」：做类型检查的宿主写 `from soulrun import run`、调用 `run(...)`，
是同一个函数，返回 `Ctx`（给了 `cmd=` 时返回 `CmdResult`）。

对一条用户请求使用假模型的宿主循环见 [`examples/minimal_host.py`](examples/minimal_host.py)；
[`examples/soulacp_host.py`](examples/soulacp_host.py) 是经 SoulACP 接入真实模型的变体。

---

## 架构

### SoulRun 在哪一层

```text
宿主（SoulBot、SoulAgent、一个脚本、一个终端会话）
  │  soulrun(user_message=..., session_id=...)
  ▼
SoulRun 准备本轮
  ├─ guide 或 ctx.doubt → 宿主直接展示 ctx.text，不调用模型
  └─ 模型回合 → 宿主发送 ctx.system_prompt、ctx.text 和用户原话
       ├─ text_only → 模型只回文字，不运行命令
       ├─ program → next-node → 执行 → node-commit → 重复直到暂停或完成
       └─ 收到任一类回复后 → 宿主展开引用、展示回复，再记录送达情况
```

### 程序和数据是分开的

| 什么 | 在哪 |
|---|---|
| 引擎（程序） | 安装好的 `soulrun` 包里面，只读 |
| 运行 | `soulrun_cache_dir`，通常是代理目录下的 `.soulrun_cache`。请使用专用目录。首次使用时拒绝无关文件，任何时候都不能在此放置引擎程序。删除它也会删除未完成的运行。 |
| 你的程序 | `aiap_dir`、`aisp_dir`（默认是代理目录里的 `aiap/`、`aisp/`） |

### 受管缓存根

需要并行使用多种内核构建时，将 `SOULRUN_MANAGED_CACHE_PARENT` 指向旧缓存树之外一个已存在的绝对路径目录。
已装内核须通过核验，实际缓存根是父目录下按内核摘要命名的子目录。显式缓存设置不得指向别的根。
这只隔离构建，不隔离用户或宿主进程；宿主仍须限制文件系统权限。旧场保留在原构建和原缓存根。

### Windows运行目录权限

本补丁**尚未修复**受限令牌下默认目录不可用的问题：保留`mode=0o700`，不自动继承父ACL、不增加主体、不改已有目录权限。
Windows从Python **3.11.10**、**3.12.4**开始，以及Python3.13及以后版本，会特殊处理这个mode；受保护的DACL可能让受限进程
无法写入自己刚建的目录。创建可以返回成功，随后写入却失败，`.gitignore`也可能缺失；它的写入是尽力而为，不是访问控制保证。

必要时，只在宿主允许且实际ACL适合保存敏感运行数据的位置，预建专用空目录，再传`--soulrun-cache-dir`（SDK：`soulrun_cache_dir`）。
预建不证明目录私有：可能继承宽泛的父权限，可写父目录也可能允许替换。不要预建内部`.soulrun`子目录，不通过扩大已有ACL、提权或关闭沙箱
绕过去。已有目录权限保持原样，须实际核对`.gitignore`是否写成。

目标还不存在时，`--doctor`只探测最近的已存在父目录；父目录写入探针`OK`不证明新目录创建后可访问或私有。已有目录检查的是当前进程
能否写入，不是所有主体的有效权限。见[安全边界](SECURITY.md#部署基线)。

### 运行目录中有什么

以下文件位于各平台的 `soulrun_cache_dir` 中。使用真实数据前，先核对目录权限和忽略规则。
`.gitignore` 不能代替访问控制。

| 路径 | 谁的 | 是什么 |
|---|---|---|
| `.gitignore` | SoulRun 的 | 内容是 `*`，减少误把运行数据纳入的机会。新建或首次接管没有它的空目录时尝试写入，属于尽力而为，须核对文件确实存在；之后归目录的主人决定。它不移除已跟踪文件、不阻止强行纳入、不加密、不做访问控制 |
| `.execution_cache/<N>/` | 引擎 | 每场运行一个目录。保留最近 100 场（`CACHE_NUM`），只清理更早且已结束的运行，不清理进行中或待答的运行。保留的运行越多、索引越大，读取和校验可能越慢。 |
| `.soulrun/runs/<N>.json` | SoulRun 的 | 这一场是用哪些目录建的，每个目录是参数、环境变量还是默认给的；开这一场的 SoulRun 版本、引擎版本和引擎摘要，以及它的候选。之后再记下这一场有没有拿到简装形式、简装形式出过的问题 |
| `.soulrun/turns/<N>.json` | SoulRun | 记录最近一轮。`turn_id`（即 `ctx.turn_id`）是场号，不是轮次；`turn` 才是轮次。场号可复用，`trace_id` 变化后从第 1 轮重新计数。同一场在两分钟内以相同消息重新准备，只有提供相同的 `host_turn_id` 才保留原轮次。 |
| `.soulrun/delivered/<N>.json` | SoulRun 的 | 简装形式的一轮里，这一轮已经拿到了引擎程序的哪些部分，以及这一轮的 `turn_id`、`host_turn_id`、`turn`；新的一轮重新开始记（见[程序形式](#程序形式)） |
| `.soulrun/entries/<N>.txt` | SoulRun 的 | 命令行打印过的那一轮的全文 |
| `.soulrun/undelivered/<N>.jsonl` | SoulRun 的 | SoulRun 命令行没能打印出来的引擎回复，每条一行（读的一方关了管道）；回复本身引擎已留在这场运行里 |
| `.soulrun/prepare.lock` | SoulRun 的 | 空文件；准备运行时，操作系统在它上面加的锁让别的进程等着，两个进程不会拿到同一个运行编号。进程不管怎样结束，锁都会自动放开 |

除了命令行那一轮挪进运行目录的消息文件（`<运行>/_soulrun/message.<n>.txt`），SoulRun 不往任何一场运行自己的文件夹里写东西；
引擎删掉一场运行以后，SoulRun 为它记的东西也跟着清掉。

---

## 用法

### 用 Python

下面是字段与调用方式速查，不要逐行当成一次运行执行。实际接入请从[第一次调用](#第一次调用)开始。
只在拿到当前运行的 `ctx.cache_dir` 后，才对该运行执行引擎命令。

```python
import soulrun

ctx = soulrun(user_message="...")            # 包本身可以直接调用；soulrun.run 是同一个函数
ctx.kind          # "program" | "text_only" | "guide"
ctx.text          # 本地帮助和运行前的问题展示给用户；模型轮交给模型
ctx.system_prompt # 和这一轮配套的开场指令：放在宿主原来放开场指令的地方
ctx.cache_dir     # 这一轮属于哪一场运行
ctx.session_id    # 哪个对话：照传进来的，或者 SoulRun 定的
ctx.turn_id       # 引擎的 turn_id：就是场号，一场里每一轮都相同
ctx.entry_mode    # 引擎把这句话当成了什么：fresh、resume、recovery、terminal……
ctx.program_form  # "slim"（默认）、"entry_path" 或 "full"；不运行东西的一轮是 None
ctx.slim_fallback # 这一轮为什么用入口路径形式而不是简装形式，否则是 None
ctx.doubt         # SoulRun 在把这一轮交给引擎前要问人时才有：问题的代码和选项
ctx.data          # 引擎自己的回答，原样

soulrun()                                    # 使用说明；不新建任何东西
soulrun(aiap="daily_report")                 # 指定一个程序，用空消息准备这一轮
soulrun(cmd="next-node", cache_dir=ctx.cache_dir)   # 运行一个引擎命令
```

`ctx` 还有 `blocks`（同一段文字，分成一块一块）、`places`（用了哪些目录、每个是谁给的）、`program`（这一轮交出程序时的程序文字）
和 `as_dict()`。包本身还有 `soulrun.__version__`、`soulrun.ENGINE_VERSION`、`soulrun.engine_info()` 和 `soulrun.guide()`。

### 交回的是什么

| `ctx.kind` | 什么时候 | 怎么办 |
|---|---|---|
| `program` | 一场运行准备好了 | 把 `ctx.text` 和人的话交给模型，`ctx.system_prompt` 作为开场指令 |
| `text_only`，`ctx.doubt` 没有值 | 引擎判断这一轮不该进程序（比如人点了停止之后、中断后请人确认时、取消时） | 把 `ctx.text` 交给模型；模型只回文字、不运行命令 |
| `text_only`，`ctx.doubt` 有值 | SoulRun 在把这一轮交给引擎运行前有问题要问；可能已有旧场 | 把 `ctx.text` 原样给人看，然后等；不问模型 |
| `guide` | 没有话、没有点名程序、也没有 `cmd` | 读它 |

### 人看到的是什么

**生成菜单、向人展示、登记送达是三件事。** 在宿主中按以下顺序处理：

1. **取当前题目。** 子代理停在业务门时，主对话先调用一次 `next-node` 取得菜单。
   `host.observe_agent_return` 只记录交回，不生成菜单，也不证明用户看过。
2. **展开并展示。** 对模型回复调用 `host.expand_refs(reply, cache_dir=ctx.cache_dir)`，
   将 `⟦engine:<运行>/<文件>⟧` 换成实际的菜单、节点内容或终答。若引用仍未解析或显示被截断，先停止，不登记送达。
3. **记录这一轮。** 对已完整展示的模型回复（包括 `text_only`），按[第一次调用](#第一次调用)处理保存，
   再调用 `host.after_turn(ctx.cache_dir, reply)`。示例传入模型原始回复。不要把本地帮助或运行前的提问当作模型回复。
4. **等人答当前题。** 若用户在看到当前菜单前就已回复，不要代为重放。自由文字题需要送达回执，见[命令行](#命令行)。

停止、重启、断线或执行故障后的恢复题若由宿主直接展示，先用 `host.open_question` 读取，
确认完整展示后才用该题的 `question_id` 调用 `host.mark_question_delivered`。这不是任意业务门的通用送达接口。

### 接着一场运行

把问题展示给用户，等用户给出真实答复 `answer`。沿用[第一次调用](#第一次调用)时的代理目录、缓存根、
会话编号和宿主能力。返回的上下文仍按同样的方式处理，决定是直接展示，还是交给模型。

```python
ctx = soulrun(user_message=answer, session_id="conversation-1", host_tools={"agent": False})
```

引擎会核对答复是否属于当前待答问题。传入 `cache_dir` 时，它必须指向该对话最近一场未完成的运行。
同一对话要等上一轮结束后再处理下一条消息，提前送入的消息可能被当成上一轮中断。

**怎么判断答复是否被接收？** 如果 `(ctx.data.get("gate_answer") or {}).get("status")` 为 `"REJECTED"`，
这次答复未被接受。不要把 `entry_mode` 为 `resume` 当成批准，也不要自动重交。先核对当前题面、选项和送达记录。
这个检查使用 Python 上下文，CLI 的 `--json` 不返回完整的 `ctx.data`。

**升级后遇到 `ENGINE_BUILD_MISMATCH`：** 保留原运行。要接续或结束它，请使用原 SDK、内核构建、缓存根和会话。
原环境无法恢复时，另开对话处理新任务。见[升级规则](CHANGELOG.md#102---released-2026-12-12)。

恢复时沿用已接受的结果，不重复执行对应步骤。外部操作的结果如果不明，重试前先核实实际情况。
接续运行本身不等于授权新子代理。

### 没有用户的话时

| 调用方式 | 结果 |
|---|---|
| 未指定程序，或只提供程序目录 | 返回本地使用说明，不开始运行。 |
| 只指定 `aiap=` 或 `aisp=` | 用空消息准备该程序。如果必须有输入，由引擎向用户提问，不替用户编写请求。 |
| 同时指定两者 | 先用中英文询问要运行哪一个，因为没有消息可用于判断语言。 |

同一对话只能接续一场运行。若还有未完成的运行，且并非为指定程序创建，引擎先询问用户
（`DESIGNATED_RUN_UNFINISHED`）：接续原运行、另开对话运行指定程序，或取消。有消息时也遵守此规则。

### 参数

都可以不给。

| 参数 | 不给时 | 意思 |
|---|---|---|
| `user_message` | 无消息 | 已解码的用户原话。空白不算消息，不能与 `cmd` 同时使用。 |
| `session_id` | 一个代理目录算一个对话（`ctx.session_id` 写明是哪个） | 这句话属于哪个对话；有对话的宿主应当总是给 |
| `cache_dir` | 由引擎去找这个对话的那一场 | 这句话是冲着哪一场说的；必须是这个对话没做完的那一场 |
| `aiap_dir`、`aisp_dir` | `agent_dir` 下面的 `aiap`、`aisp` | 放着很多程序的大目录 |
| `aiap`、`aisp` | 不指定 | 指定某一个程序：目录路径、它的入口文件，或者到上面的大目录里按名字找 |
| `agent_dir` | `SOULRUN_AGENT_DIR`，再没有就是当前目录 | 代理目录：放你的程序的目录，程序在它下面的 `aiap/`、`aisp/` 里（这是 SoulBot 的叫法，它的每个代理都有一个这样的目录） |
| `soulrun_cache_dir` | 非受管模式：`SOULRUN_CACHE_DIR`，未设则为 `<agent_dir>/.soulrun_cache` | 放运行的目录。它必须是新的、空的，或者本来就是 SoulRun 的。别和 `cache_dir` 混了：那是里面的一场运行。相对路径按当前目录解析，不按代理目录。见[受管缓存根](#受管缓存根)。 |
| `user_id`、`channel`、`model`、`host_fences`、`host_tools`、`human_turn`、`host_turn_id`、`origin_type` | 引擎的默认 | 宿主对这一轮知道的事。不给 `host_tools` 等于说宿主**能**派子代理：不能的宿主要写 `{"agent": False}` |
| `slim_program` | 开 | 简装形式，见[程序形式](#程序形式)；给 `False`（`SOULRUN_SLIM_PROGRAM=false`、`--no-slim-program`）就是入口路径形式，也就是 SoulBot 的文字 |
| `inline_program` | 关 | 试验性的第二步形式，见[程序形式](#程序形式)；开了它就不用简装形式，不能和 `slim_program=True` 同时给。两个开关只收 `True`、`False` 或不给；对应的环境变量只认 1/true/yes/on 和 0/false/no/off（空值算没设），别的值报 `SWITCH_INVALID` |
| `cmd` | — | 改为运行一个引擎命令；不能和 `user_message` 同时给。命令自己的选项写成关键字参数（`node=`、`payload=` 等），另有 `args=[...]`、`stdin=`、`timeout=`；SoulRun 自己的参数不能和它一起给（`ARGUMENT_NOT_FOR_CMD`） |

显式指定的目录不可用时，SoulRun 不擅自改用其他目录。`soulrun.SoulRunError` 带固定的 `code`，
在已知时提供出错的 `field` 和期望值 `expected`。调用不对是 `UsageError`，引擎无法加载是 `EngineUnavailable`；
引擎自身的错误保留原错误码。常见情况见 [GUIDE.md](GUIDE.md)。

### 用哪一个程序

参数只决定**候选有哪些**。用哪一个，由引擎的主程序按用户的话来判断；拿不准就问人。

| 给了什么 | 候选 |
|---|---|
| 什么都没给 | `aiap_dir` 和 `aisp_dir` 里的全部 |
| `aiap=` 或者 `aisp=` | 就这一个 |
| 两个都给 | 就这两个 |
| 指定了，同时又给了大目录 | 只用指定的 |
| 指定的找不到 | 什么都不运行：SoulRun 来问，写明到哪里找过、大目录里有什么、它会建议什么 |

### 引擎命令

```python
soulrun(cmd="next-node", cache_dir=...)                       # 现在该做的节点
soulrun(cmd="node-commit", cache_dir=..., node="...", payload={...})
```

`next-node`、`node-commit`、`stop-decision`、`gate-answer` 是引擎自己的命令行工具。模型每一步都用前两个。简装形式（默认）交给模型的
文字里，这些工具写成经 SoulRun 运行的命令；入口路径形式里写的是引擎脚本的路径。几种写法运行的是同一份代码。在命令行里、简装形式的
一轮中，引擎的回复先完整打印，这一轮还没给过的、这一步要用的那部分引擎程序跟在后面（见[程序形式](#程序形式)）；Python 的
`soulrun(cmd=...)` 只返回回复本身。

---

## 命令行

下列命令按需选用，不要整段执行。尖括号中的内容须替换，方括号表示可选参数，不要输入括号本身。
`< msg.txt` 是 Bash 重定向语法，PowerShell 请用[消息文件示例](#第一次调用)。
宿主不能管理子代理时，准备运行需加 `--host-tool agent=false`。

```bash
soulrun                                              # 使用说明
soulrun --user-message-file msg.txt                  # 打印应当交给模型的文字；尝试迁移 msg.txt
soulrun --user-message-file msg.txt --keep-message-file   # 同上，msg.txt 留在原处
soulrun --user-message-stdin --json < msg.txt        # 改为打印一个 JSON 对象
soulrun --aiap <名字>                                 # 指定一个程序，用空消息准备这一轮
soulrun --cmd next-node --cache-dir <目录>            # --json 控制错误输出，只有 next-node 也会收到它
soulrun --program --cache-dir <目录> [--node 节点 | --field 字段]   # 这场运行绑定的业务程序（JSON）
soulrun --report <链接> --cache-dir <目录>           # 读取 engine-report: 链接对应的一页报告
soulrun --engine-node <名字> [--cache-dir <目录>]     # 按需打印简装引擎程序的某一部分
soulrun --expand <引用> --cache-dir <目录>          # 一块给人看的内容的正文，和宿主展示的一样
soulrun --user-message-file msg.txt --no-slim-program   # 入口路径形式（SoulBot 的文字）
soulrun --version                                    # SoulRun 的版本号和带着的引擎的版本号
soulrun --engine-info                                # 带的是哪一份引擎（JSON）
soulrun --verify-engine                              # 逐个文件核对带着的引擎和记下的 SHA-256
soulrun --doctor                                     # 检查代理目录，不启动运行
```

按实际运行传入路径（`--agent-dir`、`--soulrun-cache-dir`、`--aiap-dir`、`--aisp-dir`）、指定程序
（`--aiap`、`--aisp`）及程序形式（`--slim-program`、`--no-slim-program`、`--inline-program`）进行
`soulrun --doctor` 自检。默认每项一行；加 `--json` 则返回一个含 `ok` 和 `checks` 的对象。
有 `FAIL` 时返回 `1`，只有警告不算失败。

- **引擎与环境**：版本、清单、简装程序、宿主接口、模型侧 Python、时区及引擎设置（含 `CACHE_NUM`）。
- **代理目录**：程序、放错位置的包和登记脚本。自检不执行这些脚本。
- **运行目录**：写入权限、缺少 `.gitignore`、Unix 权限、未结束的运行及 Windows 路径长度限制。

写入检查会创建临时文件并尝试删除。运行目录不存在时，仅检查最近的已存在父目录，不创建缺失的目录，
也不能证明新目录可写或私有。报告可能含路径和程序名，请留在本地。

用户的话只从文件或者标准输入读，不直接写在命令行上。开头的字节顺序标记（BOM，记事本和 PowerShell 存文件时常带）会被去掉，
命令行和 Python 调用都一样：它不是用户说的话，而且引擎认不出它后面的「继续」。带字节顺序标记的 UTF-16 文件（Windows PowerShell 5.1
用 `>` 写出来的就是这种）也能读；其它不是 UTF-8 的一律拒绝（`MESSAGE_NOT_UTF8`），不去猜。这一轮有了运行以后，SoulRun
尝试把文件移到 `<运行>/_soulrun/message.<n>.txt`；迁移失败时核对原路径，文件可能留在原处或被放回。
没有运行时，命令行保留原件或尝试将它放回。

将输入文件放在新缓存根之外。默认情况下，如果首次使用目录只受消息文件阻挡，命令行会先暂时移开该文件再试。
`--keep-message-file` 禁用这一步，此时相同布局可能报 `SOULRUN_CACHE_DIR_NOT_EMPTY`。
应使用私有临时目录；若中断，除原路径和运行目录外也要检查临时目录。

**如何读完长输出**

- 普通 CLI 的 `[SOULRUN SCREEN]` 提示模型向用户转述。引擎回复后的 `[SOULRUN FOR THE HUMAN]`
  列出需展示的正文，每块每轮附带一次；超出上限的块延后提供。打印给模型不保证用户收到全文。
  使用 `--json` 或 Python 时，由宿主负责展示。
- **正文块**：用 `--expand` 展开引用。若末尾提示 `[more: …]`，按提示用相同引用和 `--offset` 继续取，
  不要把提示当成正文。此命令不接受 `--limit`。
- **执行报告**：`--report` 返回 JSON。先检查 `status` 是否为 `OK`，从偏移量 0 起按顺序拼接 `text`。
  只要 `next_offset` 不是 `null`，就把它作为下一次的 `--offset`。`complete` 表示**本次响应包含整份报告**，
  不是末页标记。读取失败时不要把已有片段当成全文。

**自由文字输入需要送达回执。** CLI 把菜单打印给模型，不等于宿主已经向人展示了当前题目。
若看到 `[REPLY REJECTED]` 和 `HUMAN_REPLY_BINDING_INVALID` 提示缺少送达回执，说明这次输入未被接收。
`entry_mode: resume` 和退出码 0 都不代表回答已生效。不要自动重交。请使用能实际展示当前菜单、在展示成功后
调用 `host.after_turn` 的宿主，再由用户回答。普通终端若没有这样的接线，输入题将保持等待。
若预览由宿主提供，且题目带版本，参见[终端示例](examples/README.md)。其中的 `minimal_host.show_bound_menu`
是示例代码，不是 SDK 入口。同一会话里有人回复也不能代替送达回执。

**如何判断命令结果**

| 退出码 | 含义 |
|---|---|
| `0` | 普通调用成功。返回帮助、待答题目或运行上下文都可能是成功，不代表流程完成。 |
| `2` | 用法错误，包括进入引擎工具前拒绝的 `--cmd` 组合。 |
| `1` | 其他错误，例如引擎不可用、`--verify-engine` 或 `--doctor` 检查未通过。 |
| `--cmd` 已执行 | 沿用工具自己的退出码；无法打印工具回复时返回 `74`。先核实已保存的结果，不要盲目重试。见[引擎](#引擎)。 |

使用 `--json` 时，SoulRun 自身错误写入标准错误。`--verify-engine` 和 `--doctor` 的报告写入标准输出，即使检查未通过也一样。

---

## 给宿主用的入口

以下是**接口速查，不是一串要依次运行的命令**。对模型回复，按[第一次调用](#第一次调用)的顺序展开引用、
确认展示，再按实际保存状态调用一次 `host.after_turn`。它已调用 `host.observe` 和 `host.finalize`；
仅分开调用后两者不会登记菜单送达。

```python
from soulrun import host

# 模型回复，不含本地帮助或运行前的提问
host.expand_refs(reply, cache_dir=ctx.cache_dir)      # 人看到的回答：正文，不是引用
host.after_turn(ctx.cache_dir, reply)                 # 展示并保存后调用
# 自行管理送达的宿主可分步调用
host.observe(cache_dir, reply)                        # 单独做 after_turn 的第二步：记下模型说了什么
host.finalize(cache_dir)                              # 单独做 after_turn 的最后一步：回答已经存好
# 人按停止、宿主重启、模型断线
host.stop(ctx.cache_dir, host_run_id)                 # 人按了停止
host.open_question(cache_dir)                         # 一场运行在模型之外等着人回答的提问；没有就是 None
host.mark_question_delivered(cache_dir)               # 宿主自己把那个提问给人看了
host.interrupted_runs(created_before=started_at)      # 被重启打断的运行
host.resume_interrupted_enabled()                     # 人的设置：重启后自动接回，还是问人（默认）
host.open_restart_question(cache_dir, instance_started_at=started_at)   # 开关关着：问人（或 SKIPPED）
host.mark_interrupted(cache_dir)                      # 开关开着：记下这一场被打断了……
host.resume_prompt(cache_dir)                         # ……以及接回这一场用的文字
host.runner_recovery(host.RecoveryRequest(...))       # 模型断线以后怎么办
# 东西在哪，以及交给模型的是什么
host.soulrun_cache_dir(agent_dir=...)                 # 代理的运行放在哪
host.cache_root(agent_dir=...)                        # 其中放编号运行的那个目录
host.latest_run(session_id, agent_dir=...)            # 一个对话最近的一场；没有就是 None
host.program_root()                                   # 包里的引擎程序目录（引擎的工具在这里）
host.engine("lib.stop_flow")                          # 任意一个引擎模块，给已经按名字调用它的宿主用
host.system_prompt("slim")                            # 某种形式的开场指令，不用先调用
host.project_slim_policy(text, cache_dir=..., entry_mode=...)     # 简装一轮的固定指令，用来比较两轮
host.program_view(ctx.cache_dir)                      # soulrun --program 打印的内容（node=、field= 同命令行）
host.aisp_user_message(ctx, served)                  # 由宿主逐节点驱动时读取本节点原生 AISP 用户附件
host.execution_report(link, cache_dir=ctx.cache_dir)  # engine-report: 链接后面的完整执行报告
# 子代理（见下）
host.dispatches_nodes(index)                          # 这一场是不是把节点派给子代理？
host.observe_agent_start(cache_dir, sha256, ...)      # 宿主看到了什么：一个子代理开始了
```

逐节点驱动的宿主可调用 `host.aisp_user_message(ctx, served)`，将原作者指令和合同读为一条 `user` 角色 JSON 消息。`served` 必须来自本 SDK 运行的当前原生节点。将返回对象的 `text` 和当前用户请求一起传递，并在发件前重新读回。SDK 只读复核当前节点、合同和资源，普通节点返回 `None`。由宿主私下持有此接口，独立绑定真实提供方会话和工具权限。

以前把引擎放在每个代理目录里的宿主：凡是用「代理的引擎文件夹」指运行的地方，换成 `soulrun_cache_dir(...)`；指引擎的工具的地方，
换成 `program_root()`。这些入口都不新建放运行的目录：问一个从没跑过的代理，什么都不会留下；第一次 `soulrun(...)` 运行时才建它。
SoulBot 怎样接 SoulRun，以及宿主必须守的几条（一个进程只用一份引擎、找运行只问 SoulRun、旧引擎和另一个 SoulRun 构建留下的运行怎么处理）见 [docs/guide/02-soulbot-integration.md](docs/guide/02-soulbot-integration.md)。
执行报告块的末尾是一个指向完整报告的 `engine-report:<运行>/<节点>@<次>/<sha256>` 链接：SoulBot 的网页能打开它，其他宿主用
`host.execution_report(link, …)` 或 `soulrun --report <链接>` 打开——核对方式和 SoulBot 一样（属于这场运行、指纹对得上），长的分页。
有自己的开场指令的宿主在那里改放 `ctx.system_prompt`，这样开场指令总和这一轮的程序形式一致（SoulBot 的代理模板就是这样做的；
使用说明和 SoulRun 在新建运行之前问人的那一轮，`ctx.system_prompt` 是 `None`，模板就留着自己只回文字的开场指令）。

**宿主重启以后**由人的设置决定（`host.resume_interrupted_enabled()`，读 `SOULBOT_RESUME_INTERRUPTED_RUNS`；不设就是停下问人）。
对 `interrupted_runs(created_before=…)` 里每一场没被停过的（`row["stopped"]` 为假）：开关关着时，调 `open_restart_question(...)`；
结果是 OPENED 时，在那一场的对话里把 `open_question(cache_dir)["text"]` 给人看，再调 `mark_question_delivered(cache_dir)`——
人的回答之后作为普通消息进来。引擎自己的停门刚写下、还没写进索引就中断的那一场，返回 SKIPPED，不用给人看什么：人下一句话进来时接着
这一场，先给人看那道门（不是人说的那一轮，SoulRun 像停在门上时一样拒绝，报 `HUMAN_REPLY_REQUIRED`）。开关开着时，`mark_interrupted(cache_dir)`，再把
`resume_prompt(cache_dir)` 经 `soulrun(..., session_id=<那一场的>, origin_type="engine_recovery", human_turn=False)` 送进去。被停过的那一场交给人；
它的提问 `row["question"]` 从没送到过时，再给人看一次。接回的文字只在那一场自己的对话里有效。

**人按停止**：`host.stop(ctx.cache_dir, host_run_id)`，同时结束正在进行的这一轮模型。人下一句话照常经 `soulrun(...)` 进来；
引擎和模型商量出要问人什么，把问题给人看的那一轮回答和其它轮一样处理。

**模型断线**：`host.runner_recovery(request)`，`phase="plan"`，得到引擎的决定（各个阶段见 `host.RECOVERY_PHASES`）。`resume`：
等 `delay_seconds` 秒，发 `phase="start"`，把决定里的 `prompt` 交给模型，这一轮结束后发 `phase="complete"`（被取消时发
`phase="cancel"`）。`ask`：把 `public_text`（展开后）给人看，发 `phase="delivered"`。`wait` / `hold`：有 `public_text` 就给人看，
过 `next_probe_seconds` 秒再试。`stop`：放弃，有 `public_text` 就给人看。`completed`：这一场已经跑完了。

**一场运行的几轮共用一个模型会话。** 这样做的宿主（SoulBot 的发送层就是）用
`host.project_slim_policy(text, cache_dir=..., entry_mode=...)` 比较简装一轮的固定指令；`text` 是宿主交给模型的整段文字，
`ctx.text` 也在里面（只给 `ctx.system_prompt` 时里面没有那段程序，交回 `None`；按位置传：参数名是 `system_prompt`）。它先重建并核对这个包生成的那段程序，再交回
`policy_text`（把那段程序换成一个记号以后的指令）、`source_digest` 和原封不动的那段程序（`runtime_fragment`）；核对不了的一律交回
`None`。`policy_text` 只用来比较，绝不拿来代替原文发给模型。它不授权任何事：能不能沿用这个模型会话，仍取决于宿主自身受保护的检查。本轮默认不信任报告来源，`host.parent_policy_ref` 返回 `None`；普通报告不认证父会话或子代理身份。

**子代理**（宿主报告只作诊断）。节点式的运行（`host.dispatches_nodes(index)`）把节点派给子代理。宿主可以报告它看到的工具事件，
但本轮没有任何报告来源获准证明原子代理身份。出现同步的 Agent/Task 调用，或接回某个子代理的 SendMessage 时：
`observe_agent_start`（带它的 prompt 的 SHA-256；回答里给出票号）。这个调用结束时：`observe_agent_return`（完成或失败）；
引擎只记返回事实，不写业务门菜单或算作给人看过。不管什么宿主，主对话在展示交回的引用之前先取一次下一步，SoulRun 在那一步写菜单、
把门交给主对话；返回时另行封存的已接受块证明不发布菜单，也不登记门的送达。
接回的子代理，SDK 自己的任务事件：`observe_agent_task_event`；SendMessage 失败：`observe_resume_failure`。子代理发出的工具调用
（SDK 挂在它的父调用下面报）：待执行时 `observe_tool_request`，结束时 `observe_tool_result`（`resolve_tool_parent` 认出接回的
子代理原来的父调用）。两个只读的查询：`resumed_agent_start`、`parent_policy_ref`。每个入口都原样转给它的说明里写的那个引擎函数，
`soulrun --doctor` 和 `tools/upgrade_engine.py` 会核对这些函数。看不到工具调用的宿主（只用命令行）报告不了：派出去的节点里
过门或交回后，所有宿主都按无法证明原子代理身份处理，必须由人明确授权一个新代理，不冒称原代理续跑。
第一次未展示的业务门把业务选择和换人授权写在同一选项上；暂停查证不消耗业务答复，业务拒绝仍走原路由。
只有 `execute` 选项附带新代理授权；`cancel`、`terminate` 保留原种类和标签，不授权换人、不发新票。
「不导出但继续完成报告」仍可能是执行选项；范围以真实展示的题面和接受的人答为准，不能只凭某个词判断。
普通门已答、事后失联、旧题面没有换人说明或授权不清楚时，另行询问。先封旧单，接受人答后才发新单。
封权不证明旧进程退出；结果不明的外部操作先核对，不重做。不同有效检查点的换人单独计数，同一进度的重复失败仍受原两次限制。
报告本身不授予换人或续跑权限；受保护宿主事件及运行记录写域的资格另行审查，本轮没有恢复资格的开关。

**须由宿主显式启用的 SDK 能力。** 受信宿主可为受支持的本机图显式调用 `host.bind_bounded_map`。
它不是通用并行调度器，也不是命令行开关。Windows CPython 虚拟环境下直接启动工作进程并保留虚拟环境。
回执不匹配仍无法通过校验；结果不明时不能当成一次全新操作重试。
适用范围见[宿主接口说明](GUIDE.md#116-显式绑定原生等待和受信本机-map)。

---

## 引擎

引擎放在 `src/soulrun/soulrun_aiap`：它运行要用的文件，每个文件的 SHA-256 都记在清单上。

```bash
python tools/sync_engine.py --check                                                    # 证明没有走样
python tools/upgrade_engine.py --from <引擎目录> --engine-version <X.Y.Z> --dry-run      # 只看换进新引擎会改什么
python tools/upgrade_engine.py --from <引擎目录> --engine-version <X.Y.Z>                # 换进来
python tools/upgrade_engine.py --restore .engine_backups/<保留的那份>                     # 换回去
```

`upgrade_engine.py` 逐字节复制新引擎运行要用的文件，核对它的身份、版本、许可和契约指纹；引擎里的东西一概不改写。替换任何东西之前，
它先核对：简装程序能由新引擎生成、新引擎照 SoulRun 的调法接得住每个调用、点名一个程序能建出一场运行（不接模型），以及找得到
SoulBot 的代理模板、而且它还带着这些文字时，固定文字一致；其中任何一项不通过，什么都不改。之后把被换掉的引擎留底在 `.engine_backups/`，整份复制进新引擎，
写清单，重新生成简装程序。版本号不变而内容变了，要显式加 `--same-version`。`--restore` 先核对留底的归档、以及 SoulRun 能不能用它，
再放回去；当前 SDK 无法调用的旧引擎会被拒绝，需另行恢复原 SDK 环境，工具不代装。`--legacy-clean` 选用给引擎较早的开发树用的旧清理工具（它会改写文字，
并把版本号写进引擎）；它拒绝 SoulRun 自己的引擎，这份引擎不用它。SoulRun 自己的版本号不会被动到，这里没有哪条命令会发布安装包。

- `src/soulrun/engine_manifest.json` 记着引擎的版本和每个文件的 SHA-256；`soulrun --verify-engine` 拿装好的副本和它核对。
- SoulRun 的版本号只担保 SoulRun 自己的部分（[GOVERNANCE.md](GOVERNANCE.md#versioning)）。引擎内部细节可能随构建变化，不在这个担保里：
  `ctx.data`、`host.engine()` 拿到的模块、宿主入口交回的字典里引擎放的内容、引擎自己的错误代码、一场运行里的文件。第二步形式也
  不在里面；简装形式自己那几段文字的措辞会随引擎配合改进，也不在里面。换了引擎一定记进 CHANGELOG。
- 导入规范引擎时保留原始运行文件和其中的功能选择器。即使版本号相同，也用安装清单确认准确构建。
- 没做完的运行必须由开启它的准确构建接续，光引擎版本号相同不够。SDK 构建记录或原生构建标记缺失、不匹配时，当前构建既不接续也不结束旧运行。
  人的回合得到 `ctx.doubt["code"] == "ENGINE_BUILD_MISMATCH"`，其中 `endable` 为 `False`：可换一个对话发新请求，或先保留原场。
  非人回合（`human_turn=False`）直接报同名错误。要接续或结束旧运行，回到开启它时的完整环境；不要用当前构建的引擎工具操作旧运行。
- SoulRun 命令行打印不出引擎的回复（读的一方关了管道）时，退出码 74，在标准错误写一行说明，并记进
  `<soulrun_cache_dir>/.soulrun/undelivered/<运行>.jsonl`；引擎自己的回复已留在这场运行里。
- 每一轮开始前给模型看的那几段固定文字和 SoulBot 的开场指令，是 `tools/port_agent_text.py` 从 SoulBot 的代理模板里取出来、写进
  `src/soulrun/_agent_text.py` 的，那里记着这份模板的 SHA-256；`[EXECUTION CONTEXT]` 段由 SoulRun 自己的代码（`_blocks.py`）逐行照样
  拼出。入口路径形式下 SoulRun 交出的文字和那份模板交给模型的一样，只有中断后请人确认、取消这两种轮次不同：它们不运行任何东西，
  给模板的只回文字断言，不给入口段和执行断言。简装形式保留其中的上下文段和中断提醒段，其余换成自己的入口段、断言段和开场指令。
  SoulBot 的代理模板现在把每一轮都交给 SoulRun，不再带这些文字，所以它们按最后一次生成的样子留在 SoulRun 里。
- `src/soulrun/engine_node.aisop.json` 是按引擎节点排好的引擎程序：仍是 AISOP 格式，每一段文字都从引擎的 `main.aisop.json`
  逐字拷贝；其中的 `soulrun_delivery` 写明哪一部分跟哪个引擎节点交，以及其余部分为什么不交。它由 `tools/build_engine_node.py` 生成，
  不手改（`--check` 证明它是最新的、完整的、逐字的，而且没有哪一部分提到交到那时模型还没拿到的文字）。

引擎不在这个仓库里手改：改动都经 `tools/upgrade_engine.py` 换进来。

---

## 程序形式

引擎程序怎样到模型手里。`ctx.program_form` 写明这一轮用的是哪种；`text_only` 的轮次没有（`None`）。`ctx.system_prompt` 是和它配套的开场
指令：宿主把它放在原来放自己开场指令的地方。

- **简装形式（默认）。** 设计原则：用了 SoulRun，模型自己不读任何文件，而且只拿到眼前这一步要用的内容。`ctx.text` 里带着用
  `engine_node.aisop.json` 组装的简装引擎程序的开头——引擎原文，用户的话放在 `user_input`——外加一段入口文字，告诉模型其余的事都经
  SoulRun 做：每个引擎工具写成
  `"<python>" "<soulrun>/_launch.py" --cmd next-node|node-commit|...`（运行 SoulRun 的那个解释器和这个包的启动文件，都写完整路径，所以
  不管模型的 shell 自己的 `python` 是哪个，都能找到这个 SoulRun），业务程序写成 `... --program --cache-dir <运行目录>`（主图、节点名单、
  程序的 system_prompt、output_mode、tools 和 params，其余较长的字段给出大小和指纹；`--node` 取一个节点的 function；`--field` 取任意
  一个字段的全文）。引擎回复里 `program_contracts` 点名的程序约定（比如共同约束）用引擎自己的读法
  `... --cmd next-node --read-program-contract <ref>` 取；SoulRun 按引擎的写法计字段，所以同一条规则两边报的大小和指纹一样。模型从不打开
  程序文件。入口段、断言段、开场指令、SoulRun 附在引擎回复后面的那几行，以及命令行上的屏幕规则，都是 SoulRun 自己的措辞。
- **按引擎节点交。** 每一轮开头只交 `entry` 这一组：引擎的身份、`output_mode`、`hsaw_first_law`、`system_prompt`、节点执行约定和提交约定
  （从第一条引擎回复起就要用）以及 `Start` 函数，约占主程序的五分之二；接回一场运行的轮次再加 `params` 和 `bootstrap_recovery`。其余各组跟着
  第一条需要它的引擎回复交，每轮每组一次：SoulRun 的命令行先完整打印回复，再打印 `[SOULRUN ENGINE NODE: <组名>]` 和那一部分（一段短的
  AISOP）。Router.match 带来 `RouterMatch`；Router.cache-setup 带来 `CacheSetup` 和 `NodeLoop`；业务节点带来 `NodeLoop`；派发带来派发范围约定；
  Engine.execute-report 带来 `Report`；Engine.final-answer 带来 `Final` 和终答交付约定；运行失败带来 `ErrorReport`。打印的内容守引擎自己的
  上限（29,000 字节；超过的输出，模型的命令行工具会存进文件）：附上会超限的部分不打印，只打印一行，写明是哪几组，并要模型做这一步之前
  先运行取它的 `soulrun --engine-node` 命令。始终不交的：引擎的
  `tools` 和 `json_schema`（每个引擎工具自己的回复写明它要什么）、指向四份约定的指针（每轮第一条引擎回复里已有全文），以及说明性字段。
  这一轮给过什么记在 `<soulrun_cache_dir>/.soulrun/delivered/<运行>.json`，同时记下是哪一轮：`turn_id`（引擎的，就是场号，和 `ctx.turn_id`
  一样，一场里每一轮都相同）、`host_turn_id`（宿主的）、`turn`（这一场的第几轮，怎么数见上面 `.soulrun/turns/<N>.json` 那一行）；新的一轮重新开始记，因为新的一轮可能是新的模型会话。
  `soulrun --engine-node <组、段或函数的名字> [--cache-dir <运行目录>]` 可以按需打印任何一部分。
- **真实运行。** 记录中的R115运行头已有有限的Claude、Codex CLI/SDK及隔离SoulBot证据；报告宿主限制、继承用例及未测路径仍显名保留。
  修改文档不等于重跑这些场景，也不认证所有宿主（见[已验证测试基线](#已验证测试基线)）。
- **带中断提醒的轮次**（人按停止以后的判断、接回、停止后作为新任务）也用简装形式：提醒先做，入口段和断言都这样写——停止以后的判断
  第一步是 `stop_decision`，其余是 `next_node`，提醒要求先打出的文字放在它前面——提醒或引擎回复里点名的引擎工具也一律经 SoulRun
  调用。只回文字的轮次（中断后请人确认、取消、提问）给上下文段、提醒段和只回文字的断言，不给会叫模型去读 `main.aisop.json` 的入口段。
- **退回。** 遇到下面几种情况，这一轮改用入口路径形式，并在 `ctx.slim_fallback` 里写明原因：简装程序做不出来（没有 `engine_node.aisop.json`，或者它是由别的引擎生成的）——
  `SLIM_PROGRAM_UNAVAILABLE`；或者这一场、或者这段对话的上一场在简装形式下出了问题——`EARLIER_SLIM_PROBLEM`：模型已经轮到过、下一轮
  来时运行还停在 Router.match、一个节点都没提交，或者在引擎节点上失败。这样的问题记进这场运行的记录，这段对话之后都用入口路径形式；
  别的对话照旧用简装形式。命令行上装不下的一轮按入口路径形式打印（`--json` 写明 `TOO_LONG_FOR_COMMAND_LINE`）。
- **入口路径形式。** `slim_program=False`、`SOULRUN_SLIM_PROGRAM=false` 或 `--no-slim-program`：SoulBot 改用 SoulRun 之前代理模板交给模型的
  文字（见[引擎](#引擎)）——模型自己去读 `main.aisop.json`——`ctx.system_prompt` 是当时配套的那段开场指令。只回文字的轮次在这里也是
  上下文段、提醒段和只回文字的断言：模板给中断后请人确认、取消也加上了入口段和「先读入口」的断言，可它们的提醒写着什么都不运行。
- **第二步形式（试验性）。** `inline_program=True`（或者 `SOULRUN_INLINE_PROGRAM=true`）会多交回一份主程序，用户的话作为数据、最后放进
  引擎原封不动的文字里的 `user_input` 位置；开了它就不用简装形式。在命令行里，输出不超过引擎自己的上限（29,000 字节）：整份装不下时
  不打印主程序，用一个记号写明全文在哪个文件里。它还没有用真实的运行验收过。

---

## 项目结构

```text
SoulRun/
├── src/soulrun/
│   ├── __init__.py              # 可以直接调用的包，以及版本号
│   ├── __main__.py              # python -m soulrun
│   ├── _api.py                  # 那一个调用
│   ├── _select.py               # agent_dir、aiap_dir、aisp_dir、soulrun_cache_dir、候选
│   ├── _adapter.py              # 一次调用期间把候选交给引擎
│   ├── _blocks.py               # 引擎这一轮之前交给模型的文字
│   ├── _agent_text.py           # 从 SoulBot 代理模板生成（不手改）
│   ├── _slim.py                 # 简装引擎程序，按引擎节点交
│   ├── _policy.py               # host.project_slim_policy：核对过的简装一轮固定指令
│   ├── _program.py              # soulrun --program：把一场运行的业务程序交给模型
│   ├── _report.py               # soulrun --report：链接后面的完整执行报告
│   ├── _launch.py               # 简装文字里写的那条命令（这个解释器、这个包）
│   ├── _records.py              # SoulRun 放在运行数据旁边的记录
│   ├── _filelock.py             # 跨进程，一次只准备一场
│   ├── _cmd.py                  # 引擎命令
│   ├── _screen.py               # 命令行上没有宿主：给人看的块
│   ├── _message_file.py         # 尽力迁移消息文件
│   ├── _render.py               # 命令行打印的文字，守上限
│   ├── _engine.py               # 带着的引擎：在哪、版本、核对
│   ├── _doctor.py               # soulrun --doctor
│   ├── errors.py                # SoulRunError、UsageError、EngineUnavailable
│   ├── host.py                  # 给宿主用的入口
│   ├── cli.py                   # soulrun 命令
│   ├── guide.txt                # 使用说明（模型会话也会读）
│   ├── py.typed                 # 包带类型标注
│   ├── engine_manifest.json     # 引擎版本、来源、每个文件的 SHA-256
│   ├── engine_node.aisop.json   # 生成的：按节点排好的引擎程序
│   └── soulrun_aiap/            # SoulRun 的引擎：只有运行要用的文件
├── tests/                       # SoulRun 自己的测试（不调用模型）
├── tools/                       # 引擎清理、同步和换新、生成器、安装包和文档检查
├── examples/                    # 最小宿主，以及 SoulACP「程序门」
├── docs/                        # 文档地图和开发指南
└── pyproject.toml
```

---

## 测试

```bash
python -m pip install -e ".[dev]"                             # 测试工具
python tools/sync_engine.py --check                           # 引擎和清单一致
python tools/sync_engine.py --check-release                  # 只读核对引擎记下的来源形式和包内容
python src/soulrun/soulrun_aiap/tools/aiap_conformance_check.py src/soulrun/soulrun_aiap   # 引擎自己的 AIAP 符合性检查
python tools/build_engine_node.py --check                     # 简装程序和引擎一致
python -m ruff check src tests tools examples                 # 代码检查
python tools/check_docs.py                                    # 文档：链接、锚点、代码块、本机路径、页脚
python -m pytest -rs                                          # SoulRun 自己的测试（-rs：列出跳过的测试和原因）
```

安装态测试用新环境，只安装本次 wheel 及其测试工具，不使用可编辑安装。`SOULRUN_TEST_INSTALLED=1` 的设置见
[Bash](CONTRIBUTING_CN.md) 与 [PowerShell](INSTALL.md) 示例。Windows CI 给 pytest 加
`-n 3 --dist=load --maxschedchunk=4`，Ubuntu 串行执行。

没有任何测试会调用模型。需要模型的地方，由测试向引擎提交模型会提交的那种内容。

### 已验证测试基线

#### SoulRun 1.0.4 本地验收范围

以下结果对应 SDK `1.0.4` 和内核 `1.0.4` 的特定构建。
请将 `python -m soulrun --engine-info` 输出的 `installed_digest_now` 与下方摘要比对。

当前安装内核资源：123 份。摘要：`75bb70e7318d9be835f54d44c724ae0f134ea113cdd262b23fea482489388905`。

**本次 README 修订前、截至 2026-12-16 的 1.0.4 验收记录**（相同内核摘要，不等于本次文档、制品或正式发布提交的验收）：

| 范围 | 通过 | 失败 | 跳过 |
|---|---:|---:|---:|
| Windows 共享引擎，按测试编号累计 | 8,668 | 0 | 9 |
| Windows 本机，Python 3.12.11，SDK 源码 | 2,311 | 0 | 2 |
| Windows 本机，Python 3.12.11，安装后的 wheel | 2,308 | 0 | 5 |
| 预览 CI，Windows，每组 | 2,307 | 0 | 6 |
| 预览 CI，Ubuntu，每组 | 2,271 | 0 | 42 |

- **引擎。** 此前全量加测试根迁移后的定向复验，不是一次全量。Windows 上 8 项链接和 1 项 POSIX 未验；另有 45 项外置检查不计入表中。
- **本机 SDK。** 两组各含 2,313 项，均跳过 POSIX 权限和宿主模板文字对照。安装态还跳过 1 项需要源码副本和 2 项需要相邻宿主的检查。
- **预览 CI。** 两个平台各跑 Python 3.11–3.15 源码和 3.12 打包安装，共 12 项作业通过。每组跳过 3 项相邻宿主检查，
  以及 1 项需要制品或源码副本的检查。Windows 另跳过长临时路径和 POSIX 权限 2 项；Ubuntu 另跳过 38 项 Windows 专属检查。
  同一编号在不同环境或 Map 专项重复执行，不累计为新增覆盖。

发布核验另有两项要求：核对**准确发布提交的远端 CI**，并通过 [TestPyPI 制品核验](INSTALL.md#八testpypi-验证)。
上述记录不证明 Python 3.16、macOS、E4 集成或生产宿主已验收。

<details>
<summary>历史验收：早期 1.0.4 构建和 1.0.3 至 1.0.0</summary>

**此前的本地验收（内核 `ca891a3c312b…`）。** 下表不含后续文字输入和确认修复，不能作为当前构建的验收结果。数字按每组列出通过数 / 跳过数，各组均无失败或错误。

| 范围 | Windows | WSL 中的 Ubuntu |
| --- | --- | --- |
| 共享引擎，Python 3.12 | 8,665 / 9 | 8,658 / 16 |
| 包装，Python 3.11–3.15 源码及 3.12 wheel 安装态 | 2,212 / 23 | 2,175 / 60 |

本地 12 组包装任务均通过。跳过项随平台和安装方式而异，包括公开测试集不含的 18 项本地集成测试，
以及需要相邻 SoulBot 源码的 3 项对照。以上结果不代表最终公开文件、远端 CI、TestPyPI、Python 3.16、
macOS 或生产环境已通过验收。

#### 此前的验收：SoulRun 1.0.3

下表仅对应 SDK 1.0.3 和此前的内核（`d340f8d0e819…`），包括
[Windows 虚拟环境 Map 修正](CHANGELOG.md#103---released-2026-12-12)，不能作为 1.0.4 的验收结果。

**本地验收，2026-12-12。** 两次快照使用同一内核。数字按每组列出，不相加。
第二次在修改 README 后重新构建。两次均不覆盖后续文档修改。

| 快照及范围 | Windows | WSL 中的 Ubuntu |
| --- | --- | --- |
| 首次：Python 3.11–3.15 源码及 3.12 wheel 安装态 | 1980 项通过 / 5 项跳过 | 1943 项通过 / 42 项跳过 |
| 重建 wheel：Python 3.12 | 基础解释器和 venv 启动器各 1980 项通过 / 5 项跳过 | 1943 项通过 / 42 项跳过 |
| 重建 wheel：Python 3.16.0a2，仅定向 | 42 项通过 | 42 项通过 |

这些组均无失败。跳过取决于平台、是否有独立宿主仓库和安装方式。首次快照另在 Windows 的
Python 3.11、3.13、3.14、3.15、3.16.0a2 虚拟环境中验证 Map，每组 39 项全部通过。
预发行版不在 CI 矩阵中。这些结果不证明远端 CI 已覆盖后续提交，也不代表包索引已发布或生产已验收。

早期 106 和 124 份资源的验收不适用于当前构建。SoulRun 识别并拒绝 E3 独占新建请求，不携带其可执行绑定或提供器。私有 E3 运行保留在原构建。此构建支持原生具名子图完成回传，以及由受信宿主显式提供的子图输入。宿主可为一次原生节点访问
交付选定的输入，提供方会话、工具权限和人工决定仍由宿主控制。

运行 `soulrun --version` 核对两个版本，运行 `soulrun --verify-engine` 校验安装后的资源字节。同一个版本号不足以
识别构建。升级边界见 [1.0.2 变更](CHANGELOG.md#102---released-2026-12-12)。下表每行对应当时的独立快照，
结果不可相加，也不能当作后来源码、制品或部署的验收结果。

<a id="soulrun-102-本地验收范围"></a>

**早期快照（截至 SDK 1.0.2）**

| 证据 | 适用范围 |
| --- | --- |
| 159：本地 CI | 两个平台各跑 Python 3.11–3.15 源码和 Python 3.12 wheel 安装态。Windows 每组 1858 项通过 / 5 项跳过，Ubuntu 每组 1821 项通过 / 42 项跳过。跳过包括平台、外部宿主和安装方式的条件限制。 |
| 160：隔离宿主兼容性 | Windows、Ubuntu 的 Python 3.12 和 3.16.0a2 安装态跨仓子集，每组 119 项通过 / 1 项跳过。预发行版只做兼容性补测，不属于 CI 矩阵，也不代表完整工具链通过。 |
| 146：早期发行矩阵 | Windows、Ubuntu 的 Python 3.11–3.15 源码测试和 Python 3.12 wheel 安装态测试。该构建 Windows 每组 1811 项通过 / 5 项跳过，Ubuntu 每组 1774 项通过 / 42 项跳过。 |
| 153：文档及 CLI、SDK | Windows、Ubuntu 各 216 项通过，无失败或跳过；两端均重建制品并冷安装。 |
| 154：仓库隐私及制品 | Windows、Ubuntu 各 183 项通过，无失败或跳过；两端均重建制品并冷安装。结果只对应当时输入，不代表后来制品的摘要。 |
| 此处不作证明 | 准确发布提交的远端 CI、TestPyPI 验证、SoulBot 生产资格及 macOS。E4 集成未纳入本次验收。 |

#### SoulRun 1.0.1 本地验收范围

以下保留较早本地候选的记录。2026 年 12 月 7 日，本地源码纳入规范引擎 `1.1.0-rc.8`，含 105 份资源，清单摘要为
`65bce6db27a81249d42bc1de4adee8cbc3a5f339806dd1a0a52f364fcc2524f7`。官方导入器验证了运行时调用并保留旧引擎供回退。
由宿主持有的限时确认可以只读复核本轮终态失败的候选路由。
精确的原生 AISP v1 入口保留作者合同供当前用户消息使用。继续执行前，引擎复核选中路由所绑定的只读资源字节。

下文的早期 B 范围候选内置引擎 1.0.0，覆盖文档、诊断和元数据。Windows 受限令牌下的默认运行目录 S1 问题仍待解决，
私有目录创建继续不回退到继承父 ACL。

发行工具另收紧邮箱后缀绕过及本机`.ssh`/`.aws`认证目录的拒绝规则，保留中性公开示例可审；不改变运行行为或依赖。
这些工具变化需要自己的检查，不能沿用下表旧数字证明已验。

下表是11月12日冻结1.0.1候选在**本次发布摘要校准之前**的结果。本次校准不改变运行时执行源码及97份规范资源。每行测试均0失败/错误；
原跳过仍为跳过，不算通过。

| 范围 | 环境 | 通过 / 跳过 / 总数 |
|---|---|---|
| 源码包装套件 | Windows，Python3.11–3.15各自独立运行 | 1022 / 5 / 1027 |
| 源码包装套件 | Ubuntu，Python3.11–3.15各自独立运行 | 1023 / 4 / 1027 |
| 全新安装wheel | Windows，Python3.12.9 | 1021 / 6 / 1027 |
| 全新安装wheel | Ubuntu，Python3.12.3 | 1022 / 5 / 1027 |
| 共享Engine完整选择 | Windows，Python3.12.9 | 8621 / 9 / 8630 |
| 一次本机用户级CLI/SDK更新 | Windows，Python3.12.9；仅受影响测试 | 91 / 1 / 92 |

- **跳过：** 包装各组保留相应的无构建产物、无并排SoulBot源码、POSIX专用及只从源码复制的适用性项。Windows Engine的9跳为8项缺少symlink
  创建权限及1项POSIX路径语义；用户更新的1跳是POSIX权限。另做归档检查、安装副本干净/损坏/还原检查，不把跳过的原ID补算为通过。
- **继承：** Ubuntu Engine按先前准确运行资源及依赖/QA组合条件继承，不是新跑一场全量；之后新增的4项QA布局测试只在Windows实跑。
  五版本包装各自执行同一选择，不累加为更多独立功能。
- **本地门闸：** 双平台、五解释器共70项记录检查通过，既有conformance警告C-06/C-09保留；本地检查不是远端CI，也不代表零警告。
- **本次未验：** 没有S1默认目录修后运行、新模型验收、Creator长流程、浏览器子代理交接、Telegram或macOS结果。Codex会报告宿主的受限资格单列。
  本机用户安装不等于生产宿主更新，也不认证全部宿主。
- **发布：** 配置的12项远端CI仍须取得准确1.0.1发布提交的结果；这里不证明TestPyPI/PyPI已发布。旧制品和已安装包不含本次新文字，
  最终发布输入须重新核验制品；这次只改文档，不表示重跑过完整矩阵或模型场。见[1.0.1变更](CHANGELOG.md#101---2026-11-12)。

#### 更早的1.0.0证据

以下带日期原文保留为历史，不代表当前安装或远端CI状态。

历史精简及宿主中立使用说明修正后，当时记录的 97 份资源的源码清单摘要为
`9e618ba59d3238058305a41778af6b1b03000107b0343633eb044cee0ad15d3b`。
执行源码与治理字段不变，独立调用说明也已改准。

**11月11日对这个摘要的本地验收，发生在发行检查器刷新之前：**

| 范围 | 环境 | 结果 |
|---|---|---|
| 共享Engine完整选择 | Windows 3.12.9 | 8613 passed，9 skipped；总8622，0失败/错误 |
| 共享Engine完整选择 | Ubuntu 3.12.3 | 8606 passed，16 skipped；总8622，0失败/错误 |
| SoulRun源码包装 | Windows 3.12.9 | 912 passed，3 skipped；总915，0失败/错误 |
| SoulRun源码包装 | Ubuntu 3.11.18、3.12.3、3.13.18、3.14.10、3.15.2分别独立运行 | 每组911 passed，4 skipped；各总915，0失败/错误 |
| 全新安装wheel | Ubuntu 3.12.3 | 911 passed，4 skipped；总915，0失败/错误 |

随后QA进程竞态窄修在双平台各验17项守卫。当前8626个Engine编号由完整运行中8609个未变编号加这17项组合，
**不宣称8626项曾单场全量跑完**。25项平台skip分别在另一平台通过，但不把原全量改成零skip，
也不证明缺少权限的Windows原生symlink已经通过。
上述Python3.15结果是本地兼容证据，不是远端CI结果或支持政策变更。Windows SDK3.11–3.15与冷安装按之前准确正文继承，不是重新实跑。

另有一次本机用户site CLI/SDK更新，124份正文已核，但不表示生产宿主也更新。
当前发行检查器修订及其制品须单独保留维护者回执；带日期制品SHA、继承、观察和本地/远端CI区别见
[验证范围](docs/verification-1.0.0.md)。

这份历史记录形成时，[CI 矩阵](.github/workflows/ci.yml)刚在 Windows 和 Ubuntu 上加入 Python 3.15，
当时这些任务尚未运行。当前情况见[本地验收范围](#soulrun-104-本地验收范围)。
旧构建表保留在[验证历史归档](docs/verification-1.0.0.md#readme-history-archive)。

</details>

---

## 安装选项

下面这些是给要改 SoulRun 本身的人用的；其他人从 PyPI 或 GitHub 安装（见[安装](#安装)）。

```bash
python -m pip install -e ".[dev]"           # 可编辑安装，含测试工具
python -m pip install -e ".[dev,release]"   # 同时安装构建与发布工具
python -m build --outdir release-dist       # 每次构建都用新的空目录
```

按文件名检查 wheel 和源码包，分别记录大小和 SHA-256。在另一个干净环境中验收 wheel，不使用可编辑安装的环境。
详见[构建与产物验证](INSTALL.md#七构建与产物验证)。

---

## 隐私与本机文件

- **分享诊断前先脱敏。** `--engine-info` 含安装路径，`--json` 可能含运行路径、会话标识和请求正文。
  只保留排查所需的版本、错误码和合成示例。不要把原始输出当成匿名日志。
- 运行记录可能包含用户消息、人答、工具输出及业务结果。SoulRun 不加密这些内容；摘要用于检查内容变化，不用于隐藏内容或认证作者。
- 运行数据、宿主日志、服务商配置和凭据应放在源码及发布目录之外。原始 JUnit 报告、会话导出及数据库也应放在仓外私有目录。
  ignore 覆盖常见本机材料、保留 `.env.example` 模板；它不会撤下已经跟踪的文件、
  擦除历史、修改ACL，也不能证明目录私有。共享前必须核对准确文件。
- 敏感用户文字用标准输入或私有消息文件，不放在命令参数或终端历史字面值里。尝试迁移后应核对原路径。
  迁移或删除消息文件不等于安全擦除，运行记录及宿主、服务商仍可能留副本。
- SoulRun 本身不调用模型或上传记录；宿主、服务商、业务程序及其工具各有网络、日志和保留政策。宿主要如实传递 `human_turn` 及能力标记；
  一个标记或普通报告不是经过认证的身份证明。
- 不要在 issue 中粘贴凭据或原始私有运行记录。请用合成数据复现，遵循 [SECURITY.md](SECURITY.md) 的披露流程。忽略规则或一次样本扫描不能保证未来的输入都适合公开。

## 已知限制

- **旧运行兼容性。** 即使宿主能展示旧版 v6 引擎的运行记录，SoulRun 也不保证能读取或接续这些记录。见[历史验收归档](docs/verification-1.0.0.md)。
- **拦截边界。** 在合格宿主下，门会拒绝缺少已接受的人的回答、权限、票据或证据的受管操作。这不是操作系统的沙箱，也挡不住任意命令行
  或不可信的宿主去调用无关的工具。文件摘要核对的是记下的内容，不是独立可信的签名。引擎不核对的 `ASSERT` 不算机器证明过。
- **宿主报告不能证明是原来的子代理。** 即使宿主通过 `soulrun.host` 记录了完整过程，这些报告也只用于诊断（见[宿主接口](#给宿主用的入口)）。
  继续已记录的未完成工作要由人明确授权新代理，不靠报告放行；先封旧单，但不证明旧进程退出。
  恢复原子代理续跑要另审受保护的事件来源和机器状态写域。录制或合成事件只验证规则，不证明真实宿主资格。
- **子代理交回不等于菜单送达。** SoulBot、SDK 宿主和使用 `--host-tool agent=true` 的命令行都要由主对话
  [取得并展示当前题目](#人看到的是什么)。只转发子代理的引用，可能导致用户不得不重新回答。
  只有题面明确合并业务选择与新代理授权时，才能用一次选择同时授权两件事；旧题面未说明换人或答后才失联，必须另问。
- **指定的程序和请求对不上时**不会硬跑：在 Router.match 这一步，请求可以走 `no_match`，直接回答，不先开门问人；回答开头有一句话说明指定的或扫描到的程序里没有
  匹配的。**人在 Router.match
  选定了候选以后**，这一场就绑定在选定的程序上：改交另一个候选或 `no_match` 会被拒绝（`ROUTE_CHOICE_CONFLICT`），缺失或互相矛盾的
  选择证据不算人选过。这只保证选择被绑定，不保证模型写的标签或程序的结论是对的。
- **运行停在门上、等人回答时**，标明不是人说的那一轮（`human_turn=False`、`--machine-turn`）会被拒绝（`HUMAN_REPLY_REQUIRED`）。直接调用引擎
  自己的入口不报这个错，但也不把这一轮当作门的回答：引擎记下这句话，门照旧开着（`entry_mode` 为 `gate_hold`）。不管哪种，宿主都要
  照实说一句话是不是人说的。引擎自己的停门刚写下、还没写进索引就中断的那一场看上去还在进行；`SOULBOT_RESUME_INTERRUPTED_RUNS`
  关着时，发给它的非人回合 SoulRun 也一样拒绝（`HUMAN_REPLY_REQUIRED`），这一场里什么都不写；还标着在进行、一时又读不了的那一场
  也一样（被杀掉的进程留下的运行锁，引擎两分钟后才回收；索引不认识、引擎也认不出的门记录）。开关开着时，这句话照被打断的运行处理
  （取消词会结束它）。以宿主的接回标记开头、`cache_dir:` 写着同一个放运行的目录里这个对话的这种运行的话，两种开关下都交给引擎。
- **程序兼容性。** 只靠引擎版本是否以 `7.` 开头来判断运行记录格式的程序，无法识别当前内核。应更新程序的判断逻辑，不要修改运行记录。
- **除了「代理目录下的全部」以外的候选名单**，是在一次调用期间在内存里交给引擎的，因为引擎的 `prepare` 入口还不收这些。
- **新建运行之前提出的问题**（程序找不到、`cache_dir` 对不上、对话里有一场不是为点名的程序建的运行没做完、有一场运行是另一个引擎构建开的）是作为文字交回的。
  `ctx.doubt["options"]` 里每个选项都带着「选了它以后怎么办」——`call`（带上要换掉的参数再调用一次）、`ask`、`cancel`——但 SoulRun
  不记这个问题：谁把问题给人看，谁把回答带回来。
- **引擎内部的断线恢复**默认程序和数据在同一个文件夹里。`host.resume_prompt`、`host.runner_recovery` 把放运行的目录交给它，
  并把接回文字里的工具路径指向程序目录；宿主如果直接调用引擎自己的处理函数，模型会被叫去运行一个不存在的工具。（人按停止以后、
  模型判断这一场接着做（`stop-decision` 选 `continue`）时，引擎给的下一步指向引擎自己的 `next_node.py`。）简装形式下入口段让模型把
  回复里点名的引擎工具一律经 SoulRun 调用，不管写的是哪个路径；入口路径形式下，宿主直接调用断线恢复的处理函数时仍会碰到。
- **模型的命令行要能读到装好的包。** 引擎的工具（入口路径形式下还有引擎程序）从 SoulRun 装好的位置读（`soulrun --engine-info`）；只许读工作目录、
  或者在沙箱里运行的模型命令行，做不了第一步。已有有限的Claude、Codex路径实测，不认证所有CLI、沙箱或报告宿主配置。
- **带空格的目录。** 交给模型的命令里，引擎目录和放运行的目录原样写出、不加引号（固定文字逐字照 SoulBot）：其中任何一个带空格时
  （比如 Windows 的 Program Files 下面），照字面执行命令的 shell 会失败。SoulRun 装在、运行放在不带空格的目录里。简装形式下
  运行 SoulRun 本身的那条命令加了引号，放运行的目录没有。
- **简装形式只到主对话。** 引擎交给子代理的是它自己那份引擎程序（`agent_engine.aisop.json`）的路径，子代理自己去读。引擎自己的文字
  也还在说「读程序入口」，它交出的节点信息里也没有业务程序的 tools、params 和 system_prompt：简装的入口段写明这一步已经做了，
  并让模型用 `soulrun --program` 取。这两样引擎自己都不交。
- **上不上屏由模型决定。** 在命令行上，SoulRun 把每一块给人看的正文都交给模型，要模型打印出来。在更早构建的独立会话里，Claude Code
  把每一道门的全部内容、每一份终答和证据、大部分节点块都打印到了屏幕上，但最前面几步（路由、路径设置、第一个节点）的块没有打印，
  怎么改说法都一样；后来的CLI/SDK功能通过也不证明每个模型会转发每一块。需要确定性展示的宿主应自行渲染已接受正文/引用。
- **按节点交的部分只经 SoulRun 的命令行到模型手里。** 用别的方式运行引擎工具（按路径运行引擎脚本，或者在 Python 里用
  `soulrun(cmd=...)`）只拿到回复本身；入口段告诉模型缺哪一部分就用 `soulrun --engine-node` 取。附上会让回复超过打印上限的部分，模型要多跑
  这一条命令；引擎自己打印的回复就已经超限时（它能折叠的都折叠了），会把长输出存进文件的命令行工具照样存，点名那一部分的一行跟在后面。
- **退回的轮次仍会自己读文件。** 用入口路径形式交出的轮次（简装程序做不出来，或者这段对话在简装形式下出过问题）带的是 SoulBot
  的开场指令，所以模型会自己读 `main.aisop.json`、用 shell 里的 `python` 运行引擎的工具。带中断提醒的轮次不会退回。
- **测过的平台。** Windows 和 Ubuntu 的范围见[当前本地验收](#soulrun-104-本地验收范围)。
  本地测试和文档修订不证明远端 CI 或所有宿主均合格；macOS 未测。
- **Windows 上的时区。** 模型服务商说额度几点恢复并点名时区时（如「resets 2pm (America/New_York)」），引擎用 `zoneinfo` 读那个时区；
  读不到这个时区时（没有时区数据，或者时区名不认识）按本机时区算，并在这一场的记录里记一笔（`SUPPLY_RESET_ZONE_UNREADABLE`，
  运行报告里看得到）。若 `soulrun --doctor` 提示缺少 IANA 时区数据，在对应解释器中执行 `python -m pip install tzdata`。
  这不是 SoulRun 的必装依赖。
- **Windows 上的路径长度。** 一场运行会在 `soulrun_cache_dir` 里一层层建到约 130–150 个字符深：最深的是节点的块文件，名字里有节点名
  和 64 位指纹：程序的节点（AIAP Creator 的一场里是 146，场号到三位数时 148），程序的节点名都短时是引擎自己的 `Engine.execute-report`
  （每场都会写它的块文件，场号三位数时 130）。Windows 没打开长路径支持时，放运行的目录长到装不下它，引擎就会写失败；引擎的工具现在
  直说路径太长（多长、上限 260），更早的构建报的是让人误会的「找不到文件或目录」（在更早的构建上，150 字符的目录在第一次提交时
  就失败了）。目录放浅一点，或者打开长路径支持；
  `soulrun --doctor` 按找到的程序的节点名和引擎自己的节点名算出深度、写出是哪个节点，并提醒。

---

## 文档

| 文档 | 说明 |
|------|------|
| [docs/README.md](docs/README.md) | 文档地图：阅读入口、权威源、生成记录与文档门禁 |
| [docs/verification-1.0.0.md](docs/verification-1.0.0.md) | 带日期的运行头/制品证据、skip范围、继承用例及未验边界（中英） |
| [GUIDE.md](GUIDE.md) | 完整使用指南 |
| [INSTALL.md](INSTALL.md) | 安装、打包与发布 |
| [DEPENDENCIES.md](DEPENDENCIES.md) / [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md) | 已验证依赖基线、Python 矩阵、引擎与升级策略 |
| [SECURITY.md](SECURITY.md) | 安全政策与漏洞报告（中英） |
| [CONTRIBUTING.md](CONTRIBUTING.md) / [CONTRIBUTING_CN.md](CONTRIBUTING_CN.md) | 贡献流程，含「引擎不在这里改」的规矩 |
| [GOVERNANCE.md](GOVERNANCE.md) | 项目治理与决策 |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | 社区行为准则（公理 0 对齐） |
| [CHANGELOG.md](CHANGELOG.md) | 发布历史 |
| [docs/release-1.0.0.md](docs/release-1.0.0.md) | V1.0.0 发布说明：带着的引擎、为它验证过的结果、它不声称的东西（中英） |
| [docs/guide/01-design.md](docs/guide/01-design.md) | 设计说明：SoulRun 为什么这样做 |
| [docs/guide/02-soulbot-integration.md](docs/guide/02-soulbot-integration.md) | SoulBot 接 SoulRun：代理和宿主怎样接、宿主要守的规矩 |
| [examples/README.md](examples/README.md) | 最小宿主，以及 SoulACP「程序门」 |

---

## AIXP Labs [aixp.dev](https://aixp.dev)

AIXP Labs 开发并维护以下核心项目：

| 项目 | 描述 | 网站 |
|------|------|------|
| [HSAW](https://hsaw.dev) | 人类主权与福祉 —— Axiom 0 白皮书（基石） | hsaw.dev |
| [AIZP](https://aizp.dev) | AI Zenith-Zero Protocol —— 运行时行为对齐 | aizp.dev |
| [AIIP](https://aiip.dev) | AI Intent Protocol（AI 意图协议）—— 意图树治理、优先级与反馈 | aiip.dev |
| [AIKP](https://aikp.dev) | AI Knowledge Protocol（AI 知识协议）—— 长期知识组织、导航与治理 | aikp.dev |
| [AIJP](https://aijp.dev) | AI Job Protocol（AI 作业协议）—— 可调度的工作树与作业图 | aijp.dev |
| [AINP](https://ainp.dev) | AI Neogenesis Protocol（AI 创生协议）—— 可治理的生成项目：计划 + 内容 + 证据 | ainp.dev |
| [AILP](https://ailp.dev) | AI List Protocol —— agent 发现与能力广告 | ailp.dev |
| [AIVP](https://aivp.dev) | AI Value Protocol —— 国际商务、加密资产结算 | aivp.dev |
| [AIRP](https://airp.dev) | AI RMB Protocol —— 中国大陆商务、人民币持牌结算 | airp.dev |
| [AIBP](https://aibp.dev) | AI Bot Protocol —— 社交通信与信任 | aibp.dev |
| [AIAP](https://aiap.dev) | AI Application Protocol —— 治理与合规 | aiap.dev |
| [AISP](https://aisp.dev) | AI Skill Protocol —— 目录式技能包，以 AISOP 技能入口和可执行契约绑定为核心 | aisp.dev |
| [AISOP](https://aisop.dev) | AI Standard Operating Protocol —— 流程程序定义 | aisop.dev |
| [AIXPStore](https://aixpstore.dev) | AIAP 程序与 AISP 技能官方市场 —— 发现、发布和分发 AI 能力包 | aixpstore.dev |
| [SoulSkill](https://soulskill.dev) | AISP 技能参考库 & 多 CLI 插件分发 | soulskill.dev |
| [SoulAgent](https://soulagent.dev) | 任何 CLI / SDK / IDE 直接调用的 drop-in AI agent | soulagent.dev |
| [SoulBot](https://soulbot.dev) | AI agent 运行时 & 自编排框架（定时、建 agent、agent 间通信） | soulbot.dev |
| [SoulRun](https://soulrun.dev) | 一个调用的 AISOP 执行引擎 —— 为任何宿主运行 AIAP 程序与 AISP 技能 **（本项目）** | soulrun.dev |
| [SoulACP](https://soulacp.dev) | 适配库 —— 桥接 CLI 工具与 LLM 提供方 | soulacp.dev |

---

## ⚠️ 免责声明

本软件为**实验性**软件，仅供**研究和教育用途**。不适用于生产环境。使用风险由用户自行承担。作者对因使用本软件造成的任何损害不承担责任。完整条款见 [LICENSE](LICENSE)（Apache 2.0）。

---

## 许可证

[Apache License 2.0](LICENSE) - Copyright 2026 AIXP Labs AIXP.dev | SoulRun.dev

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: SoulRun V1.0.4. [www.soulrun.dev](https://www.soulrun.dev/)

<a id="values-philosophy"></a>

## ⚓ 价值观与哲学 (Alignment & Philosophy)

### Axiom 0: [HSAW | Human Sovereignty and Wellbeing](https://hsaw.dev)

- **No HITL, HSAW.**
  *人类主权与福祉是第零公理，无需虚伪的人机协同。*
- **No w.a.s.h, Real h.s.a.w.**
- **人非蝼蚁，人为道。**
- **We are not beggars. We the People.**
