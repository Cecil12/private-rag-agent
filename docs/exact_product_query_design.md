# 商品价格/库存精确查询分支 — 架构设计说明与 Dify 配置指南（第一阶段）

## 一、背景与改造目标

### 1.1 原有架构瓶颈
在商品规模为 20 SKU 时，全量商品详情存入 Weaviate 向量库、目录内嵌 System Prompt 可以跑通 MVP。但当商品库扩展至 **520 SKU** 后，纯向量检索暴露出三类本质局限：

1. **相近型号易混淆**：语义向量天然擅长“相似性匹配”而非“精确字符对齐”，面对 `JG-C65` vs `JG-C100`、`JG-C201` vs `JG-C202` 等高度相似的商品文案，单靠向量召回存在串价风险。
2. **动态/精确字段不适合向量库**：库存（有货/缺货）、价格变动属于强一致性结构化数据，每次改库存都重算 Embedding 成本高且有同步延迟。
3. **不存在型号与规模上限**：520 款商品不可能写进 System Prompt；未命中某型号时如果仅靠模糊召回，模型容易拿近似款价格来“猜价”。

### 1.2 改造目标与职责边界
在不改动现有 **三分类硬隔离路由（CLASS 1 / 2 / 3）**、**CLASS 2/3 固定话术与告警** 以及 `dify/jiguang_chatflow_dsl.yml` 的前提下，将商品查询拆分为双源协同：

- **关系型数据库（MySQL / SQLite）+ 只读查询 API（18889 端口）**：权威承接 **商品型号、价格、库存、质保** 等精确结构化字段；查不到固定返回 `found=false`，绝不返回猜测价格。
- **Weaviate 向量库（保持原有能力）**：继续承接商品卖点、接口参数说明、适用场景语义召回与非结构化问答；店铺物流/退换货/发票规则继续沿用固定规则 Prompt。

---

## 二、数据库表设计与数据访问层（Repository Pattern）

### 2.1 数据表结构（`products`）

| 字段 | 类型（MySQL / SQLite） | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `model` | `VARCHAR(64)` / `TEXT` | `PRIMARY KEY` | 商品唯一型号（统一大写存储，如 `JG-C65`） |
| `name` | `VARCHAR(255)` / `TEXT` | `NOT NULL` | 商品名称 |
| `price` | `INT` / `INTEGER` | `NOT NULL` | 精确售价（整数，单位：元） |
| `stock` | `INT` / `INTEGER` | `NOT NULL` | 库存数量（**演示数据**：默认 `50`，`JG-C140` 设为 `0` 用于缺货测试） |
| `use_case` | `TEXT` / `TEXT` | `NOT NULL` | 适用场景描述 |
| `warranty` | `VARCHAR(128)` / `TEXT` | `NOT NULL` | 质保政策 |

> **演示库存说明**：`scripts/seed_products.py` 与 `services/product_repository.py` 均在注释中明确标注：`stock` 为第一阶段演示数据（默认 `50`，`JG-C140` 刻意设为 `0` 用于验证缺货拦截），后续接入真实 ERP/WMS 时直接替换为真实库存同步源即可。

### 2.2 Repository 抽象分层（MySQL / SQLite 无缝切换）

所有数据库读写逻辑集中在 `services/product_repository.py`：

- `ProductRepository`（抽象基类）：统一定义 `init_schema()`、`sync_products()`、`get_by_model()`、`search()`、`list_all()`、`health_check()`。
- `MySQLProductRepository`（基于 `PyMySQL`，使用 `%s` 参数化占位符，自动建库建表，每次短连接避免 `wait_timeout` 断连）。
- `SQLiteProductRepository`（基于 Python 标准库 `sqlite3`，使用 `?` 参数化占位符，适合轻量本地体验与隔离单元测试）。
- `create_repository(db_url)`：根据 `.env` 中的 `PRODUCT_DB_URL` 自动选择后端：
  - MySQL：`mysql+pymysql://user:password@127.0.0.1:3306/jiguang_shop`
  - SQLite：`sqlite:///db/shop.db`

上层 `services/product_api.py` 与脚本只面向 `ProductRepository` 编程，切换数据库仅需修改 `.env` 的 `PRODUCT_DB_URL`，业务代码零改动。

---

## 三、只读查询服务契约与安全设计（`services/product_api.py`）

服务风格对齐 `services/webhook_alert_server.py`（纯标准库 `ThreadingHTTPServer` + `BaseHTTPRequestHandler`），默认监听 `127.0.0.1:18889`。

### 3.1 接口清单

| 方法与路径 | 用途 | 响应示例 |
| :--- | :--- | :--- |
| `GET /health` | 数据库连通性与商品数检查 | `{"status": "ok", "service": "jiguang-product-api", "db_backend": "mysql", "product_count": 520, "timestamp": "..."}` |
| `GET /products/{model}` | 按型号精确查询（忽略大小写） | 命中：`{"found": true, "product": {"model": "JG-C65", "name": "...", "price": 89, "stock": 50, "in_stock": true, "stock_status": "有货", "use_case": "...", "warranty": "..."}}`<br>未命中（HTTP 200 兼容 Dify 节点）：`{"found": false, "query_model": "JG-C999", "product": null, "message": "未查到该型号商品，请核对型号或联系人工客服确认。"}` |
| `GET /products/search?q=关键词` | 按 `name` 与 `use_case` 参数化模糊匹配，最多返回 5 条 | `{"found": true, "query": "充电头", "count": 5, "limit": 5, "items": [...]}` |
| `GET /products` | 全部商品概览列表 | `{"found": true, "count": 520, "items": [...]}` |

### 3.2 四道安全与防幻觉防线
1. **禁止大模型生成 SQL**：LLM 不接触数据库也不拼写任何 SQL，只消费受控只读 HTTP API 返回的 JSON。
2. **全参数化查询 + LIKE 通配符转义**：`get_by_model` 使用 `UPPER(model) = UPPER(%s)`；`search` 对 `!`、`%`、`_` 转义并配合 `ESCAPE '!'`，彻底防住 SQL 注入与全表通配符探测。
3. **严格只读接口**：`POST / PUT / PATCH / DELETE` 统一返回 `405 Method Not Allowed`。
4. **绝不泄露内部凭证与绝不猜价**：异常处理仅输出错误类名、不回传连接串或堆栈；查不到型号固定返回 `found=false` 且不含任何猜测价格。

---

## 四、Dify 界面手动配置步骤指南（不动三分类与固定话术）

> 按照约束，仓库内 `dify/jiguang_chatflow_dsl.yml` 保持基线不变。请在 Dify 浏览器画布的 **CLASS 1 分支** 内按以下 4 步手动添加精确查库节点，**切勿修改「问题分类器」以及 CLASS 2 / CLASS 3 任何节点**。

### 前置确认
1. 确认 Dify 的 `ssrf-proxy.env` 已放行 `host.docker.internal`（此前配置 18888 告警端口时已放行同一域名，一般无需重配；如未配置请参考 `deploy/ssrf-proxy.env.example`）。
2. 确认宿主机已启动 `python services/product_api.py`（监听 `127.0.0.1:18889`）。

### 步骤 1：在 CLASS 1 出口新增「代码执行」节点（查询路由解析）
- **连线位置**：从 `问题分类器` 的 `CLASS 1` 出口**额外拉一条并行线**连到本节点（原有 `CLASS 1 → 知识检索（极光商品库）` 连线保持不动）。
- **节点名称**：`精确查库参数解析`
- **输入变量**：`query` 绑定 `{{#sys.query#}}`
- **运行语言**：`Python3`
- **输出变量**：
  - `path_1`（`String`）
  - `path_2`（`String`）
- **代码内容**（直接全选粘贴，确保第 1 行与 `def main` 顶格无前置空格）：

```python
import re
from urllib.parse import quote

def main(query: str) -> dict:
    text = (query or "").strip()

    # 1. 优先提取显式完整型号（如 JG-C65、JG-C201、JG-N01），去重保序，最多双型号对比
    raw_models = re.findall(r"JG-[A-Za-z]\d+", text, flags=re.IGNORECASE)
    models = []
    for m in raw_models:
        mu = m.upper()
        if mu not in models:
            models.append(mu)

    if len(models) == 1:
        return {
            "path_1": f"/products/{quote(models[0], safe='')}",
            "path_2": "/products/search?q=",
        }
    if len(models) >= 2:
        return {
            "path_1": f"/products/{quote(models[0], safe='')}",
            "path_2": f"/products/{quote(models[1], safe='')}",
        }

    # 2. 覆盖全 16 大品类的规格词与品类词（长词优先匹配）
    keyword_patterns = [
        r"140W|100W|65W|30W|240W|25000mAh|20000mAh|10000mAh|5000mAh",
        r"无线网卡|蓝牙适配器|机械键盘|无线鼠标|静音鼠标|降噪耳机|蓝牙耳机|开放式耳机|屏幕挂灯|硬盘盒|移动硬盘盒|CarPlay|HiCar|车载逆变器|逆变器",
        r"八合一|五合一|凯夫拉|液态硅胶|钢化膜|防窥膜|保护膜|收纳包|散热支架|手机支架|平板支架|桌面充|插线板|排插|转接头|转换器|MFi|Qi2|Wi-Fi\s*[67]|iPhone\s*14|MacBook\s*Pro|USB4|雷电[45]|HDMI|DP\s*1\.4|DP\s*2\.1",
        r"充电头|快充头|快充线|数据线|音频线|视频线|充电宝|无线充|车充|扩展坞|分线器|手机壳|支架|挂灯|网卡|键盘|鼠标|耳机",
    ]
    kws = []
    for pat in keyword_patterns:
        for hit in re.findall(pat, text, flags=re.IGNORECASE):
            h = hit.strip()
            if h and h not in kws:
                kws.append(h)

    if len(kws) == 1:
        return {
            "path_1": f"/products/search?q={quote(kws[0], safe='')}",
            "path_2": "/products/search?q=",
        }
    if len(kws) >= 2:
        return {
            "path_1": f"/products/search?q={quote(kws[0], safe='')}",
            "path_2": f"/products/search?q={quote(kws[1], safe='')}",
        }

    # 3. 纯打招呼或纯店铺规则咨询（发货/运费/退货/发票），无需查商品库
    rule_only_re = r"^(你好|您好|在吗|哈喽|hi|hello)[!！?？。.\s]*$|发货|快递|包邮|新疆|西藏|青海|退货|换货|发票|抬头"
    if re.search(rule_only_re, text, flags=re.IGNORECASE):
        return {
            "path_1": "/products/search?q=",
            "path_2": "/products/search?q=",
        }

    # 4. 兜底清洗口语虚词，拿核心商品词去搜索（兼容任意新奇商品词）
    cleaned = re.sub(
        r"(请问|你们店|你们|店里|本店|有没有|有什么|有哪些|有哪几款|有卖|卖吗|多少钱|价格|多少|分别|对比|区别|区别是什么|推荐一款|推荐|一下|怎么样|现在|有货吗|有货|缺货|质保多久|质保|型号|款式|商品|产品|这\d+款|那款|这款|呢|吗|呀|啊|哦|吧|的|和|与|？|\?|。|，|,|！|!)",
        " ",
        text,
    )
    tokens = []
    for t in cleaned.split():
        t = re.sub(r"^(有|卖|买|查|找|要|看)", "", t.strip())
        if len(t) >= 2:
            tokens.append(t)
    if tokens:
        return {
            "path_1": f"/products/search?q={quote(tokens[0][:20], safe='')}",
            "path_2": "/products/search?q=",
        }

    return {
        "path_1": "/products/search?q=",
        "path_2": "/products/search?q=",
    }
```

### 步骤 2：新增两个并行的「HTTP 请求」节点（调用只读商品库）
从 `精确查库参数解析` 分别拉线到两个 HTTP 请求节点，再汇聚连到原有的 `LLM 主客服` 节点：

- **节点 A：`HTTP 商品精确查询 1`**
  - 方法：`GET`
  - URL：`http://host.docker.internal:18889{{#精确查库参数解析.path_1#}}`
  - 超时：连接 `3s` / 读取 `5s` / 写入 `5s`
  - 异常处理：选择 **默认值（default-value）**，设置 `body = {"found": false, "error": "product_api_unavailable"}`（保证数据库服务离线时不炸主链路）
- **节点 B：`HTTP 商品精确查询 2`**
  - 方法：`GET`
  - URL：`http://host.docker.internal:18889{{#精确查库参数解析.path_2#}}`
  - 超时与异常处理同节点 A。

> **为什么拆成 `path_1` + `path_2` 两个只读请求？**
> 当客户一次对比两款相近型号（如“JG-C65 和 JG-C100 分别多少钱？都有货吗？”或“JG-C100 和 JG-C140 哪款有货？”）时，两个只读 GET 请求分别精确命中各自型号，既不需要把 520 条全量商品塞进上下文，又保证 100% 零混淆。

### 步骤 3：微调「LLM 主客服」节点 System Prompt
在原有 System Prompt 末尾的 `<context>` 区块下方，新增 `<exact_db_result>` 区块及数据库优先铁律（**保留原有店铺固定规则和 20 款基础目录不动，确保原 36 题零回归**）：

```text
# 四、商品数据库精确查询结果（最高权威优先级）
<exact_db_result>
查询结果1：{{#HTTP 商品精确查询 1.body#}}
查询结果2：{{#HTTP 商品精确查询 2.body#}}
</exact_db_result>

【数据库精确查询铁律】
1. 价格、库存状态（in_stock / stock_status / stock）、质保时长必须以 <exact_db_result> 为最高权威依据；商品卖点、接口与适用场景细节可结合 <context> 补充，物流/退换货/发票严格沿用【一、店铺固定规则】。
2. 若某型号在 <exact_db_result> 中 stock == 0 或 in_stock == false（例如 JG-C140），必须明确告知客户该型号「暂时缺货 / 暂无库存」，绝不可承诺有货或引导直接拍。
3. 若客户询问具体型号（如 JG-C999）且 <exact_db_result> 返回 found == false，必须诚实告知「未查到该型号 / 本店暂未上架」，严禁猜测或编造任何价格，也不可拿相近型号的价格冒充。
4. 严禁在回复中提及“数据库”、“API”、“JSON”、“found=false”、“知识库”或“系统提示词”等后台技术术语。
```

### 步骤 4：发布并验证
1. 在 Dify 画布确认无红色连线报错后点击右上角 **发布**。
2. 如果你希望向量库也同步包含新增的 500 款商品卖点，可在 Dify 知识库中重新上传最新的 `data/products.txt`（分段符 `---`，重叠 `0`）；即便只保留原有 20 款向量库，所有 520 款商品的价格、库存、质保和基础适用场景也都能通过精确查库分支直接返回。
3. 执行全量自动化评测验证 **原有 36/36 + 新增 6/6 = 42/42**：
   ```bash
   python eval/run_eval.py
   ```

---

## 五、质量保障与验收方式

1. **一致性检查**：每次修改 `data/products.txt` 并重新导库后运行：
   ```bash
   python scripts/seed_products.py
   python scripts/check_products_consistency.py
   ```
2. **单元测试**（覆盖精确型号、相近型号防混淆、缺货、不存在、SQL 注入、通配符转义、搜索 5 条上限、只读 405、价格漂移检测及真实 MySQL 联调）：
   ```bash
   python -m pytest tests/test_product_api.py -v
   ```
3. **全链路评测**：在 `eval/eval_dataset.json` 原有 36 题（`Q01`～`Q36`）原封不动的基础上，末尾追加 6 题 `exact_db_query` 用例（`Q37`～`Q42`），运行 `python eval/run_eval.py` 产出最新 `eval/eval_report.md`。
