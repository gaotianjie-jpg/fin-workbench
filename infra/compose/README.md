# 各工作流的编排文件

新服务不改根目录的 `compose.yaml`，在这里放一个 `<工作流>.yaml`。根 Makefile 的 `$(COMPOSE)` 会自动把本目录下所有 `.yaml` 文件带上（按文件名排序，接在 `compose.yaml` 后面），所以 `make up` 起的就是全部服务。

写法和普通的 Compose 覆盖文件一样：可以加新服务，也可以给已有服务补环境变量或挂载。示例见同目录的 `example.yaml.sample`，改名为 `.yaml` 才会生效。

约定：

- 端口只绑 `127.0.0.1`。
- 密码和密钥用 `${变量名:?提示}` 从 `.env` 取，变量名同时补进 `.env.example`。
- 要等数据库就绪的服务写 `depends_on: { postgres: { condition: service_healthy } }`。
- 每个服务带 `healthcheck`，`make up` 靠它判断起没起来。
- 只在某一课才启动的服务（如第 19 课的 Dify）加 `profiles: ["lesson-19"]`，平时不随 `make up` 启动。
