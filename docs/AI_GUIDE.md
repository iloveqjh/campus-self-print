# 给 AI 的工程导读

这是校园自助打印的微信小程序版。改动一般会沿着「原生小程序 → FastAPI → SQLite 与文件存储 → Windows 代理」进入实际业务。Vue 管理端和内嵌选件网页同属本仓库。

## 从哪读代码

| 问题 | 首要入口 |
| --- | --- |
| 导入、环境和启动地址 | [README](../README.md)、[小程序入口配置](../miniprogram/app.js)、[环境切换](../miniprogram/campus-print/config.js)、[模拟启动器](../scripts/start.py) |
| 扫码、选件、预览、报价、提交订单 | [页面入口](../miniprogram/app.json)、[打印页控制流程](../miniprogram/campus-print/pages/print/index.js)、[请求与会话](../miniprogram/campus-print/utils/api.js) |
| 原订单进度、反馈、老师管理 | [订单页](../miniprogram/campus-print/pages/orders/index.js)、[老师管理页](../miniprogram/campus-print/pages/admin/index.js)、[授权实现](../backend/app/mini_admin.py)、[反馈实现](../backend/app/print_feedback.py) |
| 手机本地选件 | [小程序承载页](../miniprogram/campus-print/pages/local-upload/index.js)、[内嵌网页](../frontend/public/mini-local-upload/upload.js)、[票据与上传](../backend/app/mini_local_upload.py) |
| 后端路由与存储 | [应用入口和路由](../backend/app/main.py)、[API 契约](../backend/API_CONTRACT.md)、[选页和报价](../backend/app/domain.py)、[文档校验与转换](../backend/app/uploads.py)、[迁移](../backend/app/migrations.py) |
| 真实微信支付与本地模拟 | [付款账务和派发条件](../backend/app/native_checkout.py)、[微信网关](../backend/app/payments_gateway.py)、[模拟收银](../backend/app/mock_cashier.py) |
| 网页管理与设备执行 | [Vue 应用](../frontend/src/App.vue)、[管理页面](../frontend/src/AdminView.vue)、[代理实现](../agent/campus_print_agent.py)、[代理状态约定](agent.md) |

## 改动时保留的不变量

- 小程序模拟模式只允许已确认的开发者工具和回环地址。配置了宿主登录钩子时优先使用宿主身份。切换账号及时清理原文件、报价、订单与尚在等待的异步响应。
- 本地选件票据短时有效。取回结果必须匹配发起上传的会话、票据与文件。网关部署按[接口清单](学校小程序接入.md)区分公开、小程序、管理与代理路径。
- PDF 选页和报价由后台生成。引用同一份最终 PDF 进行用户预览和设备执行。更改页码、份数、单双面时重新报价。
- 用户付款返回只触发原单查询。后端核验支付结果和金额后才派发。重复通知、补查和重试依靠服务端持久状态保持幂等。
- Windows 代理通过租约领取任务。下载稿校验、执行状态和回报有持久记录，提交不明时人工核实。出纸、补打、工单和退款分别保存状态。
- 新订单和补打使用当前通用编号。已有数据库订单号保持原值，历史恢复码按现有校验兼容。修改恢复流程时覆盖旧码、轮换与跨浏览器订单权限。
- 用本地样例复现和截图，学校身份、真实账号、支付凭据、打印文件和运行数据应留在各自部署环境。

## 怎么验证

根目录执行以下命令。现有 Windows 环境已安装 Python、Node.js 时可直接使用对应入口。

```powershell
.\scripts\setup.ps1
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest backend/tests agent/tests -q
node --test 'miniprogram/tests/*.test.cjs'
npm --prefix frontend run build
```

小程序主包和分包编译用例依赖微信开发者工具的 `wcc`、`wcsc`。非默认安装位置用 `WECHAT_COMPILER_DIR`。Office 用例用 `PRINT_MINI_TEST_DOC`、`PRINT_MINI_TEST_DOCX` 指向合成文档，用 `PRINT_SOFFICE` 指向 LibreOffice。省略相应依赖时检查用例退出报告中的跳过数。

默认测试覆盖打印系统和充电小程序页面。要额外让测试启动充电服务，设置 `CAMPUS_EV_TEST_ROOT` 为 [校园充电仓库](https://github.com/iloveqjh/campus-ev-charging) 的本地路径，例如同级的 `../campus-ev-charging`。测试使用 PATH 中的 Python，可通过 `EV_TEST_PYTHON` 更换解释器。

按改动入口查看具体用例，例如 [学生链路](../miniprogram/tests/print-flow.test.cjs)、[宿主换号](../miniprogram/tests/host-account.test.cjs)、[本地内嵌选件](../miniprogram/tests/local-upload.test.cjs)、[微信支付与恢复](../backend/tests/test_mini_wechat_recovery.py)和[代理回报](../agent/tests/test_agent.py)。

需要实际操作时用 README 的回环模拟入口。记录本机测试、模板编译、官方模拟器、安卓或 iPhone 真机、学校网络、真实交易和现场出纸各自的证据。项目演进见[开发日志](../CHANGELOG.md)，已核验范围见[验收记录](VALIDATION.md)。
