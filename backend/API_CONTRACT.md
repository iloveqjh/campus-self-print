# Campus Print 1.0.0-rc.3 HTTP contract

All paths below use `/api`. New deployments default to simulated payments and print jobs. A simulated order cannot target a Windows printer. The physical pilot and real WeChat channel have separate enablement and authorization. Hardware validation remains a manual, order-level confirmation. Existing V0.1 routes remain available.

## Authentication and guest recovery

Students send `X-Session-Token` with a locally generated UUID. Administrators send `Authorization: Bearer ADMIN_TOKEN` (or `X-Admin-Token`). Agents send their separate bearer `AGENT_TOKEN`. Tokens and recovery codes must not appear in URLs or logs.

* `POST /guest/session`: no body; first call associates the browser session with a guest and returns `{guest_id,recovery_code,created:true}`. Repeated calls return `recovery_code:null,created:false`. Existing V0.1 ownership is retained.
* `GET /guest/session`: `{guest_id,created_at}` for an initialized browser, otherwise 404.
* `POST /guest/recover {recovery_code}`: validates the separately generated `CPG1-...` 256-bit secret (existing recovery credentials remain valid), then maps the current browser token to that guest. Response `{guest_id,recovered:true}`. Do not replace browser state before successful validation. A recovery secret authorizes access to that guest's orders and files; order numbers alone never do.
* `POST /guest/recovery/rotate`: authenticated browser; returns a fresh `{guest_id,recovery_code}` and invalidates the previous recovery code. Server stores only SHA256 hashes of browser tokens and high-entropy recovery codes.

In school Mini Program mode, student file and order requests use a printing token issued by the server.

* `GET /mini/capabilities` returns `{school_payment_available,simulation_available,wechat_login_available}`.
* `POST /mini/wechat/session {code}` exchanges a fresh `wx.login` code through WeChat and returns `{token,account_key,expires_in,expires_at}`. The account key is stable per WeChat AppID and identifies the current account in the client. Use the token with `X-Session-Token`. The response contains no WeChat identity or session key.
* `POST /mini/host/session {subject}` remains available for an authenticated school backend using its bridge credential. The browser guest and local simulator endpoints remain separate from school Mini Program login.

## Files, pricing, settings

* `POST /files` accepts PDF and supported images (JPEG, PNG, WebP, BMP and single-image TIFF). With LibreOffice available, it also accepts Word 97–2003 DOC, DOCX, XLSX, PPTX, ODT, ODS, ODP and TXT. It retains the uploaded filename and returns the metadata of the printable PDF. The file preview and quote endpoints use the generated PDF for pagination and page selection.
* `GET /file-policy` returns the retention policy, available `upload_extensions`, `max_upload_bytes`, and `office_conversion_available`.
* `GET /files/{id}` returns `{id,name,page_count,size_bytes,sha256,converted_to_pdf,preview_url}` for draft recovery. Deleted or missing files return 410. Another guest's file returns 404.
* `GET /settings`: `{quote_minutes,unpaid_minutes,held_hours,payment_mode:'simulated',physical_printing_verified:false,max_upload_bytes,max_pages}`.
* `GET /admin/settings`, `PUT /admin/settings {quote_minutes:1..1440,unpaid_minutes:1..1440,held_hours:1..168}`. Changes affect new quotes/orders/paid holds; existing snapshots retain their expiration.
* `GET /pricing` and `/admin/pricing`; `PUT /admin/pricing {simplex_cents,duplex_cents}`; integer cents per printed face, both positive. Existing quote/order price snapshots do not change.
* `PUT /admin/devices/{id} {name,location,paused}` edits the print-point display and accepting state. `/pause` remains available. Agent reconnect must not overwrite these administrator display values.

## Orders and queries

`GET /orders`, `GET /admin/orders` accept `q,status,device_id,payment_status,from_date,to_date,page=1,page_size=10` (max 100). Dates are `YYYY-MM-DD` in Asia/Shanghai and both endpoints return `{orders,page,page_size,total,pages,stats}`. Search is literal substring of order number or filename. `stats` uses all filtered rows, never just the current page: `order_count,paid_amount_cents,active_count,queued_count,attention_count,reprint_count`.

`GET /admin/overview` accepts the same filters and returns `{stats,devices,recent_orders}`. CSV: `GET /admin/orders/export.csv` with the same filters, authenticated fetch; UTF8 BOM, all matching records, spreadsheet formula injection escaped.

New order fields: `expires_at,parent_order_id,reprint_reason,charged_amount_cents,nominal_amount_cents,payment_provider`. `amount_cents` is the charged amount (zero for authorized replacement); nominal price remains visible separately. Details include `events` and `tickets`. Existing upload/quote/create/pay/release/cancel endpoints remain compatible. New terminal print status `expired`: unpaid expiration closes the mock payment; a paid held expiration records a simulated refund. Queued/leased/running orders are never silently expired/reissued.

`POST /admin/orders/{id}/reprint {reason,device_id?,idempotency_key}` creates a NEW quote/order/task ID linked by `parent_order_id`, already simulated-paid with zero additional charge. `reason` is 3–500 trimmed characters; `idempotency_key` is 16–100 chars (UUID recommended), must be retained for retries. Allowed only for previously simulated-paid original/replacement orders whose status is `failed`, `simulated`, or `completed`. `submitted` and `needs_confirmation` require explicit manual resolution first. Missing PDFs return 410. Physical devices are rejected. Audit records reference both orders.

## Feedback tickets

* `POST /orders/{id}/tickets {category,description}` returns a ticket. Category: `printing|payment|document|other`; description 3–1000 trimmed chars. Only the owner may submit.
* `POST /mini/orders/{id}/feedback {reason}` accepts `no_output|partial|quality` for eligible paid or authorized orders owned by the current student. It returns `{status,reason}` with status `open|resolved`. Duplicate submissions return the original feedback and never dispatch a replacement or start a refund. Unpaid or unfinished orders cannot open new feedback.
* Student order responses include `feedback` (null or the same status/reason pair), `feedback_allowed` and `device_location`. The order list accepts device and status filters for returning to an in-progress order from the scanned point.
* `GET /tickets`, `GET /admin/tickets`: `status,q,page,page_size` -> `{tickets,total,page,page_size,pages}`. Student results restricted to own tickets. Tickets include `order_number,file_name,device_name,device_location,category,description,status,resolution,created_at,updated_at`. The web admin filter `status=pending` includes both open and in-progress tickets.
* `GET /admin/tickets/{id}`.
* `POST /admin/tickets/{id}/resolve {status,resolution}`; status `in_progress|resolved|closed`, resolution 3–1000 trimmed chars, audit always recorded. Resolution is visible to the student; do not put private internal credentials in it.

## Agent additions

Heartbeat accepts optional `active_execution_id,phase,last_error,outbox_pending,mode,tracked_execution_ids` (max 100). Response preserves `{ok,paused,server_time}` and adds `{retention:{completed_pdf_hours:24},execution_statuses:{execution_id:server_print_status}}`, restricted to the authenticated agent/device association. Existing registration/claim/report contracts remain compatible. Simulated-paid tasks are claimable only by simulator devices. Lease expiry means `needs_confirmation`, never automatic reprint. A valid late report is audited and accepted without changing a terminal/uncertain result. Agent must check returned `print_status==='running'` before physical submission.

## Additive database migration

V0.1 tables are retained. `PRAGMA user_version=3`. New columns: `files.deleted_at TEXT`; `orders.expires_at TEXT,parent_order_id TEXT,reprint_reason TEXT,reprint_key TEXT,charged_amount_cents INTEGER,payment_provider TEXT DEFAULT 'simulated'`; `devices.active_execution_id TEXT,last_phase TEXT,last_error TEXT,outbox_pending INTEGER DEFAULT 0`.

New tables:

```sql
app_settings(id INTEGER PRIMARY KEY CHECK(id=1), quote_minutes INTEGER, unpaid_minutes INTEGER, held_hours INTEGER, updated_at TEXT)
guests(id TEXT PRIMARY KEY, owner TEXT UNIQUE, recovery_hash TEXT UNIQUE, created_at TEXT, last_seen TEXT)
guest_sessions(token_hash TEXT PRIMARY KEY, guest_id TEXT REFERENCES guests(id), created_at TEXT, last_seen TEXT)
tickets(id TEXT PRIMARY KEY, order_id TEXT, owner TEXT, category TEXT, description TEXT, status TEXT, resolution TEXT, created_at TEXT, updated_at TEXT)
```

`orders.reprint_key` has a unique partial index for non-null keys; legacy charged amounts are backfilled from quote snapshots. Maintenance owns its separate `maintenance_settings` table and `/admin/maintenance/*` routes through `install_maintenance(app, storage, database, require_admin)`. It owns backup/cleanup and the data lock; application code never performs live database restore.

## rc2 scan entry and deployment configuration

* `GET /print-points` -> `{devices:[public_point]}`. Only display/location/operational state and service capabilities are included; no agent diagnostics or credentials.
* `GET /print-points/{device_id}/entry` -> `{device,entry_path:'/?device=ID',entry_url:string|null,available,unavailable_reason}`. The entry identifies one device, never a user or an order credential. `accepting` means accepting queued simulated orders; `available` additionally requires an online device. Capabilities: `{paper:'A4',color:false,duplex:true,formats:['pdf'],execution:'simulator'|'windows',physical_verified:false}`.
* `GET /admin/deployment`, `PUT /admin/deployment {public_base_url}`. Empty means unconfigured. Only an origin is accepted; reject credentials, query, fragment, non-root paths, controls, backslashes, invalid hosts/ports. Public origins require HTTPS; HTTP is allowed only for localhost, loopback and RFC1918/ULA private IP test addresses. Configuration performs no deployment, network reachability test, listener change, or firewall change.

## rc2 narrowly scoped checkout sharing

* Owner `POST /orders/{id}/checkout-sessions {ttl_minutes?:10}` (1–30 min), only a valid unpaid simulated order. Expiry is capped by the order's own deadline. Each creation revokes older active sessions. Returns `{session_id,token,checkout_path:'/checkout#TOKEN',checkout_url:string|null,expires_at,payment_mode:'simulated',real_payment_available:false}`. Token is a 256-bit random secret, stored only as SHA256. Lost creation responses require generating a new session; the server cannot redisplay old raw tokens.
* Owner `GET /orders/{id}/checkout-sessions` -> `{sessions:[{id,session_id,created_at,expires_at,revoked_at,paid_at,status}]}`; no raw token/hash. Status `active|paid|expired|revoked|closed`.
* Owner `POST /orders/{id}/checkout-sessions/{session_id}/revoke` is idempotent and returns the metadata. It does not cancel or refund a paid order.
* Cross-device `GET /checkout` and `POST /checkout/pay-simulated {idempotency_key:UUID}` use **only** `Authorization: Checkout TOKEN`. Do not initialize guest identity or transmit a guest/admin credential in this view. Do not put the checkout token into a request URL, query parameter, persistent browser storage, telemetry, or an external QR service. UI reads the fragment, immediately removes it with `replaceState`, and keeps the token in component memory.
* Both checkout endpoints return exactly the minimum payment view: `{order_number,device_name,amount_cents,currency,payment_status,order_status,session_status:'active'|'paid',expires_at,simulation:true,payment_mode:'simulated',real_payment_available:false}`. No filename, file link, owner, guest recovery code, or order object is disclosed. The token cannot authorize ordinary file/order/admin routes.
* Unknown, revoked, expired or cancelled-order sessions return the same 410 message. Query-carried credentials are rejected. All checkout responses, including errors and owner creation responses, use `Cache-Control:no-store` and `Referrer-Policy:no-referrer`. Poll approximately every 3 seconds; reads are limited to 60/min per session, confirmation attempts to 20/min, creation to 10/min per owner. 429 includes `Retry-After`.
* Owner and cross-device confirmation share one `BEGIN IMMEDIATE` transition. Concurrent/repeated confirmations cannot duplicate payment events or enqueue the task twice. Cancellation/expiry prevents later confirmation; simulated payment cannot target a physical printer. Browser return URLs never confirm payment. Non-simulated provider states are excluded from simulation confirmation/cancellation/expiry/claim logic.

## rc2 full simulated refund records

* Admin `POST /admin/orders/{id}/refund-simulated {reason:3..500,idempotency_key:UUID}` -> `{id,order_id,provider:'simulated',status:'simulated_refunded',amount_cents,reason,source,created_at,idempotency_key}`. One full refund maximum per order; retry with the same key returns the same record. A different key after refund is rejected.
* Allowed only after confirmed simulated payment. Zero-price replacement orders cannot be refunded. `leased|running|submitted|needs_confirmation` are rejected pending an explicit resolution. Held/queued refunds atomically cancel the unexecuted task under the same claim transaction lock. Finished orders retain their print result. Checkout sessions are revoked.
* `GET /admin/refunds?q=&page=&page_size=` returns `{refunds,total,page,page_size,pages}`; records include `order_number`. Owner order details include `refunds`. Students can still cancel their unexecuted held orders, but cannot refund a finished order themselves.
* Expiration/cancellation also records a distinct simulated refund, and migration backfills pre-rc2 historical simulated refunds without repeating any financial action. Statistics add `refunded_amount_cents`; `paid_amount_cents` continues to represent the remaining simulated paid amount.

New rc2 tables (additive, `user_version=3`):

```sql
deployment_settings(id INTEGER PRIMARY KEY CHECK(id=1), public_base_url TEXT, updated_at TEXT)
checkout_sessions(id TEXT PRIMARY KEY, order_id TEXT, owner TEXT, token_hash TEXT UNIQUE, created_at TEXT, expires_at TEXT, revoked_at TEXT, paid_at TEXT, last_used_at TEXT)
checkout_receipts(id TEXT PRIMARY KEY, session_id TEXT, order_id TEXT UNIQUE, idempotency_key TEXT UNIQUE, created_at TEXT)
refunds(id TEXT PRIMARY KEY, order_id TEXT UNIQUE, provider TEXT, status TEXT, amount_cents INTEGER, reason TEXT, source TEXT, idempotency_key TEXT UNIQUE, created_at TEXT)
```

The gateway-owned `install_payment_readiness(app, require_admin)` exposes public `/payment-capabilities` and protected `/admin/payment-readiness`. Live merchant verification remains false; these endpoints do not initiate a charge or treat mock payment as a real transaction.

## Physical printing and Native payment

* `GET /physical-trial` returns device readiness in `available` and the selectable services in `free_print_available` and `real_payment_available`. `paid_print_required` remains true in live mode even when checkout is temporarily unavailable. It also returns `enabled`, `device_id`, `device_name`, `online`, `paused`, `physical_ready`, `reason`, `reason_code`, `max_pages`, `max_copies`, and `amount_cents:0`. `reason_code` is one of `disabled`, `unconfigured`, `agent_missing`, `agent_offline`, `agent_paused`, `agent_not_ready`, or `available`. The public point list and `entry.device` expose `physical_trial_enabled`, `physical_trial_available`, `free_print_available`, and `real_payment_available`. The original point-level `accepting` and `available` fields describe the simulated service.
* New orders accept regular browsers. `POST /orders` accepts `payment_provider:'simulated'|'trial'|'wechat_native'`, defaulting to `simulated`. The free physical service uses `trial`, an existing authenticated quote with standard page range, sides and copies, and the designated Windows point. It creates a `queued` order with `payment_status:'not_required'`, zero charge and `release_mode:'immediate'`. A quote remains single-use. Business-state conflicts use HTTP 409. If `WECHAT_PAY_LIVE_ENABLED=1`, the server rejects new free orders even when payment readiness checks fail. The configured physical agent still serves verified paid orders.
* New free orders have no daily quota or review step. Directly queued orders follow the normal queue lifecycle and do not receive the old 15-minute approval deadline. Quotes still expire before ordering and claim leases still expire during execution. The previous `PRINT_TRIAL_AUTO_RELEASE` flag and the legacy `trial_request` request field have no effect. The status endpoint retains neutral legacy values for `approval_required`, `wechat_only`, `browser_allowed`, `browser_block_reason`, and `daily_limit_used` for cached clients.
* Historic `awaiting_trial_approval` orders keep their status and original rules. `POST /admin/orders/{id}/trial-decision {decision:'approve'|'reject',reason}` requires a trimmed 3–500 character reason and administrator authorization. Approval rechecks the point, queue, file and the historical order's scope, then queues it. Rejection cancels it. Repeating the same decision returns the existing result. Historic pending and authorized orders honor their stored expiration. Students can cancel unclaimed free orders. Order details include `trial_decision`.
* `PRINT_PHYSICAL_TRIAL=1`, a designated `PRINT_TRIAL_AGENT_ID`, and an independent `PRINT_TRIAL_AGENT_TOKEN` are required for physical dispatch. The token must differ from both the ordinary agent and admin tokens. Windows agent registration and heartbeat add `physical_ready:true` after local configuration. A healthy connected device with a different identity stays out of this pilot. Each physical order pins both the authorized agent and the Windows queue name, which are checked at claim, document download, and authorization to start.
* Physical task claims reuse the same lease and event protocol, with `simulation:false`. A Windows `submitted` report records the handoff to the driver and lets the next task be claimed. `POST /admin/orders/{id}/resolve` records manually confirmed output as `completed` or records failure. A superseded lease or uncertain execution cannot print again automatically. Mock checkout, mock refunds, mock reprints, and device mode changes cannot bypass this policy.
* Offline recovery cancels waiting and unclaimed trial jobs and preserves in-flight work for manual verification. It clears physical readiness, revokes old checkout tokens, and quarantines pending or incomplete Native transaction records for reconciliation.
* `wechat_native` requires the same authorized physical target and the configured formal HTTPS origin from the Native readiness service. Its order starts at `awaiting_payment`. Only a server-verified, matching `wechat_paid` record can authorize physical dispatch. When the physical target is lost, an already-paid order keeps the payment and goes to manual review. Native endpoints are `/payment/wechat-native/capabilities`, `/orders/{id}/payment/wechat-native` (GET/POST), `/orders/{id}/payment/wechat-native/reconcile` (POST), and `/payment/wechat-native/notify` (processor webhook). Existing simulated payment routes do not handle real transactions.
* `wechat_mini` uses the same physical target and signed notification endpoint, with the separate JSAPI payment channel. It requires a school WeChat login, the configured HTTPS origin, explicit Mini Program payment enablement, and the same school and merchant AppID. `/mini/capabilities` reports the channel, and each `/print-points` device reports `mini_payment_available` independently of web Native availability.
* A student creates one onsite, immediate-print `wechat_mini` order through `POST /orders`. `POST /mini/payment/{id}` takes a fresh WeChat login `code` and exchanges it on the server to check the order's payer. Only this request may return `payment_parameters` for the cashier. `GET /mini/payment/{id}` reads status, and `POST /mini/payment/{id}/reconcile` checks signed payment evidence. `POST /mini/payment/{id}/close` queries the original intent before closing a verified unpaid transaction. All four operations require the owning session.
* The shared callback and signed query verify the original transaction's channel and payer in addition to the merchant, AppID, amount and order. Pending Mini Program transactions receive a bounded background query when a callback is missed. Only the first verified payment can queue the physical job. Each order keeps its original transaction number if prepay submission times out.
* `GET` and `PUT /admin/deployment` also return `effective_base_url` and `address_source:'configured'|'lan'|'none'`. An explicit stored URL wins. With no stored URL, a launcher-provided HTTP RFC1918 IPv4 address may be used for share links. Native readiness looks solely at the stored formal HTTPS origin.

Additive physical fields are `devices.physical_ready`, `orders.physical_agent_id`, `orders.physical_printer_name`, and `trial_decisions(order_id, decision, reason, decided_at)`. The pinned agent ID and queue fields stay private in order responses.

## 微信小程序老师管理

所有路径以 `/api/mini/admin` 开头。学校部署使用 `X-Session-Token` 中的有效微信打印会话。本机演示环境可以使用已登记的演示会话体验模拟点的管理流程。

| 请求 | 返回或操作 |
| --- | --- |
| `GET /access` | 返回 `allowed`。指定 `?pair=1` 时同时返回本人的 `pairing_code`。 |
| `GET /overview` | 返回 `devices`、排队中的任务数 `queued_count`、需关注任务数 `attention_count` 和待处理反馈数 `pending_feedback_count`。 |
| `GET /orders` | 支持 `q` 搜索订单号，`status=attention` 筛选待处理反馈、已提交驱动、需核实或失败的任务，`page`、`page_size` 分页。结果含 `orders`、`page`、`page_size`、`total`、`pages`。 |
| `GET /orders/{id}` | 返回订单编号、打印点、时间、打印状态和参数，以及 `feedback`、`simulation`、`can_confirm_completed`、`can_confirm_failed`。 |
| `POST /devices/{id}/pause` | 请求体含布尔值 `paused`，返回 `id`、`paused`。重复设置同一状态保留原操作记录。 |
| `POST /orders/{id}/resolve` | 请求体含 `outcome`（`completed` 或 `failed`）及 3–500 字的 `reason`。记录现场核实结果并返回更新后的详情。 |

校方运维核实老师身份后，把完整配对码按每行一个写入服务端数据目录的 `mini-admin-accounts.txt`。每次访问重新检查该文件，删除对应行即时撤权。会话失效返回 401，越权返回 403。订单只暴露排查打印所需的信息。

核实实体出纸需要该订单、该设备已有已提交或待核实的执行记录。模拟完成记为 `simulated`。同一结果重试只存一次，相反决定返回 409。核实原因保存在订单记录，老师账号保存在独立的管理员审计记录。

## 本机演示工作区

`GET /api/mini/capabilities` 仅在本机演示实际可用时返回 `demo_workspace_available: true`。客户端以该字段决定是否展示示例 PDF 与演示管理入口。旧后台缺少此字段时仍可使用普通文件上传。

| 请求 | 用途 |
|---|---|
| `POST /api/mini/session` | 创建或续用演示会话，返回 `{token}`。冷启动时可用 `X-Session-Token` 带上原值。服务端续用已登记或已有操作记录的旧令牌，其他情况签发新令牌。 |
| `POST /api/mini/demo/sample` | 当前演示会话无需上传文件即可提交内置的三页 PDF。返回 201 和常规上传的文件元数据，后续按 `id` 报价并获取私有预览。 |

演示会话访问 `/api/mini/admin/access` 得到 `{allowed:true}`。列表、数量、暂停接单、现场核实均限于模拟点及模拟打印订单。学校登录、实体试印或正式收款启用时，演示工作区关闭。接入正式学校老师管理仍按独立的微信授权名单核验。

## 本机模拟收银台

这些路径以 `/api/mini/cashier` 开头。只有运行于开发者工具本机回环地址的模拟站点开放。学校登录、正式收款或实体试印启用时，接口返回 409。模拟单可从学生接口的 `cashier_mode: "local_mock"` 识别。

| 请求 | 身份和结果 |
|---|---|
| `POST /orders` | 学生会话提交 `quote_id, device_id`，同一报价和打印点返回同一 `{order_id,token}`。只接受模拟打印点。 |
| `GET /orders/{order_id}` | 订单持有人可获取 `order_id,token,status`。仅 `pending` 下有收银令牌，其他状态返回 `null`。 |
| `GET /mock/{token}` | 模拟收银台通过独立令牌读取订单号 `number`、以分计的 `amount_cents` 和 `status`。 |
| `POST /mock/{token}/pay` | 在模拟平台记录一笔付款并返回与收银台查询相同的字段。付款金额取自服务端报价。 |

学生端可见状态为待付款 `pending`、已留存模拟回执并正在核实 `confirming`、已匹配到账 `paid`、需核实 `review` 以及已关闭 `expired`。模拟收银台取得 `paid` 回执后，打印后台会独立核对流水归属、订单号、金额、币种和有效期；匹配后才确认模拟付款并将任务加入模拟队列。模拟器关闭学生页或后台重启后仍可继续。重复付款、查单和入队均保留同一笔记录。
