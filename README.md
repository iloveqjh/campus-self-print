# 校园自助打印

学生可以从网页或微信小程序选文件、核对打印稿与报价、提交订单并查询进度。管理员在网页查看打印点、任务及反馈。FastAPI 后端保留订单与执行记录，Windows 代理领取后端生成的最终 PDF，再提交给指定队列。默认演示使用模拟付款、模拟设备和三页样例。

## 网页版

选择 [三页样例 PDF](samples/demo-3-pages.pdf)，设置单双面、份数和页码。下单前可以检查最终打印稿，完成模拟付款后可在订单里查看代理回报。

![网页打印设置与三页样例预览](docs/images/web-print-preview.png)

管理工作台显示打印点、排队任务、订单和反馈。[用四张图走一遍网页流程](docs/WORKFLOW.md)，包括手机选文件、打印预览、进度与管理。

![打印管理工作台使用合成订单和模拟设备](docs/images/web-admin-overview.png)

## 微信小程序

在校园服务首页进入 **校园自助打印**，可选择样例、聊天文件或图片。在 **我的** 页面，开发版或体验版可打开打印和充电的只读管理演示。校园卡、水电等其余入口提供界面示例。

![微信小程序选文件、核对打印稿与报价、查看订单的流程示意](docs/images/mini-student-flow.png)

[小程序图解、订单状态和系统架构](docs/图解与流程.md) · [校园充电项目](https://github.com/iloveqjh/campus-ev-charging)

## 从源码启动

在 Windows 安装 Python 3.12 或更新版本、Node.js 22.12 或更新版本。从本目录运行 PowerShell。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup.ps1
.\.venv\Scripts\python.exe scripts/start.py
```

| 地址 | 用途 |
| --- | --- |
| [学生端](http://127.0.0.1:8010/) | 选择文件、预览、下单和查看进度 |
| [管理工作台](http://127.0.0.1:8010/admin) | 查看订单、设备和反馈 |
| [API 文档](http://127.0.0.1:8010/docs) | 查询服务接口 |

管理工作台密钥由首次启动生成，可在本机 `.local.env` 的 `ADMIN_TOKEN` 中查看。按 Ctrl+C 停止服务。办公文档预览需要 LibreOffice，可用 `PRINT_SOFFICE` 指定转换程序。

## 微信小程序本地联调

1. 完成上面的依赖安装，然后执行 `.\.venv\Scripts\python.exe scripts/start.py --mini-demo`。如已运行普通演示，先停止它，两个入口共用 8010 端口。
2. 在微信开发者工具中导入 `miniprogram`，普通编译后从校园服务首页进入 **校园自助打印**。仓库以游客项目配置交付。要验证涉及微信身份或请求来源的服务链路，在自己的开发配置填写授权的测试 AppID。
3. 点击 **用样例试印**。核对打印稿和报价，再完成模拟付款，在 **我的订单** 查看进度。要检查内嵌选件，从开发者工具打开 **选择本地文件**。
4. 用完按 Ctrl+C，或执行 `.\.venv\Scripts\python.exe scripts/stop_demo.py --mini-demo`。

## 可选的充电联调

打印网页、后台和小程序打印功能均可在本仓库独立启动。小程序自带充电子包和离线预览。要连接 8767 端口的充电模拟服务，将 [校园充电](https://github.com/iloveqjh/campus-ev-charging) 克隆到与本仓库同级的目录，按其 README 启动服务，然后在开发者工具中从首页进入 **新能源充电**。

如需让自动化测试直接启动隔离的充电服务，在打印项目目录里执行下列命令。测试自行启动回环端口和临时数据库。

```powershell
$env:CAMPUS_EV_TEST_ROOT = (Resolve-Path '../campus-ev-charging').Path
node --test 'miniprogram/tests/*.test.cjs'
```

[打印项目的测试命令和开发说明](docs/AI_GUIDE.md)

## 部署与开发

| 入口 | 内容 |
| --- | --- |
| [使用与部署](docs/DEPLOYMENT.md) | 局域网演示、Windows 设备与备份 |
| [打印点试点指南](docs/pilot-guide.md) | 首个点位、耗材估算、值班和现场验收 |
| [小程序接入](docs/学校小程序接入.md) | HTTPS 入口、身份和设备配置 |
| [支付配置](docs/PAYMENT_READINESS.md) | 微信商户、回调和对账 |
| [API 契约](backend/API_CONTRACT.md) · [代理说明](docs/agent.md) | 文件、报价、订单和设备回报 |
| [验收记录](docs/VALIDATION.md) · [开发日志](CHANGELOG.md) | 版本演进和测试范围 |
| [第三方声明](THIRD_PARTY_NOTICES.txt) | 使用的第三方组件许可证 |

此副本的验证使用本机模拟设备、合成文件及回环服务。部署时需按现场条件验收真实支付、手机登录与实体出纸。

## 许可证

项目源码采用 [MIT 许可证](LICENSE)。第三方组件适用各自的许可，见[第三方声明](THIRD_PARTY_NOTICES.txt)。
