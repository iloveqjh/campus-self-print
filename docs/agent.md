# Windows 打印代理与模拟设备 · V1.0 候选

代理使用 Python 标准库，无需额外安装依赖。默认 `simulator` 模式会真实注册设备、领取后端任务、下载并验证最终 PDF、回传执行事件，**不会向真实打印机提交任何作业**。学生端应将其显示为“模拟完成”，不能显示为已经实际出纸。V1.0 候选保留原任务协议，新增重连、长任务心跳和受保护的本地文件清理；没有增加未经实测的实际出纸探测。

## 本地启动

项目根目录的一键启动器会读取 `.local.env` 并同时启动后端、前端与模拟代理。单独调试代理时，在项目根目录使用与后端相同的 `AGENT_TOKEN`（未设置时使用 `ADMIN_TOKEN`）：

```powershell
$env:PRINT_API_URL = 'http://127.0.0.1:8010'
$env:PRINT_AGENT_MODE = 'simulator'
# PRINT_AGENT_ID 可以省略，由首次运行生成并持久保存。
# AGENT_TOKEN 使用 .local.env 中已有的值，请勿提交或外传。
python -m agent.main
```

`python -m agent` 是同等入口。`--once` 会注册、发送心跳、处理最多一项任务后退出；没有任务时正常退出。`python -m agent --inspect` 仅查看本地执行状态，不联网、不打印、不要求令牌。

## 配置

| 环境变量 | 默认值 / 用途 |
| --- | --- |
| `PRINT_API_URL` | 独立代理的历史默认值为 `http://127.0.0.1:8000`；候选版启动器自动传入 `http://127.0.0.1:8010`，手动启动请显式设置 |
| `AGENT_TOKEN` | 首选代理认证令牌，与后端一致 |
| `ADMIN_TOKEN` | 仅在未配置 `AGENT_TOKEN` 时使用 |
| `PRINT_AGENT_ID` | 未指定时首次生成并持久化，启动器沿用已有身份 |
| `PRINT_AGENT_NAME` | `本地模拟打印机` |
| `PRINT_AGENT_MODE` | `simulator`；实机适配为 `windows` |
| `PRINT_AGENT_STATE_DIR` | `agent/.state`；执行记录及下载 PDF 私有存储目录 |
| `PRINT_AGENT_POLL_SECONDS` | `3`；轮询间隔，至少 0.1 秒 |
| `PRINT_SIMULATION_SECONDS` | `1`；模拟执行时间，允许 0～60 秒 |
| `PRINT_PRINTER_NAME` | 必须人工指定的 Windows 打印机名称 |
| `PRINT_SUMATRA_PATH` | 用户自行安装的 `SumatraPDF.exe` 绝对路径 |
| `PRINT_REAL_PRINT_ENABLED` | 默认关闭；仅精确等于 `1` 才允许实机提交 |
| `PRINT_TIMEOUT_SECONDS` | `90`；实机执行器进程超时 |
| `PRINT_REQUEST_TIMEOUT_SECONDS` | `15`；一次网络请求/流读取的超时 |
| `PRINT_DOWNLOAD_TIMEOUT_SECONDS` | `120`；下载总时限；单次阻塞读取仍受请求超时约束 |
| `PRINT_DOWNLOAD_ATTEMPTS` | `3`（1～5）；仅在提交前对临时网络故障重试下载，不重试打印 |
| `PRINT_MIN_FREE_BYTES` | `67108864`；下载时保留的最小磁盘余量（64 MiB） |
| `PRINT_HEARTBEAT_SECONDS` | `10`；独立心跳间隔，长时间下载/执行时仍继续发送 |
| `PRINT_RECONNECT_INITIAL_SECONDS` | `1`；自动重连首次等待，带小幅随机抖动 |
| `PRINT_RECONNECT_MAX_SECONDS` | `60`；指数退避等待上限 |
| `PRINT_PDF_RETENTION_HOURS` | 未设置时使用后端心跳策略，旧后端默认 24 小时；设置后显式覆盖 |

同一状态目录只能运行一个代理。已有状态库时不能修改 `PRINT_AGENT_ID`。不要把相同身份复制到多台电脑或不同状态目录。`agent/.state` 已排除版本控制；其中有最终 PDF、租约和执行记录，须保留在受控电脑，不得上传为演示素材。不能通过删除状态库“解决”重复打印问题。

## 持续运行与重新连接

普通模式启动后，注册失败、后端重启、网络超时或回报中断会进入有上限的指数退避，继续尝试注册和连接，不退出去触发任务重印。每次重连沿用原代理身份、执行记录及事件编号。`--once` 是调试模式，遇错立即返回非零退出码，不做无限重连。配置错误、身份冲突或执行库损坏仍会明确停止，避免忽略本地执行证据。

每次进程启动只做一次恢复检查；暂时断网后的重新注册不等同于代理进程重启，不会反复改写正在处理的任务。长任务期间由独立线程发送心跳，线程使用单独网络连接且不操作 SQLite。心跳失败不会重复启动正在提交的作业。常规启动器可以在后台运行此代理；本实现没有自动安装 Windows 系统服务或修改开机启动项。

## 本地文件清理

下载前检查可用空间，读取服务端文件长度时再次检查，流式写入期间持续保留磁盘余量。临时网络故障仅在尚未尝试提交且租约有效时重试下载，默认最多三次，每次受总时限约束；超过次数则明确失败。权限拒绝、磁盘不足和内容校验失败不会当成网络错误重试。失败时不提交打印，并清除本次 `.part` 半成品。进程意外消失留下的半成品，仅在下次启动且已持有单实例锁时清理；只匹配代理自身的 64 位摘要文件名，不扫描或删除其他目录文件。

已下载的 PDF 必须同时满足以下条件才会过期删除：本地执行已结束；该执行全部 outbox 事件已被服务器确认接收；服务器状态为 `simulated/completed/failed/cancelled/expired`；从服务器确认该状态起已达到保留时长。重复同步相同状态不会无限延后到期时间。执行中、未上报、仅 `submitted` 或仍 `needs_confirmation` 的文件始终保留。

代理通过心跳同步人工核实后的服务器状态，所以已提交/待确认任务须先在后台明确核实，再进入保留期。旧后端不提供状态同步时，代理保守保留这些文件。清理只删除对应 PDF，并写入删除时间；SQLite 执行记录、任务身份、租约与事件/outbox 历史不会删除。磁盘已经不足以写入执行数据库时代理会停止，需要管理员检查空间和已有任务，不能清空记录后重启来规避保护。

## 实机适配边界

Windows 适配器需要在部署电脑安装打印机驱动和 SumatraPDF、核对实际 Windows 队列，并明确启用实机模式与提交开关。后端拒绝将模拟付款订单派发给 Windows 设备。本地开发和自动化测试使用模拟或进程替身，历史单页实印及现场验收范围见 [验收记录](VALIDATION.md)。

执行器使用参数数组和 `shell=False` 调用指定程序，明确指定打印机、份数、长边/短边双面或单面、黑白、A4、缩放及逐份整理。不使用系统默认打印机。服务端已经生成选页后的最终 PDF，代理只接受 `page_range='all'`，避免再次选页造成预览与实际输出不同。

命令参数依据 [SumatraPDF 官方命令行文档](https://www.sumatrapdfreader.org/docs/Command-line-arguments)。该文档也说明：进程成功退出无法报告作业提交后发生的缺纸、离线等驱动/队列问题。因此返回码 0 仅回报 `submitted`，**不回报真实打印完成**；真实取件、缺纸、卡纸和作业是否全部出纸仍需现场验收及后续状态采集。未捕获 Windows spooler job ID，不伪造作业编号。

## 任务与状态约定

所有请求使用 `Authorization: Bearer <token>`。本机地址不经过系统 HTTP 代理；代理拒绝 API 重定向和其他源的下载地址，避免向其他服务器转发认证信息。

| 请求 | 内容 |
| --- | --- |
| `POST /api/agent/register` | `agent_id,name,printer_name,mode`；保存返回的 `device_id` |
| `POST /api/agent/heartbeat` | 原身份字段，以及可选执行诊断及状态同步字段 |
| `POST /api/agent/tasks/claim` | 同上；返回 `{task:null}` 或租约任务 |
| `GET task.download_url` | 下载服务端最终 PDF，校验任务给出的 SHA-256、PDF 文件头和 100 MiB 上限 |
| `POST /api/agent/tasks/{id}/report` | `agent_id,execution_id,lease_token,event_id,status,message,simulation` |

任务包含 `id`（订单 ID）、`execution_id`、`lease_token`、`lease_expires_at`、`download_url`、`sha256` 和 `settings`。设置为 `copies`（1～100）、`duplex`（布尔值，true 为长边翻转）、`page_range='all'`、`paper='A4'`。本地执行器也支持 `simplex/duplexlong/duplexshort` 枚举，当前学生端只发送布尔值。

新增心跳请求字段为 `active_execution_id`、`phase`、`last_error`、`outbox_pending`、`mode`，以及至多 100 项 `tracked_execution_ids`。执行阶段会明确显示注册、领取、下载/下载重试、准备、提交、回报、空闲或重连；`last_error` 保留最近一次错误，供后台排查，并不等同于作业实际失败。响应可提供 `retention.completed_pdf_hours` 及 `execution_statuses`（仅该代理/设备所属执行的服务器状态）。没有新增字段的旧版响应仍可使用；任务领取及回报字段保持兼容。

领取租约当前固定 10 分钟；心跳不续租。代理在准备前与系统提交前都核对租约。`running` 必须成功回报且服务端响应实际状态为 `running` 后才能开始执行；仅仅接收一条晚到事件不构成执行许可。后端到期不重派，晚到事件保留为核对证据，已转入待确认的任务不能被晚到成功回报自动覆盖。

SQLite 使用完整同步提交，先保存“即将提交”再启动执行器。执行结果和待回报事件在同一事务保存，事件编号在网络重试中保持不变：

- 默认模拟成功：`completed` 且 `simulation=true`，后端订单显示 `simulated`。
- 实机进程成功：`submitted`，尚未确认出纸。
- 下载、校验、配置或租约在提交前失败：`failed`，未尝试打印。
- 执行超时、提交后异常或非零返回码：`needs_confirmation`，禁止自动重印。
- 重启时曾进入“即将提交”的任务：`needs_confirmation`。
- 重启时尚未尝试提交的任务：本次执行转为 `failed`，不自动重新执行。
- 结果回传断网：只重发持久化事件，不再次调用打印执行器。
- 同执行编号再次派发、或同订单换了执行编号：不再次打印；后者进入人工确认。

授权补打必须由后端创建关联原订单的**新订单及新 `task_id`**。这种新任务可正常执行并独立审计；原订单仅更换 `execution_id` 仍会被拒绝。代理没有清除历史后强制重印的命令。

## 验证

在项目根目录运行：

```powershell
python -m unittest discover -s agent/tests -v
```

当前 34 项测试覆盖原有防重复与恢复契约，以及首次启动离线退避、回报中断后重新注册、长任务独立心跳、提交前有界网络下载重试、下载总时限、磁盘不足、数据库打开前半成品清理、未回报/待确认文件保护、服务器确认后的过期清理、保留策略覆盖及新订单补打边界。SumatraPDF 调用使用替身，测试不会启动该程序或消耗纸张。
