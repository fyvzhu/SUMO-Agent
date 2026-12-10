## SUMO Agent MySQL 初始化

`initdb/001_init_sumo_agent.sql` 是按原 E_Agent `001` / `002` 初始化脚本的概念重新编写的 SUMO 版本，不是电商表的复制。它仅建立 `users`、`dialogue_states`、`simulation_jobs`、`simulation_networks`，不含商品、订单、物流等电商业务表，也不写入演示数据。

### Docker 首次初始化

MySQL 官方镜像仅在数据目录为空、首次初始化数据卷时，自动执行 `/docker-entrypoint-initdb.d` 内的 SQL。必须将本目录下的 `initdb` 只读挂载到该路径，例如在 MySQL 服务的 `volumes` 中加入：

```yaml
- ./mysql/initdb:/docker-entrypoint-initdb.d:ro
```

入口脚本会先根据 `MYSQL_DATABASE` 建库并选中数据库，再执行 SQL。本脚本仅使用已选数据库，不含 `CREATE DATABASE`、`USE`、`GRANT`，也没有硬编码数据库账号或密码。使用 `SET NAMES utf8mb4`，表采用 InnoDB / utf8mb4。

### 与 ORM 建表的一致性

后端 `create_tables()` 注册上述四个 ORM，并调用 `Base.metadata.create_all`。初始化 SQL 与 MySQL 方言下的 ORM 字段、长度、可空性、主键、唯一约束和索引一致；SQL 显式设置的表字符集与排序规则对应 MySQL 服务的 utf8mb4 / utf8mb4_unicode_ci 配置。

- `dialogue_states.state_json` 在 MySQL 使用 `LONGTEXT`；Job / Network 的 JSON 文本字段仍使用各自 ORM 定义的 `TEXT`。
- `users.id` 为 BIGINT 自增主键；`user_id` 为最长 128 字符的唯一外部标识，在 MySQL 显式使用 `utf8mb4_bin`，区分大小写。通用 ORM 的其他方言使用普通 `String(128)`，便于静态 mock DDL 编译。
- `created_at`、`updated_at`、状态、进度及 JSON 空对象等默认值由现有 ORM 的 Python `default` 提供，不是数据库 `server_default`。因此 SQL 没有为这些字段额外添加 `DEFAULT`；绕过 ORM 的写入必须提供相应必填字段。时间默认值由 Python 以 UTC 生成。

`CREATE TABLE IF NOT EXISTS` 和 `create_all` 都只负责补建缺失的表，不会自动修改已存在表的字段、索引或排序规则，也不构成数据库迁移。

### 已有数据卷

已有数据卷不会因重启容器、更新 SQL 或增加挂载而重新执行初始化脚本。需要补建表时，先人工审核 SQL 和现有表结构，完成备份，再通过 MySQL 客户端连接目标独立 SUMO 数据库并手工执行 SQL；数据库名应通过客户端连接参数明确指定。已存在结构的变更应另行审核迁移方案。

不得通过删卷重建来触发初始化，不要运行会移除数据卷的命令。该脚本不含 `DROP`、`DELETE` 或 `INSERT`，不会清理旧业务数据，也不会将旧电商数据库转换为 SUMO 数据库。

### 用户资料范围

`users` 仅保留通用资料：`id`、`user_id`、`nickname`、`created_at`。原用户模型的 `level`、`mobile_masked` 等电商字段未保留。身份认证属于未来功能，目前没有登录 API、密码、JWT 或自动 seed，也不会在启动时自动创建用户。
