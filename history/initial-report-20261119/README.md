# Nginx 静态文档服务的性能优化

在同一台 Mac 上，用 Nginx 提供 Python 3.13.5 官方 HTML 文档和原始离线 ZIP。网页预压缩用 `gzip_static`，静态文件发送用 `sendfile` 对照。正式批次包含四组、每组四轮、两类负载。报告和该批数据可以一起核对。

## 从准备到复现

环境为 arm64 macOS 26.3（25D125）、Apple M5（4 个性能核、6 个能效核，24 GiB 内存，接电）。实测使用 Apple clang 21.0.0、Python 3.9.6、系统 libcurl 8.7.1 和 zlib 1.2.12。需要 macOS Command Line Tools（`clang`、`make`、SDK）及 Python 3.9 或更新版本。实验和制图所需的 Python 模块来自标准库，PNG 由系统 `sips` 输出。

在“项目作业”目录执行以下命令。入口校验官方压缩包、按需编译项目内 Nginx 和客户端、生成 .gz，然后完成正确性检查、预热、正式计时、统计和制图。现有 `data/` 中已保留两份源压缩包，缺失时入口按 `plan.json` 下载并验证 SHA-256。

```sh
cd "$HOME/研一/系统优化/项目作业"
./run.sh all
```

每次输出到 `runs/<时间>-formal-<随机后缀>/`，终端打印实际路径。Nginx 使用 127.0.0.1:18765、全程同一 worker 数。端口已被占用时使用 `./run.sh all --port 18766`。每个实例在当次运行目录下拥有自己的配置、日志和 PID 文件，结束时由入口发送退出信号。编译只运行 configure 和 make，服务以当前账号前台管理。

可单独运行 `./run.sh prepare` 准备资料，或执行 `./run.sh pilot` 观察基线与 A+B。运行 `./run.sh serve AB` 后，用浏览器打开 [本地文档站](http://127.0.0.1:18765/) 查看文档或下载 ZIP，按 Ctrl+C 结束这个实例。

## 项目文件

| 路径 | 内容 |
| --- | --- |
| `run.sh`、`plan.json` | 统一入口、资料来源与校验和、负载和轮序 |
| `conf/` | `baseline.conf`、`A.conf`、`B.conf`、`AB.conf` 及共享配置、首页 |
| `scripts/` | 准备、服务启停、独立正确性检查、C/libcurl 压测与汇总制图源码 |
| `data/`、`build/` | 官方压缩包、发布文档和 .gz、项目内构建产物 |
| `实验设计记录.md` | 预实验测量、正式批次前确定的问题和方案 |
| `runs/` | 复测、正式批次及 `diagnostics/` 中的早期调试数据 |
| `系统优化项目报告.docx` | 可编辑的中文项目报告 |

Python 文档为 [Python 3.13.5 官方 HTML ZIP](https://www.python.org/ftp/python/doc/3.13.5/python-3.13.5-docs-html.zip)，15,243,970 字节。本地计算并固定的 SHA-256 为 `17730fdc552da6c36a6cdcc1c3bcc66478033f679a99921bd25d4ca5bdc4d4ec`。Nginx 使用 [官方 1.28.3 源码包](https://nginx.org/download/nginx-1.28.3.tar.gz)，构建选项和模块见各批的 `environment.json` 与 `build/nginx-build.log`。

## 核对报告和重算图表

报告引用 `runs/20261119-015858-formal-1nchmx32/`。其中 `metadata.json` 给出测量顺序和逐轮子路径，`preparation.json` 给出资料及预压缩成本，`verification.json` 给出响应头和校验值，每组 `verify/` 子目录保留展开配置和带发送路径的调试日志。逐轮原始输出位于 `raw/`，每类负载都有 `*.stdout.json`、`*.stderr.log` 和逐请求 `*.samples.csv.gz`。样本含延迟（纳秒）、HTTP 状态、数据量、连接建立次数以及 ZIP 响应与参考内容是否相符。

`rounds.csv` 是逐轮指标。`summary.csv` 列出每组每个指标的四轮中位数和最小至最大值，其中 `total_errors` 行的数值为总数。`paired.csv` 记录同轮两个条件的相对变化，`comparison.png` 是报告中的图。`audit.json` 记录从原始样本独立核对的数量。可从保存的原始数据重算到另一个新目录。

```sh
python3 -B scripts/results.py runs/20261119-015858-formal-1nchmx32 --out runs/recheck-01
```

网页测速按 4:3:2:1 访问四个固定页面，P95 按每轮成功请求的实际完成时间取最近秩。ZIP 按完整下载且与参考逐字节相同的有效负载计算 MiB/s。客户端计时前校验参考 ZIP 的 SHA-256，另外对四组各做完整响应 SHA-256 核验。两项负载均发送 `Accept-Encoding: gzip`，并复用各自预热时的四条连接。正式计时不写访问日志。客户端 CPU 百分比以单核为 100%，线程最高值可用于观察客户端余量。

## AI 辅助和工具

使用 OpenAI Codex 桌面端（GPT-6 系列）辅助设计对照实验、实现脚本和配置、阅读官方资料、检查原始结果以及撰写中文报告。性能样本来自本机 Nginx 和原生 Clang 编译的 libcurl 客户端。Word 使用 python-docx 1.2.0 生成，并用 Codex 自带的 LibreOfficeDev 26.8 和本机中文字体渲染检查。复现实验和重算图表只需上面的 macOS 环境。
