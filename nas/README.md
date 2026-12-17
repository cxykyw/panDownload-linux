# 鸽子下载 NAS 版（飞牛 OS）

这是面向飞牛 OS 的无桌面 Web 版本入口。服务保留 NAS 必需的任务队列、持久化、断点续传、并发安全的单任务下载、四网盘 provider 标识和 Web 管理界面；当前第一版接收已取得的 HTTP(S) 直链。

## 飞牛 OS 部署

在飞牛 Docker/容器管理中使用本目录构建，端口映射 `18080:8080`，挂载：

- `/data`：SQLite 任务数据库
- `/downloads`：最终文件与 `.part` 断点文件

也可以在本目录执行：

```bash
docker compose up -d --build
curl http://NAS_IP:18080/health
```

如挂载目录由飞牛创建且不是 UID 1000，请在 Compose 环境中设置 `PUID`、`PGID`，并确保对应目录对该 UID/GID 可读写。容器默认以 UID/GID 1000 运行，不使用 root。

## 当前 API

- `GET /health`：健康检查
- `GET /api/tasks`：任务列表
- `POST /api/tasks`：添加直链任务，JSON 示例：`{"url":"https://...","name":"file.bin","provider":"auto"}`
- `POST /api/tasks/{id}/cancel`：取消 queued/downloading 任务，保留 `.part` 文件
- `DELETE /api/tasks/{id}`：删除任务记录及其最终文件/`.part` 文件
- `GET /api/share/list?provider=quark&share_id=...&passcode=...&parent=0`：使用已配置凭证列出分享目录
- `POST /api/share/download`：提交分享文件条目，服务端换取直链后进入下载队列
- `GET /api/config`：读取配置；凭证字段只返回掩码
- `POST /api/config`：保存并发数、四家 provider 开关和凭证字段；凭证保存到 `/data/config.json`

## 与上游核心的关系

上游项目是 WPF/.NET Framework 4.8，直接带入 Linux 容器会受到 WPF、WinHTTP、Windows DPAPI 和固化 Windows TLS 桥限制。本目录先建立跨平台宿主和持久化边界；夸克、UC、阿里云盘、迅雷云盘的分享解析、登录态存储、取链适配将按 provider 逐家迁移到跨平台实现。上游许可证为 AGPL-3.0，衍生发布需保留许可证和对应源码。
