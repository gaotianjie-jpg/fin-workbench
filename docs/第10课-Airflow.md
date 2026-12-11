# 第 10 课的调度服务

## 05 开发环境

在工作树执行 `make lesson-10-airflow-up`。它只在 5505 的开发实例补建元数据库 `workbench_airflow` 和角色 `fw_airflow`，并启动 `fwdev-05-airflow-1`。本机 8205 打开 Airflow 原生网页。API 服务由 `scripts/lesson10_airflow.sh backend` 注入本次容器生成的内部令牌，不需要学员填密码。

```sh
export DATABASE_URL=postgresql://fw_app@127.0.0.1:5505/workbench
export ANALYST_DATABASE_URL=postgresql://ro_analyst@127.0.0.1:5505/workbench
export PDF_ARCHIVE_DIR=/Volumes/Lexar/fin-workbench-data/pdfs
SCHEDULING_FAST_DEMO=1 make lesson-10-airflow-up
make lesson-10-airflow-check
scripts/lesson10_airflow.sh backend uv run uvicorn backend.main:app --host 127.0.0.1 --port 8105
```

首次装入的 DAG 保持暂停。宿主后端启动后，在另一终端运行 `make lesson-10-airflow-enable`，它等本库、工作台到 Airflow 的认证及 DAG 解析就绪后启用调度，可重复运行。已有元库保留上次的暂停或运行状态；普通容器重启会按原状态继续追赶。显式执行 enable 即要求恢复调度。只暂停本课 DAG 可运行 `scripts/lesson10_airflow.sh pause`。

写 `SCHEDULING_FAST_DEMO=1` 时，仅开发环境的单次断网演示用 5、10、20 秒等待。省略它时使用 5、10、20 分钟。切换后用同一包装命令重启开发后端，便于页面显示实际间隔。开发容器访问宿主机的 `host.docker.internal:8105`。网页只在 Mac 本机开放。检查命令在镜像里导入真 DAG，核验七步的先后顺序、跳过与失败的传播、重试配置、上海时间班次和补跑窗口。关闭用 `make lesson-10-airflow-down`。

## 调度口径

按上海时间 08:00、21:00 两班运行。使用按时刻触发的时间表，每次运行的业务日期取原定班次。开机自动补最近三个上海自然日，含今天，最多六班，串行跑。休眠前已经排队但超出窗口的旧班次只显示跳过。更早的日期可在工作台选日补跑。开课前加载的固定日期档案可重复演示。

Airflow 3.4 的普通指数退避会为每次间隔再加变化量。DAG 调用官方 `RetryPolicy.evaluate` 返回本次应等待的时长，保留三次重试与四次实际尝试。一次故障的前三个等待合计 35 分钟，实际告警时刻另含任务执行、排队与轮询时间。步骤使用 `none_failed`，未合并命令引起的跳过可继续，执行失败则拦住后续步骤。最终失败回调先将待送记录写入 Airflow 持久卷，再请求后端登记公共告警。若后端临时停机，补发进程每 30 秒重试；后端按运行和步骤去重。网页红条和宿主机 `make notifier` 共用同一条记录。工作台从 Airflow 批量读取实际任务状态、尝试次数和耗时，业务日志另从工作台库读取。

Airflow 3.4.0 镜像带简体和繁体中文。开发环境用 Chrome 实测简中“触发”“执行记录”“回填”“审计日志”。少量词或资源键仍为英文。原生页顶栏可调整显示时区，工作台统一按上海时间显示。

实源班次调用已有的目录采集器、原件下载器，以及 `make extract-batch` 使用的 `backend.evals.runner`。运行器按上海披露日接续同一批，补进迟到公告，只处理已有原件且代码已确认的回购公告。后端用 `SCHEDULING_PROMPT_VERSION` 选已保存的提示词版本（默认 `v1`），按该提示词绑定的字典和 `BUYBACK_MODEL` 路由抽取。字段核对通过的事件随抽取写入；“写入事件”步骤再核对批次与库内事件的回执。调度只在当前时点开放。

课堂使用冻结的真实窗口，跳过模型抽取和写入，仍逐份核验原件并按日期和板块对账。独立解析切片、到期结算和跨工作流对账继续在后端 PATH 查找 `fw-schedule-parse`、`fw-schedule-settle` 和 `fw-schedule-reconcile`；尚未安装时，日志说明跳过哪项。跨工作流对账缺失时日志仍列出已执行的目录核对结果。

官方接口的版本核对来自镜像内 SDK 的 DAG、RetryPolicy、CronTriggerTimetable 文档字符串，以及运行中的 `/openapi.json`。原生组件见 [Apache Airflow 3.4.0 文档](https://airflow.apache.org/docs/apache-airflow/3.4.0/)。

## 主控合并后的正式部署

以下供主控安排停机窗口时使用。开发验收只操作 05 环境。

1. **配置**。从现有安全配置注入正式 Compose 要用的变量，另给 `AIRFLOW_DB_PASSWORD`、`SCHEDULING_INTERNAL_TOKEN` 和 `SCHEDULING_AIRFLOW_PASSWORD` 各设独立随机值。元库密码选 URL 安全的随机字符。正式网页用户为 `operator`，密码通过环境交给后端和 Airflow。真实采集由主控在目录接口可用后显式配置 `SCHEDULING_DEFAULT_MODE=live` 和 `SCHEDULING_LIVE=1`。缺省为归档。正式端口 8205，切换前先停本编号的开发调度服务，或用 `SCHEDULING_UI_PORT` 指定空闲端口。
2. **准备数据路径**。宿主机准备 `~/.fin-workbench-data/reports/05/archive`，后端可读写，容器路径为 `/data/lesson10-archive`。准备的真实原件由既有 `infra/pdf-volume.yaml` 绑定到后端 `/mnt/lexar-pdfs`。归档演示仅读原件，实时下载需要该挂载可写。检查 Lexar 已挂载后再启动。Airflow 容器只挂载 DAG、插件和专用日志卷。备份命令通过单独的 `05-backup.yaml` 与宿主交接。
3. **补建元库**。新建正式 PostgreSQL 实例会执行 `infra/postgres/02-airflow.sql`。已有库用下列命令，元库单独归 `fw_airflow` 所有。再次执行时可刷新该角色密码，保留元库数据。
4. **启动**。在合并后的正式工作树依次执行下列命令。正式组合要显式叠加 `infra/airflow/production.yaml`，它只在部署第 10 课时要求新凭据。启用 profile 后再起调度，后端服务同时加载同一令牌与本机 Airflow 网页地址。普通课程启动仍按原 profile 运行。

```sh
# 从已注入凭据的主控 shell 运行。不要输出变量值。
fw_compose() {
  docker compose --env-file /dev/null -p fin-workbench -f compose.yaml \
    -f infra/compose/01-gateway-extract.yaml \
    -f infra/compose/05-airflow.yaml -f infra/compose/05-backup.yaml \
    -f infra/pdf-volume.yaml -f infra/airflow/production.yaml --profile lesson-10 "$@"
}
fw_compose exec -T -e AIRFLOW_DB_PASSWORD postgres psql -X -q -U fw_owner -d postgres < infra/postgres/02-airflow.sql
fw_compose up -d --build --wait backend airflow
fw_compose exec -T airflow airflow tasks list workbench_daily
fw_compose exec -T airflow airflow dags unpause workbench_daily
```

任务检查应列出 `catalog`、`pdfs`、`parse`、`extract`、`store`、`settle`、`reconcile`。各步状态和业务日志从工作台“账本、评测和运维”的调度标签读。原生 JSON 接口的 `/api/v2/monitor/health` 应报告元库、任务解析器、调度器、触发器四项 `healthy`。
