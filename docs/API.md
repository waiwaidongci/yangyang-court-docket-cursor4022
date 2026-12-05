# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 场次归并动作

- `merge_sessions`：提交归并认定。`groups` 为 `[{"session_id","hearing_ids":[...],"primary_id"?}]` 的完整快照；或传 `session_id` + `hearing_ids` 增量并入一组。`ruling_id` 可省略。同名别名：`merge_notices`、`merge_hearings`、`publish_session_ruling`、`record_session_merge` 等。
- `split_session`：按 `session_id` 撤销整组，或按 `hearing_ids` 拆出指定编号（别名 `split_sessions`、`unmerge_sessions`）。
- `session_lookup`：按任一 `hearing_id`（也接受 `notice_id`/`code`）查询所属场次与全部编号（别名 `find_session`、`search_sessions`、`session_by_notice` 等），可选 `edition_id`。
- `list_sessions`：按 `filters`/`edition_id` 列出去重后的场次。
- `agenda_page`、`walk_agenda` 与各计数动作在存在归并认定时按场次去重；游标新增签名的 `ruling_no` 与已展示集合声明，旧行为在无归并时不变。
- `merge_sessions`、`split_session` 属于可重放写动作；`session_lookup`、`list_sessions` 为读取，即使携带 Idempotency-Key 也始终重读最新认定。
