# 铁路货站装卸工位延时推荐的请求和发布契约

## find-unload 请求字段

| 字段 | 类型 | 样例 |
|---|---|---|
| `terminal` | 业务范围编码 | `silver-junction` |
| `subject` | 稳定业务主体编码 | `preview-operator` |
| `text` | 查询原文，最多 1000 字符 | `pallet` |
| `at` | 含时区偏移的时间，仅值班回放使用 | `2030-06-05T14:00:00Z` |
| `request_id` | 当期幂等键，可选 | `desk-preview` |
| `limit` | 1 到 30 条 | `3` |

`facts` 接受下表字段，数字必须有限，时间统一转为 UTC。`!` 或 `-` 可在单独的检索词前表示排除。普通查询的业务时点由服务器确定。

| 业务字段 | 类型 | 示例 |
|---|---|---|
| `track_group` | `text` | `"north-2"` |
| `height_cm` | `number` | `415` |
| `length_m` | `number` | `22` |
| `cargo_type` | `text` | `"pallet"` |
| `latest_wait_minutes` | `number` | `50` |

## 状态与生效

`publication` 唯一标记一张变更单，`expected_cursor` 是发单时查询到的记录游标。`changes` 包含 `put` 和 `delete` 操作。`bay` 是主记录类型，属性明细可查看 `sample_data/bay-opening.json`。`alias` 指向主记录，`signal` 保存上游观测，`block` 保存独立运行禁用。一个变更单内同一记录只接受一次。非法普通录入按行隔离，破损停用命令使整张变更单回滚。

发布和代际切换串行提交。`generation` 表示被读到的目录，`cursor` 表示最近成功的目录写操作。切换旧代际时当前停用登记仍然生效。`valid_from` 包含起始时点，`valid_until` 到达即失效。读取方先锁定一个发布视图，再沿检索、资质判断、结果编排及回执写入传递版本。

## 结果

正常动作 `suggest-unload-window` 会返回 `unload_windows` 及入选来源。无法自动裁决时返回 `defer-to-yard-control`，`reasons` 按业务拒绝原因汇总。回执绑定主体、即时授权组和发布游标，重试相同幂等键可凭回执复现当期决策。`as_of` 为决策时点，`decision_window` 列明复核截止时点。授权变化、运行禁用生效或回执到期后，重新查询需要使用新的幂等键。

值班签收可调用 `POST /bay/receipts/{identity}/signal-unloading?scope=silver-junction`，请求体为 `{"choice":"候选标识"}`。调用者须具备当期回执的主体和授权组。服务保存首次签收时间、回执版本及业务证据。

## 接续单

`POST /bay/followups` 从当期 `suggest-unload-window` 回执为待调车编组开接续单，字段为 `receipt`、`terminal`、`consist`，可选 `backups`（0 到 5，默认 2）。回执必须在开单时仍然有效；同一回执与编组重复开单返回原单，单号由回执与编组派生。

首选严格按首车时效取回执首位（等待分钟最小），不为凑备选而推迟。备选从回执后续合格项中过滤掉与单上已有工位共用进站股道（`track_groups` 相交或缺失）者，再按时效取满备选槽；共用同一进站股道的工位不能互作备选。凑不出可靠备选时 `requeue_exposed` 为真：首选临时停用则整车重新排队。`track_conflicts_skipped` 记录因股道冲突被排除的合格项数。

`POST /bay/followups/{ticket}/sign?scope=...` 与 `POST /bay/followups/{ticket}/rebook?scope=...` 的请求体为 `{"choice":"在单工位","expected_revision":n}`。原单尚未签收时，上游停用状态变化后：失效首选拒绝签收（`followup_choice_on_operational_hold`），仍合格的备选沿原单接续签收，单号与来源回执不变，回执 `continued_via` 为 `backup`。改签把仍合格的备选提升为首选，原首选回到备选首位，单据保持未签收。签收与改签都携带 `expected_revision`，同一张单的并发签收或改签只有一处放行，其余得到 409。`GET /bay/followups/{ticket}?scope=...` 返回单当前状态及在单工位的实时停用 `live_holds`。
