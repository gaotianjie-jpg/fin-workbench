# A 股事件投研工作台

课程第 0–2 课的本地工程骨架。采集器登记公告和原件，FastAPI 通过 LiteLLM 抽取回购字段，把通过逐页核对的结果写入 PostgreSQL。网页首页显示五项服务的健康状态，事件页可翻页查看目录、打开官方原件。项目版本为 v0.1.0。

## 启动

先准备支持 Compose v2 的新版 Docker Desktop。将 `.env.example` 复制为 `.env`，替换数据库密码和 LiteLLM 管理密钥。数据库密码直接进入连接串，建议分别用 `openssl rand -hex 32` 生成。管理密钥使用 `sk-` 开头的随机串。等到需要抽取时再填供应商密钥和应用的网关虚拟密钥，尚未配置的字段可留空。

```sh
make bootstrap
```

命令先等待 PostgreSQL 就绪，执行 Alembic 迁移，再构建和启动全部服务并等待健康检查。首次构建需要下载镜像和依赖。`make up` 执行同一流程。`make down` 停止服务并保留数据。PostgreSQL 初始角色的密码在首次创建数据卷时生效。

网页在 [本机 3000 端口](http://localhost:3000)。接口文档在 [本机 8000 端口](http://localhost:8000/docs)。[网关](http://localhost:4000) 和 [Phoenix](http://localhost:6006) 也只绑定本机。PostgreSQL 绑定本机 5432 端口。数据库、PDF 和采集进度分别存放在 `~/.fin-workbench-data/postgres/`、`archive/pdfs/` 和 `archive/catalog/`，后两项目录同在 `~/.fin-workbench-data/` 下。

## 登记目录和抽取

```sh
make ingest-catalog START=2025-03-04 END=2025-03-04 PDF=buyback
```

日期含首尾，按日分页。默认 `PDF=none` 只登记目录，`buyback` 归档标题含“回购”的原件，`all` 归档所有原件。目录和下载共享限速，每次请求前等待 1–1.5 秒。中断后用相同参数继续，数据库整页提交后才更新断点。已完成区间可以重扫，按公告编号去重。源站当日总数发生变化会保留从当天首页重新开始的断点。

在网关配置应用虚拟密钥的预算和限流，将密钥填入 `LITELLM_API_KEY` 后运行 `make up` 使其生效。学习者在第 2 课替换 [提示词占位](prompts/buyback_extract/v1.md) 后，即可从接口文档执行 `POST /announcements/{announcement_id}/extract`。每次执行会通过网关发起一次模型调用。占位尚在、尚未归档或原件校验失败会提前返回。首次运行可先用 `GET /announcements?limit=30&offset=0` 查已入库的编号。

v1 字段有首次预案日、阶段、用途、资金来源、金额上下限、价格上限、已回购金额。返回格式由 [字段字典](backend/buyback.py) 定义。有值的字段保存原文值、从 1 起算的页码、原句和核对结果，未披露字段保留空值。程序以十进制数换算元、万元、亿元，拒绝倒置的上下限、错误页码和无法匹配的引文。重复抽取返回本次结果，相同公告、提示词版本和模型只入库一次。

## 时点和网页口径

- 挂网时间同时保存接口原始毫秒值和对应的上海时刻。上海时间恰为零点时，标记 `announcement_time_known=false`，并从挂网日期向后取下一个交易日 09:15。已知时刻在交易日 15:00 整及以前的，记当日 15:00。收盘后和休市日挂网的，记下一个交易日 09:15。
- [交易日历](backend/catalog/calendar.json) 覆盖 2023–2026 年，记录了上交所每年的休市公告网址。挂网日期或顺延日期越界时计算会报错。可替换此文件后重建，也可在容器内设置 `TRADING_CALENDAR_FILE` 指向已挂载的日历。
- 规则或日历变更后运行 `make recompute-available`。该命令用目录中的 `announcement_time_ms` 重算并报告改动行数。同一公告已有回购事件的，事件行保留写入时快照，时点查询与新账本登记按目录当前可用时间判断。
- 在六位 A 股代码范围内，首位 0、3 记 SZ，6 记 SH，4、8 及 920 开头记 BJ。其余 9 开头及首位 1、2、5、7 的代码保留断点并报错。4、8 号段仅凭首位无法核实上市身份，正式回填前需用证券主数据核对。
- 回购按证券代码和首次预案日串联。缺首次预案日的记录按公告编号独立保留。读截至某时点的版本使用 `fn_get_buyback_as_of(timestamptz)`。它按公告可用时间取数，入库时间单独记录。
- 顶栏岗位选择在浏览器会话内保存。历史回放控件预留到第 8 课。今日花费使用上海自然日汇总网关日志中的美元金额，读取失败显示“暂不可读”。首页“探测失败”表示该条探测路径未成功，数据库探测经过后端。

逐表逐列的定义和更新规则见[数据字典](docs/数据字典.md)。

## 工程目录

```text
compose.yaml · Makefile · .env.example
infra/                    数据库初始化、迁移专用编排和网关配置
alembic.ini · migrations/  6 张业务表、2 张用户岗位表、时点函数及授权
pyproject.toml · backend/ FastAPI、费用、回购抽取及账本校验
  backend/catalog/        巨潮目录、归档、断点和交易日历
prompts/buyback_extract/  第 2 课学习者的 v1 提示词
web/                      npm 项目、Dockerfile、六个页面和固定栏
tests/                    离线规则、采集恢复、接口及数据库集成测试
scripts/check_public.py   PDF、大文件和私有名单检查
.github/workflows/ci.yml  Ruff、pytest、数据库集成和公开检查
.pre-commit-config.yaml · .gitleaks.toml · .gitignore
```

## 测试和公开边界

后端使用 Python 3.12。在仓库根目录运行 `uv run pytest -q` 和 `uv run ruff check .`。本机数据库完成迁移并映射端口后，`make test-db` 从本机 `.env` 读取数据库密码，在回滚事务中测试角色、只增约束和时点。CI 使用一次性 pgvector 数据库。`make eval` 留到第 3 课，`make backup` 和 `make restore` 留到第 10 课。

公开仓库只放代码、配置样例、提示词和虚构测试。真实密钥留在本机，原件、原文样本、归档、数据库及备份放仓库外。安装 pre-commit 后执行 `pre-commit install` 可启用本机检查。公开检查拦截 PDF、超过 5 MiB 的文件及私有配置。本机名单放在 `~/.config/fin-workbench/private-denylist.txt`，每行一个词条，文件不存在时跳过名单检查。CI 默认没有本机名单。远程仓库和主分支保护需在建远程仓库后配置。

## 验收记录

上轮已实测五个服务健康、网页首页和事件页返回 200。2026-12-07 的目录采得 420 条，和沪、深、北分板块计数一致，重复采集后仍为 420 条。其中 148 条公告显示上海时间零点，是本次保守时点规则的依据。

本轮返工实测 `uv run pytest -q` 为 42 通过、2 项实库测试跳过，`uv run ruff check .` 为 0 处。新迁移已离线生成 SQL。已有公告的库通过正常的 Alembic 升级执行回填，日志报告扫描行数和变更行数。如果已校正的目录时间与历史事件快照不同，直接降级到旧版会被旧外键拒绝。

Python 依赖由 `uv.lock` 锁定，网页依赖由 `web/package-lock.json` 锁定。网关账单、限流、Phoenix 追踪及真实 PDF 的下载与抽取仍待实测。
