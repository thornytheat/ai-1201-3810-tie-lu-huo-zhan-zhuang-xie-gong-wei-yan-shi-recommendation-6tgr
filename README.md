> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 铁路货站装卸工位延时推荐

铁路货站编组调度员在系统中处理由货站磅房和调车计划产生的卸货工位请求。将新版分钟分位数与旧版秒级预测统一。缺测时用已确认的预约窗口，超高列车排除低净空工位。系统给出明示延迟数据版本与安全余量的卸货窗口建议。

## 启动

```sh
docker compose up -d --build
docker compose exec -T app yarddelay status
docker compose exec -T app yarddelay demo
docker compose exec -T app pytest -q
```

本机接口 [API 文档](http://localhost:18209/docs)。服务使用一个本地 SQLite 数据库，Docker 卷 `desk-state` 保存发布和业务回执。`demo` 使用临时库执行开库、提交、变更、复查和切换五步，打印 JSON。演示数据的业务时钟为 2030 年 6 月 5 日。

## 操作

```sh
docker compose exec -T app yarddelay find-unload --from sample_data/first-bay-request.json --groups bay-desk
docker compose exec -T app yarddelay history
docker compose exec -T app yarddelay publish --from sample_data/bay-change-notice.json
docker compose exec -T app yarddelay switch --generation 1 --cursor 2
```

`publish` 接受 `--from -` 读取标准输入。退出码 2 表示业务字段无法验证，3 表示游标或幂等标记冲突，4 表示输入文件或状态库不可用。JSON 回执的主列表为 `unload_windows`。在已有数据的库中发布时，应先读取 `status` 并更新变更单里的 `expected_cursor`。

`followup-open --from <文件>` 从 `find-unload` 回执为待调车编组开接续单（输入字段见 [SPEC](docs/SPEC.md)），`followup-sign` 与 `followup-rebook` 凭 `--ticket`、`--choice`、`--revision` 签收或改签，`followup` 读取单当前状态。

本地 Python 3.12 也可直接运行 `pip install -r requirements.txt`、`pip install --no-deps -e .`、`yarddelay seed` 和 `yarddelay demo`。默认数据库路径 `state/yarddelay.sqlite`，可用环境变量 `APP_DB` 或 CLI `--db` 指定。

## HTTP 入口

`POST /bay/find-unload` 接收查询。读取当期回执用 `GET /bay/receipts/{identity}?scope=silver-junction`。写操作 `POST /bay/publications` 和 `POST /bay/edition-switch` 需要值班凭据。设置 `.env` 的 `APP_OPERATOR_TOKEN` 及授权组 `APP_OPERATOR_GROUPS` 后重建服务，传 `Authorization: Bearer <值班凭据>`。预览样例所需业务授权组为 `bay-desk`。

匿名查询使用 `public` 主体，只读取公开资料。`APP_READERS_JSON` 可配置令牌到 `subject` 和 `groups` 的映射。权限由服务端映射解析。值班端可固定 `at` 回放业务，普通查询由服务端取当前时间。本地 CLI 由持有数据库文件权限的操作者使用。
