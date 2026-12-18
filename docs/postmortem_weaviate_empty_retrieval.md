# Dify 极光知识库召回测试返回空值 — 问题排查与修复报告

- **排查日期**：2026-12-18
- **知识库名称 / ID**：`products.txt...`（`6b32d81a-c584-4f92-8220-8e7e0f077ba1`）
- **文档名称 / ID**：`极光商品库`（`3cd30459-63ab-429d-a82e-0928962c3e5e`）
- **Dify 版本**：`1.21.0`（向量数据库：Weaviate `1.39.13`）
- **当前状态**：**已彻底修复并通过前端实测**（`POST /hit-testing` 响应体由异常的 `132` 字节恢复为 `3378` 字节，4 条分段正常展示）

---

## 一、问题现象

在 Dify 知识库「召回测试」页面使用混合检索（Embedding：`BAAI/bge-m3` + Rerank：`BAAI/bge-reranker-v2-m3`，提供商 SiliconFlow）查询：

> `65W 充电头多少钱？能给笔记本充吗？`

左侧查询历史正常新增记录，前端无任何报错提示，但右侧召回结果始终为空。同时文档页面显示 `极光商品库` 状态为「已完成」，全部 20 个分段均显示「已启用」。

---

## 二、根因分析（含迁移过程中的二次踩坑复盘）

本次排查共定位并解决了**两个独立且都会导致“后端无报错但前端返回空”的隐蔽问题**：

### 2.1 原始故障根因：C 盘占用率超阈值触发 Weaviate 只读保护 + 索引静默成功

**直接原因**：宿主机 **C 盘磁盘使用率达到 92%**（`183.77 GB / 199.77 GB`，剩余 `16.0 GB`），超过了 Weaviate 默认的 **90% 只读保护阈值（`DISK_USE_READONLY_PERCENTAGE`）**。

由于 `docker/docker-compose.yaml` 默认将 Weaviate 数据目录挂载在 C 盘（`./volumes/weaviate:/var/lib/weaviate`），引发了以下连锁问题：

1. **Weaviate 启动即进入只读保护**（`docker-weaviate-1` 日志）：
   - `disk usage currently at 91.62%, threshold set to 80.00%`
   - `Set READONLY, disk usage currently at 91.62%, threshold set to 90.00%`
2. **新建知识库分片被锁定为 `READONLY`**：
   - 创建 Collection `Vector_index_6b32d81a_c584_4f92_8220_8e7e0f077ba1_Node` 时，分片 `6fkh3BHk1UTz` 立即由 `READY` 转为 `READONLY`（原因：`resource pressure`），且 `dataset_id` 属性索引初始化失败。
3. **20 个分段全部写入失败，但界面“静默成功”**：
   - `docker-worker-1` 在索引阶段成功调用 SiliconFlow 生成了向量，但写入 Weaviate 时全部 10 个批次共 20 条对象均报错：
     ```text
     WeaviateInsertManyAllFailedError('Every object failed during insertion.
     Here is the set of all errors: store is read-only due to: resource pressure')
     ```
   - Dify 的 `WeaviateVector.add_texts` 使用了 Weaviate Python SDK 的 `with col.batch.dynamic() as batch:` 上下文管理器，但**未校验 `col.batch.failed_objects` 也未抛出异常**，导致 Celery 任务仍判定为 `succeeded`，PostgreSQL 将文档和 20 个分段标记为 `completed`。
4. **召回测试无报错但返回空**：
   - Weaviate 的 `READONLY` 分片允许读操作，但实际 `objectCount = 0`，检索返回空数组 `[]`；Rerank 对空列表耗时 `2ms` 返回 `200 OK`，前端呈现为空结果。

### 2.2 迁移重索引阶段二次踩坑：Redis 集合缓存导致 Weaviate `auto-schema` 类型错配

在完成 E 盘迁移并删除旧空 Collection 后，首次直接触发重索引时，底层 `RetrievalService.retrieve` 已能召回 4 条数据，但前端接口仍返回 `HTTP 200`（响应体仅 `132` 字节、`records: []`）。深挖链路后定位到以下机制：

1. **Redis 缓存跳过显式建表**：
   - Dify 的 `WeaviateVector._create_collection()` 在建表前会先检查 Redis 键 `vector_indexing_{collection_name}`（有效期 `3600s`）。
   - 手动删除 Weaviate Collection 后未同步清理该 Redis 键，导致重索引时直接命中缓存并跳过显式建表。
2. **`auto-schema` 误将 ID 字段推断为 `uuid` 类型**：
   - 写入数据时 Weaviate 触发 `auto-schema` 自动建表，将 `document_id` 与 `doc_id` 推断为 `['uuid']`（而非 Dify 显式建表定义的 `['text']`）。
3. **类型校验过滤掉全部结果**：
   - Weaviate v4 Python 客户端读取 `uuid` 类型字段时返回 Python `uuid.UUID` 对象，而 `HitTestingGateway._format_records` 存在严格的字符串判断：
     ```python
     document_ids = {
         value for document in retrieved
         if isinstance(value := document.metadata.get("document_id"), str) and value
     }
     ```
   - `isinstance(UUID(...), str)` 为 `False`，导致 `document_ids` 变为 `set()`，全部 4 条召回结果在组装响应前被静默丢弃。

### 故障排查关键数据对照

| 检查项 | 故障时状态 | 修复后状态 |
| :--- | :--- | :--- |
| Weaviate 挂载磁盘 | `C:\`（`91.99%`，已触发只读保护） | `E:\`（`69.17%`，可用 `46.2 GB`） |
| Weaviate 分片状态 | `READONLY` | `READY` |
| `document_id` / `doc_id` 字段类型 | 二次踩坑时为 `['uuid']` | Dify 标准 `['text']` |
| Weaviate 实际存储对象数 | `0 / 20` | `20 / 20` |
| 前端 `/hit-testing` 响应体大小 | `200` / `132 bytes`（空列表） | `200` / `3378 bytes`（4 条完整记录） |

---

## 三、修复方案与执行步骤

1. **停机无损迁移数据卷至 E 盘**
   - 执行 `docker compose --profile weaviate stop weaviate` 安全停机。
   - 使用 `robocopy` 将 `docker/volumes/weaviate` 全部 11 个文件（22 个目录）无损拷贝至 `E:\dify-volumes\weaviate`（原 C 盘目录保留作为备份）。
2. **使用 Compose Override 切换挂载（不改动 Git 追踪文件）**
   - 在 `docker/` 目录新增已被 `.gitignore` 忽略的 `docker-compose.override.yaml`：
     ```yaml
     # Local override: migrate Weaviate persistence volume from C: (92% full) to E:
     services:
       weaviate:
         volumes: !override
           - E:/dify-volumes/weaviate:/var/lib/weaviate
     ```
   - 执行 `docker compose --profile weaviate up -d weaviate` 重建容器，确认容器内 `/var/lib/weaviate` 指向 `E:\` 且无磁盘告警。
3. **清理 Redis 集合缓存并重建标准 Schema**
   - 删除 Weaviate 错配 Collection `Vector_index_6b32d81a_c584_4f92_8220_8e7e0f077ba1_Node`。
   - 删除 Redis 缓存键：`vector_indexing_Vector_index_6b32d81a_c584_4f92_8220_8e7e0f077ba1_Node`。
   - 调用 `WeaviateVector._create_collection()` 显式创建官方 Schema，校验 `document_id`、`doc_id` 均为 `['text']`。
4. **原地重新索引全部 20 个分段**
   - 保留 PostgreSQL 中原有知识库、文档与 20 个分段 ID 不变，重新写入全部 20 条向量至 Weaviate。

---

## 四、修复后验证结果

1. **向量库核验**：Weaviate Collection 分片状态为 `READY`，实际对象数 **`20 / 20`**，`document_id` 与 `doc_id` 均为 `['text']`。
2. **后端全链路序列化验证**（`HitTestingGateway._format_records` + `HitTestingResponse`，查询：`65W 充电头多少钱？能给笔记本充吗？`，`top_k=4`）：

| 排名 | 分段位置 | Rerank 分数 | 召回分段内容 |
| :---: | :---: | :---: | :--- |
| **1** | #2 | **0.9855** | 商品型号：JG-C65｜名称：65W 三口氮化镓充电头｜价格：89元｜适用场景：2C1A三接口，支持轻薄笔记本与手机同时快充｜质保：18个月只换不修 |
| **2** | #10 | **0.9798** | 商品型号：JG-P20｜名称：20000mAh 65W 笔记本充电宝｜价格：199元｜适用场景：带电量数显屏，可给轻薄笔记本和手机双向快充，符合民航携带标准｜质保：1年只换不修 |
| 3 | #4 | 0.0951 | 商品型号：JG-C140｜名称：140W 旗舰氮化镓充电头｜价格：239元｜适用场景：支持 PD3.1 大功率笔记本，包装内附赠 1.5 米 240W 快充线｜质保：2年只换不修 |
| 4 | #11 | 0.0196 | 商品型号：JG-P25｜名称：25000mAh 100W 户外大功率充电宝｜价格：299元｜适用场景：额定能量 90Wh 可带上飞机，支持高性能笔记本满速快充｜质保：18个月只换不修 |

3. **浏览器前端实测**：`2026-12-18 18:42:08` 浏览器发起 `POST /console/api/datasets/6b32d81a-c584-4f92-8220-8e7e0f077ba1/hit-testing`，Nginx 日志记录返回 **`HTTP 200`，响应体 `3378 bytes`**，页面正常展示召回分段。

---

## 五、经验沉淀与后续运维建议

1. **重建 Weaviate Collection 时的铁律**：今后若因故障需手动删除 Weaviate 集合并重建索引，**务必先删除 Redis 键 `vector_indexing_<CollectionName>`**，否则会触发 `auto-schema` 将 `document_id`/`doc_id` 建为 `uuid` 类型，造成检索结果被 Dify 全部静默过滤。
2. **日常启动自动生效**：在 `docker/` 目录运行 `docker compose up -d` 会自动加载 `docker-compose.override.yaml` 保持 E 盘挂载；确认长期运行无误后，可手动清理原 C 盘备份目录 `docker/volumes/weaviate`。
3. **磁盘水位监控**：Weaviate 默认磁盘 80% 告警、90% 强制只读，建议保持 E 盘（以及存放 Postgres/Redis 数据的 C 盘）留有足够余量。
4. **中文关键词检索可选优化**：Weaviate 容器已开启 `WEAVIATE_ENABLE_TOKENIZER_GSE_CH=true`，但 Dify 默认未配置 `WEAVIATE_TOKENIZATION`（回退为英文 `word` 分词）。若需进一步提升混合检索中中文精确词/型号的 BM25 效果，可在 `docker/.env` 中增加 `WEAVIATE_TOKENIZATION=gse_ch` 并重启 `api` 与 `worker`（对新建知识库生效）。
5. **附带发现（与本故障无关）**：`docker-worker-1` 中周期任务 `human_input_form_timeout.check_and_resume` 存在 Dify `1.21.0` 的 SQL 类型匹配报错（`character varying = uuid`），不影响知识库索引与检索，仅作后续版本升级跟踪备忘。
