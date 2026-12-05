# Nginx 静态文档服务的性能优化

项目在本机用真正的 Nginx 提供 Python 3.13.5 官方 HTML 文档和原始离线 ZIP。四组是两因素对照：基线为动态 gzip/sendfile off；A 为发布时预压缩/sendfile off；B 为动态 gzip/sendfile on；A+B 为预压缩/sendfile on。A 属于应用与发布阶段优化，B 属于操作系统文件发送路径优化。

报告采用校准工作量后的四轮正式结果，按研究方案、实验方法、结果分析与讨论组织。当前报告为 Markdown，配有 9 张图：处理路径、负载比例与页面大小、测量窗口热力图、网页性能、延迟直方图、下载性能、CPU 分解、逐轮折线和组合效果。原附录中的窗口与逐轮结果已在正文中可视化；完整数值继续保存在实验数据中。首批数据和此前报告保留用于追溯测量修正。

## 环境与总入口

已实际运行：Apple M5，4 个性能核、6 个能效核，24 GiB 内存，arm64 macOS 26.3（25D125），接电。Apple clang 21.0.0、Python 3.9.6、系统 libcurl 8.7.1、zlib 1.2.12、项目内 Nginx 1.28.3。支持 macOS，客户端 CPU 采样依赖 Darwin API；没有验证 Linux。需要 macOS Command Line Tools（clang、make、SDK）和 Python 3.9 以上。性能实验、数据审计和原批次统计图仅使用 Python 标准库及系统 sips。当前报告的绘图使用 matplotlib 3.10.8；Markdown 生成与核对仅用 Python 标准库，见文末命令。

下载或克隆项目后，从包含 `Nginx_Project` 的上一级目录执行。其余命令均在项目根目录运行：

```sh
cd Nginx_Project
chmod +x run.sh
./run.sh all --rebuild
```

该命令校验两份固定源码资料包、重新编译 Nginx 和客户端、准备 .gz、检查四组正确性、校准每条件请求数，再完成统一预热、四轮正式测量、审计、统计和图表。预计十多分钟，实际取决于机器。建议接电并避免同时运行大型计算任务。原始数据和新结果写入新的 `runs/<时间>-formal-<随机后缀>/`，不覆盖报告引用的批次。

不加 `--rebuild` 时按源码/编译选项/平台和二进制 SHA-256 判断是否复用构建，缺少构建记录也会重建，不依赖文件修改时间。`preparation.json` 的 `build_provenance` 保留输入文件哈希、实际编译命令、构建日志位置和实际执行二进制哈希；构建日志逐次保存在 `build/history/`。`runs/.../source/` 保存该次测量源码、配置和计划快照。

Nginx 仅监听 `127.0.0.1:18765`，用项目自己的配置、日志、PID 文件和一个 worker。端口被占用时可用 `./run.sh all --rebuild --port 18766`。入口只关闭自己创建的 Nginx 进程。若受限执行环境禁止 Nginx 读取本机网络参数或绑定回环端口，请在本机终端运行同一命令，失败目录会保留，不进入正常结果。

其他入口：

```sh
./run.sh prepare --rebuild  # 仅准备并重建
./run.sh pilot             # 观察基线和A+B的小规模负载
./run.sh serve AB          # 打开 http://127.0.0.1:18765/，Ctrl+C停止
python3 -B -m unittest discover -s tests -v
```

## 测量条件和失败判定

HTML 请求清单为 `/docs/index.html`、`/docs/tutorial/controlflow.html`、`/docs/library/pathlib.html`、`/docs/library/stdtypes.html`，大小分别为 15,241、139,049、246,012、672,391 B。4:3:2:1 是为覆盖首页、教程和不同体量参考页而设定的实验分布，来自人工设计而非用户访问日志。只接收 HTML 正文，不加载其他资源，也不测浏览器解压、解析和渲染。

保持单 worker、4 个客户端线程和4条HTTP/1.1长连接，明确发送 `Accept-Encoding: gzip`，两种 gzip 都用4级压缩。各组共享 `keepalive_requests 10000000`。预热仍是每线程 HTML 200 次、ZIP 12 次。每条件先校准到至少2秒，再按目标15秒计算固定请求数，HTML向上取整为完整10次访问循环；同一条件的四轮固定次数不变，不同条件次数允许不同。校准原始证据和锁定次数保存在 `calibration/`、`calibration.json`。四轮平衡顺序在 `plan.json` 中，HTML/ZIP先后按轮交替。

正式窗口事先接受10–25秒（目标15秒）。正式错误必须为0，计时内新建连接必须为0，最忙客户端线程必须小于单核85%。每次测量完成即核对样本数、线程序号、固定请求清单、正文条件、预热、错误、重连、CPU换算及窗口。失败保存原始文件，写 `status.json`/`audit.json` 的无效状态与原因，停止产生正常性能结论。客户端遇到请求错误或重连，也会保存已完成的样本并返回非零退出码。不要把失败批次与有效批次混合。

独立正确性检查中，对每组四个网页验证 gzip 和 identity 响应头、解压内容 SHA-256、预压缩副本，以及调试日志中的路径；对ZIP完整下载计算SHA-256。计时阶段HTML检查状态、编码和已经核验的压缩正文长度，不重复解压；ZIP参考内容在计时前验证SHA-256，每次计时下载逐字节比较。ZIP在全部组关闭HTTP gzip，隔离发送路径变量。正式计时关闭访问日志、错误日志为warn，路径检查只在计时外开debug。

## 批次与文件

| 路径 | 内容 |
| --- | --- |
| `系统优化项目报告.md` | 当前中文报告；短编号标题，正文内包含 9 张图 |
| `figure/` | 报告图片、绘图数值及来源哈希、报告事实清单；图片使用相对链接 |
| `report_assets/` | 旧 Word 报告的图片与事实清单，保留历史工作流 |
| `run.sh`、`plan.json`、`conf/` | 统一入口、计划、四组可核对配置 |
| `scripts/`、`tests/` | 实现、审计与绘图、报告生成、失败判定回归测试 |
| `data/` | 固定官方资料包；运行准备步骤后生成 `data/site/` 站点和 .gz |
| `build/` | 运行准备步骤后生成的项目内构建产物，不随源码交付 |
| `runs/20261119-015858-formal-1nchmx32/` | 完整保留的首批正式证据 |
| `runs/20261204-214936-formal-ytnyegx3/` | 已完成的长窗口复核批次，从新解压目录原样归档 |
| `history/word-report-before-markdown/` | 改为 Markdown 前的 Word、README 和配图 |
| `history/initial-report-20261119/` | 首版 Word、README 和设计记录 |
| `history/long-window-report-before-layout/` | 本轮整理前的 Word、生成与检查脚本、README 及事实清单 |
| `reproduction/source-inputs.zip` | 实际用于新目录重建的源码与固定资料包，不含旧二进制、站点及性能样本 |
| `reproduction/long-window-run-authorized.log` | 完整入口运行日志 |
| `reproduction/validation.json` | 新解压流程、归档一致性、源和二进制哈希核对 |

从源码包独立重建时，首次启动因受限环境拒绝 Nginx 读取网络参数而标记无效，未进入性能计时，不参与报告汇总。过程日志和验证记录保存在 `reproduction/`；当时使用的临时解压副本不随项目交付。

Python资料为[Python 3.13.5官方HTML ZIP](https://www.python.org/ftp/python/doc/3.13.5/python-3.13.5-docs-html.zip)，15,243,970 B，SHA-256 `17730fdc552da6c36a6cdcc1c3bcc66478033f679a99921bd25d4ca5bdc4d4ec`。Nginx为[官方1.28.3源码包](https://nginx.org/download/nginx-1.28.3.tar.gz)，SHA-256 `2c96a946bfb0882a21744ed429770a2123ae1828c7c48665092993ddee91a918`。本地包缺失时自动从固定HTTPS地址下载并核对SHA-256。

## 重算统计、审计和图表

```sh
python3 -B scripts/results.py runs/20261204-214936-formal-ytnyegx3 --out runs/recheck-01
```

输出必须用一个新目录。`metadata.json` 记录轮序、各条件次数和起止时间；`raw/` 保存逐请求 `.samples.csv.gz`、CPU快照 `.stdout.json`、命令与展开Nginx配置；`verification.json`、`verify/` 保存44项独立正确性记录和路径调试日志。每轮原始请求延迟以纳秒记录。

`results.py` 从全部原始样本生成 `rounds.csv`、`summary.csv`、`paired.csv`、`audit.json`、`comparison.png` 和 `cpu_breakdown.png`。审计检查不通过时保留原因，不生成正常汇总。HTML吞吐为成功请求数/墙钟秒；ZIP有效吞吐为完整且内容正确的文件总字节/墙钟秒/2²⁰，单次下载时间止于正文接收完成。P95对每轮成功样本使用最近秩 `ceil(0.95*N)`，不是用均值推算。

统计单位是四个重复轮次。summary列出四轮中位数和最小至最大值；数百万个请求不代表数百万次独立实验。CPU先按每轮工作量归一化：HTML为ms/千请求，ZIP为s/GiB。用户态、系统态各自取四轮中位数，因此分量中位数之和不保证等于总CPU中位数。paired同时给出：

- `ratio_of_group_medians_pct`：100×（新组中位数/旧组中位数−1），正文主百分比口径；
- `median_change_pct`：先逐轮求100×（新组该轮/旧组该轮−1），再取四轮中位数；并保留逐轮值及范围。

旧批次可用同一命令单独重算到新目录，原批次不改写。

## 从新解压目录重建

本次实际使用不含build、data/site、runs的源码输入包完成 `./run.sh all --rebuild`。要再次独立验证：

```sh
python3 -B scripts/source_bundle.py reproduction/source-new.zip
mkdir reproduction/new-check
unzip -q reproduction/source-new.zip -d reproduction/new-check
cd reproduction/new-check/项目作业
chmod +x run.sh
./run.sh all --rebuild
```

输出包和解压目录请使用新名称。源码包带两份已校验的官方压缩包，因而本机已有依赖时可以离线完成编译、实验和制图。报告专用图的可选依赖见下文；普通性能复现不需要这些依赖。

## AI辅助和工具

使用 OpenAI Codex 桌面端（GPT-6 系列）辅助实验设计、源码实现、官方资料核实、原始数据复算、报告写作和图表制作，并由并行助手交叉检查图文与数据。性能数字来自本机 Nginx 和 Clang 编译的 libcurl 客户端。此次修改将报告改为 Markdown，补充可视化并核对正文与保存数据，没有重跑性能实验。旧 Word 使用 python-docx 1.2.0 生成，历史版本已归档；当前报告不依赖 Word。

## 重新生成当前报告

当前报告与图片分别位于 `系统优化项目报告.md` 和 `figure/`。两者一起移动或提交，图片的相对链接即可保留。读者可直接编辑 Markdown；若还需自动重新生成，应同步修改 `scripts/report_md.py` 中的正文模板。

以下命令读取保存的正式批次、初轮批次与预实验，先绘图，再生成报告并核对数字、图像链接和证据清单，不改写原始运行目录。在独立的 Python 3.10 及以上环境中安装绘图依赖（普通实验入口仍支持 Python 3.9）：

```sh
python3 -m venv .report-venv
source .report-venv/bin/activate
python3 -m pip install matplotlib==3.10.8
python3 -B scripts/figures.py --run runs/20261204-214936-formal-ytnyegx3 --out figure
python3 -B scripts/report_md.py --run runs/20261204-214936-formal-ytnyegx3 --figures figure --out 系统优化项目报告.md
python3 -B scripts/check_report_md.py --run runs/20261204-214936-formal-ytnyegx3 --figures figure --report 系统优化项目报告.md --out reproduction/markdown-report-recheck.json
```

若仅重新生成文字并核对，保留现有 `figure/`，执行最后两条命令即可，不需要安装 matplotlib。图表从四轮数据计算，并保留中位数、逐轮值与最小至最大范围。延迟直方图读取基线与 A 的全部原始成功请求，在统一对数分箱内先计算每轮占比，再对四轮等权平均。圆环图只用于表示人工设定的访问比例；CPU 仍用独立刻度的分面图，保留成本总量信息。

本机绘图使用 Codex 随附 Python：`/Users/wuzhixuan/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3`，matplotlib 3.10.8 及辅助依赖通过临时目录的 PYTHONPATH 提供；未改变性能实验的 Python 环境。中文字体使用本机 Hiragino Sans GB。其他 macOS 环境可以按上述命令使用虚拟环境。报告源材料须保留在项目中；从零构建的源码输入包只含实验资料，不含历史样本。改为分析其他批次时，还须复核定性叙述。

当前结果：HTML 基线→A 为 1,327→55,596 请求/秒（41.9 倍）；ZIP 基线→B 为 5,248→12,272 MiB/s（+133.8%），单位数据 CPU −56.3%。这些是保存批次的观察值，不是复现时必须达到的验收数字。`figure/manifest.json` 记录绘图输入、图中数值与图片哈希，`figure/report-facts.json` 记录报告事实、图片链接和证据哈希。检查器根据图表含义和实际内容核对，不要求固定的图表总数。完整检查结果保存在 `reproduction/markdown-report-validation.json`。

## 独立审计与交付

直接复算全部保存的请求样本，无需启动 Nginx：

```sh
python3 -B reproduction/independent_audit.py runs/20261204-214936-formal-ytnyegx3 --out reproduction/audit-copy.json
```

默认不访问历史记录中的绝对二进制路径。`saved_data_status` 表示保存数据是否通过，`binary_checks` 单独记录二进制核对情况；未提供或文件缺失为 `not_checked`。需要检查手头的构建产物是否与当时执行的文件相同时，可追加 `--nginx-binary 路径 --client-binary 路径`。指定文件哈希不符会保存失败原因并返回非零退出码。本轮复算结果在 `reproduction/portable-audit.json`，日志在同名 `.log`；旧的独立审计记录保留。

当前交付目录为 `Nginx_Project/`，用于提交到 GitHub，包含实现、固定官方资料包、新旧原始样本、审计、Markdown 报告与 `figure/` 配图；旧 Word 保存在历史目录。`build/` 和 `data/site/` 在准备步骤中生成。进入项目根目录后，运行 `./run.sh all --rebuild` 可重新完成实验；仅复算统计或生成报告不需要重跑性能测量。
