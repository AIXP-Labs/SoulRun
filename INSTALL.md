# SoulRun 安装、构建与发布指南

本文档覆盖安装、从源码开发、构建安装包、产物验证以及 PyPI 发布。依赖版本与升级策略见 [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md) 与
[DEPENDENCIES.md](DEPENDENCIES.md)。

> **本指南对应 SoulRun V1.0.3。** 用 SoulRun 的人从 PyPI 或 GitHub 安装（第二节）；要改 SoulRun 本身、构建或发布的人，从本仓库的
> 源码安装（第三节起）。

当前 [1.0.3 本地验收范围](README_CN.md#soulrun-103-本地验收范围)记录当前包和引擎。旧验收制品和本机用户安装仍对应各自的字节，
正式发布输入须以实际构建验收。

---

## 一、环境要求

### 1.1 Python

- Python 3.11 或更高版本（`requires-python = ">=3.11"`）
- Windows、Ubuntu 各配置 Python 3.11–3.15 源码测试及一项 3.12 打包任务。这不是 Python 版本上界，准确发布提交的 12 项远端结果须另行核验。
  不同源码摘要、文档修订与已安装包不能只凭同一版本号继承资格；实际环境和日期见[当前本地验收](README_CN.md#soulrun-103-本地验收范围)及
  [依赖运行矩阵](DEPENDENCIES_CN.md#2-运行矩阵)。
- 推荐在虚拟环境中安装。Windows CPython 的有界 Map 仍核对实际工作进程的 PID；
  1.0.3 直接启动对应的基础解释器并保留虚拟环境。SDK 1.0.2 和 1.0.3 均带内核 1.0.3，
  但构建摘要不同，未完成的运行必须保留原环境。

```bash
python --version
python -m venv .venv
```

创建环境后先激活它（Bash：`source .venv/bin/activate`，Windows PowerShell：`.\.venv\Scripts\Activate.ps1`），
或直接调用该环境的解释器（见第 3.1 节）。创建环境本身不会切换当前的 `python`。

### 1.2 模型用的 python

简装形式（默认）下，主对话里交给模型的引擎命令按完整路径写出运行 SoulRun 的那个解释器，不靠模型的命令行自己找 `python`。
下面这些用的是**模型的命令行在 `PATH` 上找到的 `python`**，不一定是运行 SoulRun 的那个解释器：入口路径形式下的每个引擎工具；
不管哪种形式，子代理的引擎工具（引擎给子代理的程序写的是 `python <引擎目录>/python_tools/...`）；不管哪种形式，程序自己写成
`python ...` 的工具（程序自己的工具照程序里写的命令运行）。引擎只用标准库，但解释器仍须兼容：采用满足SoulRun最低版本的Python，
并核对业务程序额外要求。装好以后用
`soulrun --doctor` 看它报的 `program form` 和 `python for the model`（找不到 `python` 时，不管哪种形式都报 `FAIL`）。

### Windows运行目录权限

1.0.3 保留既有私有创建策略，受限令牌下默认目录问题尚未修复；父目录探针成功不保证新目录可用。需要预建专用空目录时，须先核对宿主许可
及实际隐私权限，不提权或扩大已有ACL。详见[运行目录权限](README_CN.md#windows运行目录权限)。

### 1.3 Windows 上的时区数据

Windows 上的 Python 不一定能找到 `zoneinfo` 所需的 IANA 时区数据。`soulrun --doctor` 的 `time zones`
分别检查运行 SoulRun 的解释器和模型用的 `python`，哪个缺就在哪个环境里装：

```bash
python -m pip install tzdata
```

没装时引擎不会出错，但会把服务商点名时区的额度恢复时间按本机时区算，并在运行里记一笔（`SUPPLY_RESET_ZONE_UNREADABLE`）。SoulRun 本身不依赖它；开发用的 `.[dev]` 带着它。

### 1.4 Windows 上的路径长度

一场运行会在 `soulrun_cache_dir` 里建到约 130–150 个字符深，看程序的节点名有多长。Windows 没打开长路径支持时，一个路径最多 259 个
字符，放运行的目录最好不超过约 100 个字符。`soulrun --doctor` 的 `path length` 会按找到的程序算出一场运行最深的文件路径有多长；
太长、又没打开长路径支持时报 `WARN`，并说出这个目录最多能有多少个字符。

---

## 二、安装、升级与卸载

稳定发行版应固定到已核验的 PyPI 版本或 GitHub 标签／完整提交。以下尖括号内为占位符，须先替换。
要复现指定的 1.0.3 构建，请使用已核对 SHA-256 的 wheel 或获准源码。发行记录不等于包索引已有文件。
官方源没有对应文件时，不要改用来历不明的包源。
GitHub 的 `main` 不断变化，仅用于安装开发源码，不等同于已发布制品。

在独立环境中按用途选一条。已有同版本安装可能满足 pip 的要求，不能据此证明刚刚装了指定文件。

```bash
python -m pip install "soulrun==<已发布版本>"
python -m pip install "git+https://github.com/AIXP-Labs/SoulRun.git@<已核验的标签或完整提交>"
python -m pip install --no-index --no-deps "release-dist/soulrun-1.0.3-py3-none-any.whl"   # 本地候选；先核对路径及 SHA-256
```

装好以后，用宿主实际使用的解释器核对。以下自检假定已进入可信的代理目录，而不是源码仓库：

```bash
python -m soulrun --version
python -m soulrun --verify-engine
python -m soulrun --engine-info
python -m soulrun --doctor
```

- `--version` 给出 SDK 和内核版本。`--verify-engine` 核对内核与随包清单是否一致；本地清单不能独立证明来源。
- `--engine-info` 的 `installed_digest` 来自清单，`installed_digest_now` 从现有内核文件计算。
  将后者与目标构建的可信内核摘要比较，不要拿它比对 wheel 的 SHA-256。输出含本机路径，勿原样公开。
- `--doctor` 检查代理目录（含 `aiap/` 或 `aisp/`）。也可用 `--agent-dir` 或 `SOULRUN_AGENT_DIR` 指定。
  写入探针会创建临时文件并尝试删除，不会启动运行。若运行目录不存在，只测试最近的已存在父目录。
  有 `FAIL` 时退出码为 1，只有 `WARN` 时为 0；继续前请核实警告。

升级：

```bash
python -m pip install --upgrade "soulrun==<已发布版本>"
```

升级前保留能恢复原 SDK、引擎构建、缓存根和会话的资料。1.0.3 不接续也不结束异构建或构建未知的未完成运行，
即使引擎版本号相同、用户明确回复「取消」。人的回合收到 `ENGINE_BUILD_MISMATCH` 的问题（`endable=False`），
非人回合直接报同名错误。要继续或结束旧场，回到它的原环境；原环境不可用就保留旧场，新工作另开会话。

卸载：

```bash
python -m pip uninstall soulrun
```

卸载只删包本身。**运行数据不在包里**：各代理目录下的 `.soulrun_cache`（或你指定的 `soulrun_cache_dir`）原样留着，要删请手动删；
删掉它就删掉了其中所有运行，包括没跑完的。

---

## 三、从源码安装（开发）

在仓库根目录，按需要选一条。可编辑安装用于开发，不用于证明 wheel 安装成功：

```bash
python -m pip install -e .                    # 可编辑安装，只装 SoulRun（没有任何依赖）
python -m pip install -e ".[dev]"             # 加上测试工具：pytest、pytest-timeout、pytest-xdist、ruff、coverage、mypy、tzdata
python -m pip install -e ".[dev,release]"     # 再加上构建与发布工具：build、twine
python -m pip install .                       # 从源码装进当前环境（非可编辑）
```

核对方法同第二节。在仓库根目录直接运行 `soulrun --doctor` 时，`programs` 会报 `FAIL`——仓库本身不是代理目录，这是预期的；用
`--agent-dir` 指向一个代理目录再查。

### 3.1 PowerShell与解释器选择

本指南标为`bash`的环境变量前缀、`< 文件`重定向不是PowerShell语法。PowerShell中引用带空格的可执行文件路径时，在引号前加`&`；
优先使用消息文件，避免终端输入管道改变原始换行。命令里的相对路径按当前目录解析。

```powershell
& ".\.venv\Scripts\python.exe" -m pip check
& ".\.venv\Scripts\python.exe" -m soulrun --version
& ".\.venv\Scripts\python.exe" -m soulrun --verify-engine
& ".\.venv\Scripts\python.exe" -m soulrun --engine-info
```

以上命令只检查依赖和已装副本，不启动业务运行、不调用模型。输出可能含本机路径，请勿原样分享。
SoulRun CLI/SDK、模型CLI内部工具和生产宿主可能使用不同解释器；不要因当前终端能导入就声称生产已更新。

---

## 四、uvx 与 pipx

只想用 `soulrun` 命令、不想装进当前环境时，可以用 pipx 或 uvx 安装或临时运行：

```bash
pipx install soulrun                                       # 从 PyPI
uvx --from soulrun soulrun --doctor --agent-dir <代理目录>   # 临时运行
pipx install .                                             # 从源码目录
uvx --from . soulrun --doctor --agent-dir <代理目录>
```

> 这几条不在 SoulRun 的测试和 CI 里；SoulRun 没有依赖，按 pipx 和 uvx 的常规用法应当可行。实际用到时请先核对。

---

## 五、打包配置与发行边界

构建后端是 `hatchling`（与 SoulBot 相同），配置在 `pyproject.toml`。

| 产物 | 带什么 | 不带什么 |
|---|---|---|
| wheel | `src/soulrun` 整个包：SoulRun 的代码、`guide.txt`、`py.typed`、`engine_manifest.json`、`engine_node.aisop.json`、引擎的程序和工具 | 引擎自己的测试（`soulrun_aiap/tests`）、发布说明（`RELEASE*`）、测试配置（`pytest.ini`），以及 `__pycache__`、`.pytest_cache`、`.execution_cache` |
| sdist | `src`、`tests`、`tools`、`examples`、`docs`、`.github`，顶层的 README、CHANGELOG、贡献、安全、治理、行为准则、依赖、指南、安装、LICENSE、NOTICE、`.gitattributes`，以及构建工具自己加的 `pyproject.toml`、`PKG-INFO`、`.gitignore` | 运行数据、`.engine_backups/`、缓存、构建输出 |

- **没有运行时依赖**：`[project].dependencies` 为空，有测试保证；`tools/check_dist.py` 也查 wheel 的元数据。
- **装进去的引擎文件就是清单里记的那一批**：`tools/check_dist.py` 逐个核对，多一个、少一个或内容不同都报错。
- **版本号**来自 `src/soulrun/__init__.py`，用 `python tools/check_docs.py --set-version X.Y.Z` 改：包里的版本号，和文档页脚、
  贡献指南的阶段行、指南开头写的 SoulRun 版本号一起改。引擎有自己的版本号，写在引擎自己的文件里；换引擎时
  `tools/upgrade_engine.py --engine-version` 给出新引擎的版本：canonical 来源只核对它就是这个版本、不改写；显式用 `--legacy-clean`
  时，由清理工具把这个版本写进换进来的引擎。两种情况下都把中英依赖表、两份贡献指南及 GUIDE 开头的内核版本行改成新的。
- **README.md** 是 PyPI 页面的长说明：构建时 `tools/pypi_readme.py` 把其中的相对链接改成指向 GitHub 仓库的完整地址，README.md
  本身不变。

---

## 六、发布前门禁

在仓库根目录，按顺序全部通过：

```bash
python -m pip install -e ".[dev,release]"
python -m pip check
python tools/sync_engine.py --check
python tools/sync_engine.py --check-release
python src/soulrun/soulrun_aiap/tools/aiap_conformance_check.py src/soulrun/soulrun_aiap
python tools/build_engine_node.py --check
python -m ruff check src tests tools examples
python tools/check_docs.py
python -m pytest -rs
```

还要：

- `tools/sync_engine.py --check-release` 只读、不改任何文件：先核对清单记的来源形式（`canonical` 或 `legacy-clean`）、文件清单、
  逐个文件和总摘要、引擎版本、只含运行要用的文件、没有符号链接，以及隐私；再按来源形式查：`canonical` 核对引擎的身份和版本、
  LICENSE 与 NOTICE、契约清单的摘要；`legacy-clean` 还要通过 `tools/clean_engine.py` 的历史检查。来源形式不明或核对失败一律报错，
  不会改用另一种形式。
- Windows 和 Linux 都跑过（Linux 可以从源码包在 WSL 里跑）。
- README 的「Verified Test Baseline」按这次构建更新，测试数量写明日期、环境和范围；CHANGELOG 记下这一版的变化，发布时在版本标题
  写上发布日期。
- 引擎是要发布的那一份（`soulrun --engine-info` 看版本和指纹）。

---

## 七、构建与产物验证

构建到一个新的空目录（下面用 `release-dist`），不和以前构建留下的文件放在一起：同名的旧文件内容可能不同。下文以本轮候选
`1.0.3` 为例，必须选用与本轮冻结清单一致的两个文件：

```bash
python -m build --outdir release-dist
python tools/check_dist.py release-dist/soulrun-1.0.3-py3-none-any.whl release-dist/soulrun-1.0.3.tar.gz
python -m twine check --strict release-dist/soulrun-1.0.3-py3-none-any.whl release-dist/soulrun-1.0.3.tar.gz
```

记下两个文件各自的大小和 SHA-256（PowerShell 用 `Get-FileHash -Algorithm SHA256`，Bash 可用 `sha256sum`）。
测试和上传都只选这两个文件。即使版本号、文件名和内核摘要相同，不同平台构建的 wheel 也可能因归档元数据而有不同的 SHA-256。
不要将一份文件的验收结果套用到另一份，不要用 `dist/*` 这样的通配。

`tools/check_dist.py` 在下面任何一种情况下报错：wheel 里的引擎文件不是清单里「随包安装」的那一批；缺了 SoulRun 自己必需的文件；
带进了缓存、运行数据、留底的引擎、仓库文件夹或 `.env` 文件；带了 SoulRun 不发的文件；出现运行时依赖；长说明里还有相对链接；
某个文件里有凭据、个人目录的路径、不在名单上的邮箱，或者源码包的压缩包头里记了用户名。想额外查非秘密标识而不写进源码：

```bash
SOULRUN_PRIVACY_WORDS="<词>,<词>" python tools/check_dist.py release-dist/soulrun-1.0.3-py3-none-any.whl release-dist/soulrun-1.0.3.tar.gz
```

命令历史、进程环境可能保留这些值；不要把真实令牌放进示例、命令参数或日志。检查未命中也不证明所有历史或任意未来输入安全。

然后在一个**干净的环境**里只装 wheel，对着装好的副本跑测试：

```bash
check=$(mktemp -d) || exit 1
python -m venv "$check"
"$check/bin/python" -m pip install "release-dist/soulrun-1.0.3-py3-none-any.whl[dev]"
"$check/bin/python" -m soulrun --version
"$check/bin/python" -m soulrun --verify-engine
SOULRUN_TEST_INSTALLED=1 "$check/bin/python" -m pytest -rs
```

在 Windows PowerShell 中，从仓库根目录执行以下命令。新环境放在仓外，避免目录混入源码包。
临时设置 `SOULRUN_TEST_INSTALLED` 并在测试后恢复；已安装的副本必须来自本次构建。每步失败都应停止。

```powershell
$check = Join-Path $env:TEMP ("sr-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
py -3.12 -m venv $check
if ($LASTEXITCODE) { throw "venv" }
$py = Join-Path $check "Scripts\python.exe"
& $py -m pip install "release-dist/soulrun-1.0.3-py3-none-any.whl[dev]"
if ($LASTEXITCODE) { throw "install" }
& $py -m soulrun --version
if ($LASTEXITCODE) { throw "version" }
& $py -m soulrun --verify-engine
if ($LASTEXITCODE) { throw "engine" }
$previous = $env:SOULRUN_TEST_INSTALLED
try {
    $env:SOULRUN_TEST_INSTALLED = "1"
    & $py -m pytest -rs -n 3 --dist=load --maxschedchunk=4
    if ($LASTEXITCODE) { throw "pytest" }
} finally {
    $env:SOULRUN_TEST_INSTALLED = $previous
}
```

CI 的两个 `package` 任务使用 Python 3.12，在干净的 `dist/` 中构建并严格检查，再对安装态跑全量。
Windows 还在单独的虚拟环境中确认 `sys.prefix != sys.base_prefix`，用该环境的启动器运行四份 Map 测试。
这是 Windows 打包任务内的步骤，不是第 13 项作业。上述 PowerShell 示例直接在虚拟环境里跑全量，
覆盖这些用例，但不代替基础解释器安装态的独立记录。
README 或其他打包输入有变化时，保留旧包，在新的空目录重建并重新验收。

---

## 八、TestPyPI 验证

正式发布前必须完成 TestPyPI 验证。获维护者明确授权后，只上传第七节验过、且与冻结清单匹配的两份文件：

```bash
python -m twine upload --repository testpypi release-dist/soulrun-1.0.3-py3-none-any.whl release-dist/soulrun-1.0.3.tar.gz
```

从 TestPyPI 下载这个版本的 wheel 和源码包到新目录，逐份与第七节的大小和 SHA-256 比对。
一致后，在干净环境中用 `python -m pip install --no-index --no-deps "<已核验的下载 wheel 路径>"` 安装下载的 wheel，
再运行 `python -m soulrun --version` 和 `python -m soulrun --verify-engine`。仅核版本号或引擎摘要不能代替制品 SHA 核对。
上传由维护者在自己的终端里亲手做；令牌不写进任何文件、不贴进任何对话。

---

## 九、正式 PyPI 发布

**仅维护者在获得明确授权后手动发布。本仓库不自动上传安装包。**

上传前，先确认第六、七、八节全部通过。

- 确认 PyPI 项目与账号权限，目标版本尚未占用。核对正式仓的准确提交、冻结源码和该提交的 12 项远端 CI。
- 再次核对第七节两份原件的大小和 SHA-256 与 TestPyPI 回读结果一致。不要重建、替换同名文件或混用不同平台的包。
- 检查实际上传目标，确保它是正式 PyPI，且不把令牌放进命令行。条件不满足就停止。

```bash
python -m twine upload --repository-url https://upload.pypi.org/legacy/ release-dist/soulrun-1.0.3-py3-none-any.whl release-dist/soulrun-1.0.3.tar.gz
```

发布后：

1. 从正式 PyPI 回读元数据（作者、网址、说明）及两份文件，分别比对大小和 SHA-256。
2. 在两个干净环境中分别从 PyPI 的固定版本（`python -m pip install "soulrun==1.0.3"`）和 GitHub 的已核验标签或完整提交安装。
   两边按第二节核对 SDK 版本、内核版本、本地完整性和构建摘要。
3. 不要覆盖同名文件。若要更改已上传的内容，提高版本号并重新验收。将来验证预发布版时也要指定准确版本，
   不能仅凭 `--pre` 推定安装的是哪一版。

---

## 十、Git 与 GitHub 发布纪律

- 推送到 GitHub、打标签、发 Release 都由维护者决定和执行。
- 不提交运行数据（`.soulrun_cache/`、`.execution_cache/`、`.soulrun/`）、`.engine_backups/`、`dist/`、`build/`：仓库的 `.gitignore`
  已经排除它们，也排除 `release-dist/` 和 `release-dist-*/`。忽略规则不会移除已跟踪文件、清除历史、加密或收紧权限；
  提交与打包前仍须核对实际文件和内容，不要上传本机认证目录、私钥、原始会话或日志。
- 公开仓库的提交使用不含个人信息的身份；文件里不出现用户名、个人目录、带盘符的路径、个人邮箱（测试和 `tools/check_docs.py` 在查）。
- 按仓库、提交 SHA 和工作流核对 12 项 CI。预览仓不代表正式仓。若再修改 README，须重新核验新的提交和制品，不能沿用旧记录。

---

## 十一、安装方式速查

| 方式 | 命令 | 用途 |
|---|---|---|
| PyPI | `python -m pip install "soulrun==<已发布版本>"` | 固定正式发行版 |
| GitHub | `python -m pip install "git+https://github.com/AIXP-Labs/SoulRun.git@<已核验的标签或完整提交>"` | 固定发布源码；不把开发分支当发行版 |
| 升级 | `python -m pip install --upgrade "soulrun==<已发布版本>"` | 换到已核验的 PyPI 版本 |
| pipx / uvx | `pipx install soulrun`、`uvx --from soulrun soulrun` | 只要命令、不装进当前环境（不在测试里） |
| 源码，可编辑 | `python -m pip install -e .` | 开发 |
| 源码，带测试工具 | `python -m pip install -e ".[dev]"` | 开发、跑测试 |
| 源码，带测试和发布工具 | `python -m pip install -e ".[dev,release]"` | 发布前门禁、构建 |
| 构建好的 wheel | `python -m pip install "release-dist/soulrun-<版本>-py3-none-any.whl[dev]"` | 发布前核对（先构建，见第七节） |

---

## 十二、常见问题

### Q1：装好了，`soulrun --verify-engine` 报文件不一致？

先停止使用这份副本，不要编辑清单。用宿主的解释器在本地运行 `python -m soulrun --engine-info`，核对来源、
内核版本和摘要。用可信且已核对 SHA-256 的 wheel 在干净环境重装复验。仍不一致时只报告版本、公开摘要和错误类别，
不要粘贴完整输出、机器名或本地路径。

### Q2：`python -m pytest` 在新环境里有测试失败？

先看是不是没装 `.[dev]`（`pytest` 等测试工具在里面）。测试不依赖时区数据，也不依赖 `PATH` 上有没有 `python`：`--doctor` 的测试
用的就是正在跑测试的那个解释器。仍然失败时，在本地查看 `python -m pytest -rs`，只分享平台、Python 版本、
测试名和匿名化的失败摘要。原始日志、JUnit、消息文件和缓存留在私有目录。

### Q3：卸载以后运行还在吗？

在。运行保存在 `soulrun_cache_dir`，不在包里。恢复原构建、缓存根及会话是必要条件，不保证可以直接继续。
仍须通过当前状态和授权检查。构建不同或不明时，见第二节「升级」。

### Q4：可以只装 wheel、不要源码吗？

可以。wheel 自带运行代码、随包说明、内核资源和清单，不需要源码树。源码包还含测试、工具、示例、文档及开发配置，见第五节。

### Q5：严格制品检查报元数据版本无效，怎么办？

先保留失败和原始制品的 SHA-256，不要改包里的 `METADATA`、`PKG-INFO` 或取消 `--strict`。用准备执行
检查的解释器分别核对 `python -m twine --version` 和 `python -I -m twine --version`。若输出不同，
检查用户安装或环境变量是否让旧工具优先加载。工具的完整路径只在本机查看。

在已按本项目 `release` 依赖准备的独立环境里，重新对**相同两份文件**执行第七节的严格检查。
若仍失败，停止发布，分别检查构建工具、校验工具和制品元数据。`pip check` 通过不代表描述文本或制品已合格。
