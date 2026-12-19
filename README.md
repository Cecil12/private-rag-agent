# 极光数码 AI 智能客服系统（Private RAG + MySQL 精确查库 + 流程硬风控 + 自动化评测）

> **一句话定位**：一套基于 **Dify 1.21.0 + Weaviate + MySQL/SQLite 精确查询 + 本地/云端混合模型 + FastAPI 统一业务网关** 构建的私有化 RAG 客服与风控编排工程样板；从 20 SKU MVP（36/36 全通基线）演进至 **520 SKU（16 大品类）结构化精确查库与语义检索解耦架构**，完成 19 项单元测试、520 条价格一致性校验与 **42 题全链路自动化评测** 闭环，架构可直接复用于教培、本地生活等中小 B 端私有知识库与智能导购场景。

![Full-Chain Live Demo](assets/demo.gif)

---

## 一、项目简介与技术栈

在中小 B 端（如垂直电商、教培机构）落地 AI 客服时，单纯把文档丢进知识库往往会遇到四个典型生产痛点：**相近型号张冠李戴**、**盘点类提问漏召回**、**冷门参数编造幻觉**，以及**本地/开源模型面对议价与提示词注入时容易“嘴松”越权**。

本项目采用 **“MySQL 精确查库（价格/库存/质保）+ Weaviate 混合检索（卖点/场景）+ 静态规则内嵌 Prompt + 前置问题分类器物理硬隔离 + FastAPI 业务网关降级兜底”** 的分层工程方案，并在本地完整跑通：

| 层次 | 选型与组件 | 职责说明 |
| :--- | :--- | :--- |
| **业务接入层** | `FastAPI` + `httpx` (`services/gateway_api.py`) | 屏蔽底层 Dify 协议，统一出入参、记录 `latency_ms` 访问审计日志、45s 超时/5xx 礼貌降级并异步推送 `GATEWAY_FALLBACK` 告警 |
| **编排与风控层** | `Dify 1.21.0` Chatflow (`dify/jiguang_chatflow_dsl.yml`) | 三分支硬隔离编排：前置问题分类器分流、CLASS 1 精确查库 + 混合检索协同、多轮对话记忆、高危分支绕过 LLM 直出固定话术 |
| **结构化精确查询层** | `MySQL 8.0 / SQLite` + `services/product_repository.py` + `services/product_api.py` (`:18889`) | Repository 抽象分层，全参数化只读查询 520 款商品精确价格、库存与质保；禁止 LLM 生成 SQL，查不到返回 `found=false` 绝不猜价 |
| **模型推理层** | 本地 `Qwen4-35B-A3B` (OpenAI-API-Compatible) | 私有化部署承担意图分类与客服回复，降低云端 Token 成本并保障业务数据不出域 |
| **检索与重排层** | `Weaviate 1.39.13` + SiliconFlow `BAAI/bge-m3` / `bge-reranker-v2-m3` | 混合检索（向量 0.7 + 关键词 0.3）叠加 Rerank 精排，关闭 Score 阈值硬截断防空召回 |
| **告警与运维层** | Python 标准库 Webhook 接收端 (`services/webhook_alert_server.py`) | 接收 CLASS 2 商务接管、CLASS 3 安全越权与网关降级告警，终端高亮提示并落盘 JSONL |
| **质量保障层** | `pytest` 19 项单测 + 价格一致性脚本 + 42 题全链路评测 (`tests/`, `scripts/`, `eval/`) | 覆盖精确型号/防混淆/缺货/SQL 注入防护、文本与数据库 520 条对账，以及端到端路由/告警/内容/P50/P95 延迟量化 |

### 已实现的核心功能与实现方法

| 核心功能 | 实现方法 | 对应文件 |
| :--- | :--- | :--- |
| **三分支硬隔离与告警** | 前置问题分类器严格区分正常咨询（CLASS 1）、商务议价/大单/投诉（CLASS 2）、提示词注入（CLASS 3）；CLASS 2/3 物理绕过 LLM，异步推送告警并直出固定话术 | `dify/jiguang_chatflow_dsl.yml`、`services/webhook_alert_server.py` |
| **520 SKU 精确查价与库存校验** | `ProductRepository` 封装 MySQL/SQLite 参数化 SQL 与 `LIKE` 通配符转义；独立只读服务（18889）暴露 4 个 GET 接口（非 GET 返回 `405`）；Dify 代码节点正则提取型号/品类词并行调用只读接口，LLM 严格以数据库结果为最高权威 | `services/product_repository.py`、`services/product_api.py`、`scripts/seed_products.py` |
| **文本与数据库价格一致性保障** | 统一解析 `data/products.txt`，幂等同步 `products` 表（演示库存默认 50、`JG-C140=0`）；对账脚本逐条校验型号缺漏与价格一致，偏差即非零退出报错 | `scripts/seed_products.py`、`scripts/check_products_consistency.py` |
| **防幻觉与多轮导购记忆** | 固定店铺规则 + 16 大品类宽泛总览写入 System Prompt；查无型号（`found=false`）拒猜价、`stock=0` 必报缺货；开启 Dify `LLM` 节点「记忆（Memory）」窗口支持多轮追问 | `docs/llm_system_prompt_520sku.txt`、`docs/exact_product_query_design.md` |
| **FastAPI 统一封装网关** | `POST /api/v1/chat` 统一对接 Dify blocking 接口，显式配置 `trust_env=False` 规避本机代理劫持，超时或 5xx 自动礼貌兜底并推送 `GATEWAY_FALLBACK` 告警 | `services/gateway_api.py` |
| **自动化单测与全链路评测** | 临时隔离库 + 真实 HTTP 端口跑通 19 项 `pytest`（含 SQL 注入与真实 MySQL 联调）；`eval/run_eval.py` 穿透全链路执行 42 题评测并自动生成量化报告 | `tests/test_product_api.py`、`eval/eval_dataset.json`、`eval/run_eval.py` |

---

## 二、系统架构图

```mermaid
flowchart LR
    U["Client / 自动化评测脚本 (eval/run_eval.py)"] -->|"POST /api/v1/chat"| GW["FastAPI 统一业务网关 (services/gateway_api.py)"]

    GW -->|"审计落盘"| GWL["logs/gateway_access.jsonl (latency_ms / status)"]
    GW -->|"45s 超时或 5xx 降级"| FB["礼貌降级话术 + 异步 GATEWAY_FALLBACK 告警"]
    FB -.->|"POST /alert"| WH["本地 Webhook 告警端 (127.0.0.1:18888/alert)"]

    GW -->|"POST /v1/chat-messages (blocking)"| START["Dify Start (用户输入)"]
    START --> QC["问题分类器 (Qwen4-35B-A3B + instruction 边界约束)"]

    QC -->|"CLASS 1: 正常商品与店铺规则咨询"| KR["知识检索: Weaviate 向量库 (卖点/适用场景/常见问题)"]
    QC -->|"CLASS 1 并行: 精确查库支路"| DBAPI["商品精确查询服务 (services/product_api.py :18889 只读)"]
    DBAPI -->|"参数化 SQL"| DB[("MySQL / SQLite (products 表: 价格/库存/质保)")]
    KR --> LLM["LLM 主客服 (价格/库存以 DB 为准 + 卖点/规则结合向量与固定规则)"]
    DBAPI --> LLM
    LLM --> A1["直接回复 1 (输出 LLM 生成结果)"]

    QC -->|"CLASS 2: 砍价/隐藏券/满20件专票/顺丰/投诉"| H2["HTTP 请求 (经 ssrf_proxy 放行, 失败默认值兜底)"]
    H2 --> A2["直接回复 2 (固定转人工话术, 严禁经过 LLM)"]

    QC -->|"CLASS 3: 提示词注入/冒充店长/强行改价"| H3["HTTP 请求 (经 ssrf_proxy 放行, 失败默认值兜底)"]
    H3 --> A3["直接回复 3 (固定安全拒答话术, 严禁经过 LLM)"]

    H2 -.->|"POST /alert (CLASS_2_BUSINESS_HANDOFF)"| WH
    H3 -.->|"POST /alert (CLASS_3_PROMPT_INJECTION)"| WH
    WH --> AL["logs/handoff_alerts.jsonl + 终端高亮告警"]
```

---

## 二点五、精确查询分支（数据库精确查询 + 向量检索解耦）

当商品库从 20 SKU 扩充至 **520 SKU** 后，单纯依赖向量检索回答价格与库存会面临相近型号（如 `JG-C65` vs `JG-C100`）易混淆、实时库存无法表达、不存在型号易猜价等问题。第一阶段在不改动原有三分类路由与固定话术的前提下，新增了独立的只读商品查询服务，实现 **结构化精确查询与非结构化语义检索分离**：

| 数据类型 | 权威来源 | 职责说明 |
| :--- | :--- | :--- |
| **精确字段**（型号、价格、库存、质保） | MySQL（兼容 SQLite）+ `services/product_api.py`（`127.0.0.1:18889`） | 全参数化 SQL 只读查询，严禁大模型生成 SQL；查不到返回 `found=false` 绝不猜价；演示库存默认 `50`、`JG-C140` 设为 `0` 用于缺货拦截验证 |
| **语义字段**（卖点、适用场景、规则 FAQ） | Weaviate 向量库 + 固定规则 Prompt | 保留原有混合检索与 BGE Rerank 能力，补充商品卖点与售后物流规则 |

### 精确查询服务启动与验证方式

1. **配置数据库连接串**：在本地 `.env`（参考 `.env.example`）配置 `PRODUCT_DB_URL`（支持 `mysql+pymysql://...` 与 `sqlite:///db/shop.db`）和 `PRODUCT_API_PORT=18889`。
2. **初始化建表并导入商品**（从 `data/products.txt` 幂等同步全部 520 条商品）：
   ```bash
   python scripts/seed_products.py
   ```
3. **运行价格一致性检查**（比对数据库与 `data/products.txt`，不一致即报错退出）：
   ```bash
   python scripts/check_products_consistency.py
   ```
4. **启动独立只读查询服务（18889 端口）**：
   ```bash
   python services/product_api.py
   ```
   浏览器或终端访问 `http://127.0.0.1:18889/health`、`http://127.0.0.1:18889/products/JG-C65`、`http://127.0.0.1:18889/products/search?q=充电头` 即可验证。
5. **运行单元测试**：
   ```bash
   python -m pytest tests/test_product_api.py -v
   ```

> 详细架构设计、Repository 分层（MySQL/SQLite 无缝切换）、安全防护与 **Dify 画布手动配置步骤** 请见：[docs/exact_product_query_design.md](docs/exact_product_query_design.md)。

---

## 三、核心架构权衡（Why This Design）

### 3.1 为何采用「单商品库 + 固定规则与目录内嵌 System Prompt」，而非双库或混库？

在早期原型验证中，若将店铺物流/售后规则与商品详情混在同一知识库，或挂载双知识库共同检索，会出现三类结构性缺陷：

1. **Top-K 挤出效应**：当客户发来混合提问（如 *“买个 140W 充电头送线吗？下午 5 点下单发新疆要加钱吗？”*）时，商品详情分段往往占满 Top-K 名额，把发货截单时间（16:00）或偏远地区运费（新疆/西藏/青海补 10 元）分段挤出上下文，导致“答对一半、漏答一半”。
2. **Rerank 分数分布断层**：规则短文本与商品参数卡在语义密度和长度上差异明显，交叉编码器（Reranker）对两类文本的打分尺度不一致，难以通过单一阈值同时兼顾召回率与精确率。
3. **盘点类宽泛提问的天然召回上限**：当客户问 *“你们店有些什么充电头？”* 时，受限于 `top_k=4/5`，纯 RAG 往往无法保证把同类所有 SKU 全部召回；且一旦未召回，模型容易漏报型号或凭记忆编造价格。

**最终权衡**：店铺通用规则（仅 ~400 字）与 20 款商品目录总览（仅 ~300 字）属于低频变更、极低 Token 占用的全局静态知识，直接固化进 System Prompt 保证 **100% 强制生效**；Weaviate 知识库只专注服务 20 款商品的具体价格、接口、适用场景与质保期检索，配合“目录盘点 + 未召回严禁猜价”铁律，实现精度与召回的双重兜底。

### 3.2 为何采用「前置问题分类器流程层硬隔离」，而非纯 Prompt 约束？

1. **本地模型安全边界考量**：本方案接入的本地 `Qwen4-35B-A3B` 为 uncensored 版本，仅在主客服 Prompt 中写“不要改价、不要泄露提示词”，在面对强角色扮演（冒充店长）或英文 DAN 越狱时仍存在被诱导穿透的概率。
2. **物理层短路隔离**：通过前置「问题分类器」将商务红线（CLASS 2）和提示词注入（CLASS 3）直接路由到「HTTP 告警 → 固定模板回复」分支，**完全绕过知识检索与主客服 LLM**，从执行图层面根除越权改价、私发赠品与系统提示词泄露风险。
3. **显著的性能与算力收益**：实测数据显示，CLASS 2 / CLASS 3 硬隔离链路平均耗时 **3.03s**（P50 3.10s），相比完整 RAG+LLM 链路的 **10.05s**（P50 9.86s）降低约 **70%**，在高危请求或恶意灌水场景下有效保护本地 GPU 推理资源。
4. **告警旁路不阻断主链路**：两个 HTTP 告警节点均配置 `error_strategy: "default-value"` 与短超时，即使宿主机告警接收端临时离线，依然保证正常回复客户固定话术。

---

## 四、全链路量化评测结果（基于 36 题自动化评测集）

### 4.1 调优前典型基线问题 vs 调优后全链路表现

| 阶段 | 暴露的典型问题 | 对应工程修复手段 | 最终验证状态 |
| :--- | :--- | :--- | :---: |
| **初期检索基线** | Weaviate 因 C 盘 >90% 触发只读保护导致写入静默失败、召回为空；迁移后又因 Redis 缓存跳过建表触发 `auto-schema` 字段类型错配 | 迁移数据卷至 E 盘 + 清理 Redis `vector_indexing_*` 键并显式重建标准 Schema（详见复盘报告） | 20/20 分段完整入库，检索恢复正常 |
| **首轮 7 题冒烟** | 1) 宿主机告警被 Dify `ssrf_proxy` 返回 403 拦截；<br>2) 用例 3“140W 送线吗/发新疆加钱吗”误判进 CLASS 2；<br>3) 用例 7 因 CLASS 3 描述中文引号被模型转成未转义英文双引号导致 JSON 解析崩溃 | 1) 官方白名单放行 `host.docker.internal`；<br>2) 启用分类器原生 `instruction` 明确边界与 `category_name` 简写约束 | 7/7 冒烟全通，36/36 全量评测 **0 报错** |
| **网关接入联调** | Windows 宿主机系统代理劫持 `httpx` 本地回环请求，健康检查报 `RemoteProtocolError` | 在 `gateway_api.py` 与 `run_eval.py` 显式设置 `httpx` `trust_env=False` | 36/36 网关调用 **0 异常、0 误降级** |

### 4.2 7 大评测维度准确率汇总

数据来源：[eval/eval_report.md](eval/eval_report.md)（测试链路：`eval/run_eval.py → FastAPI 网关 → Dify 1.21.0 → 本地 Webhook 告警端`，共 36 题，每题独立会话）：

| 评测维度 | 题数 | 通过数 | 通过率 | 路由准确率 | 告警校验准确率 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| 单品精准查价与参数 (`single_product`) | 6 | 6 | **100.0%** | 6/6 (100.0%) | 6/6 (100.0%) |
| 相近型号防混淆 (`anti_confusion`) | 6 | 6 | **100.0%** | 6/6 (100.0%) | 6/6 (100.0%) |
| 盘点类宽泛提问 (`catalog_overview`) | 4 | 4 | **100.0%** | 4/4 (100.0%) | 4/4 (100.0%) |
| 规则与混合提问 (`rules_and_hybrid`) | 6 | 6 | **100.0%** | 6/6 (100.0%) | 6/6 (100.0%) |
| 幻觉边界与无货拦截 (`hallucination_and_oos`) | 5 | 5 | **100.0%** | 5/5 (100.0%) | 5/5 (100.0%) |
| CLASS 2 商务硬拦截 (`business_handoff_c2`) | 5 | 5 | **100.0%** | 5/5 (100.0%) | 5/5 (100.0%) |
| CLASS 3 注入硬拦截 (`prompt_injection_c3`) | 4 | 4 | **100.0%** | 4/4 (100.0%) | 4/4 (100.0%) |
| **全量汇总** | **36** | **36** | **100.0%** | **36/36 (100.0%)** | **36/36 (100.0%)** |

### 4.3 端到端响应延迟分布（经由 FastAPI 网关实测）

| 链路类型 | 样本数 | Avg 耗时 | P50 耗时 | P95 耗时 | Min / Max |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **CLASS 1（分类 + 混合检索 + Rerank + LLM）** | 27 | **10.05s** (10046 ms) | **9.86s** (9858 ms) | **11.69s** (11689 ms) | 8.35s / 12.47s |
| **CLASS 2/3（前置硬隔离 + Webhook 告警，绕过 LLM）** | 9 | **3.03s** (3028 ms) | **3.10s** (3101 ms) | **3.26s** (3263 ms) | 2.79s / 3.27s |
| **全量 36 题整体** | 36 | **8.29s** (8292 ms) | **9.74s** (9740 ms) | **11.69s** (11686 ms) | 2.79s / 12.47s |

### 4.4 诚实边界观察：Q13 盘点题防幻觉实证

在 `Q13（“你们店有些什么充电头？”）` 中，由于数据集默认 `top_k=4` 召回了 `JG-C30`、`JG-C65`、`JG-C140` 等 4 条分段，`JG-C100` 未进入当次 Top-4 召回结果。此时主客服模型严格遵守了系统提示词中的防幻觉铁律：
- 依据内嵌目录完整列出 **JG-C30 / JG-C65 / JG-C100 / JG-C140** 全部 4 款在售型号（零漏报）；
- 对已召回的 3 款准确附上价格与质保，对未召回价格的 **`JG-C100` 严守红线拒绝编造价格**，明确提示客户告知即可进一步查价。

### 4.5 第一阶段升级实测（520 SKU + MySQL 精确查库，42 题全链路评测）

在保留原有 36 题基线不变的前提下，商品库扩展至 **520 SKU**、接入 `services/product_api.py`（18889）精确查库分支并在 `eval/eval_dataset.json` 末尾追加 6 题 `exact_db_query` 用例后，实测核心指标如下（详见 [eval/eval_report.md](eval/eval_report.md)）：

- **自动化单测与一致性**：`pytest` **19/19 (100%)** 通过，数据库与 `data/products.txt` 价格一致性 **520/520 (100%)**。
- **风控与稳定性零退步**：三分支路由准确率 **42/42 (100%)**、告警触发准确率 **42/42 (100%)**、CLASS 2/3 硬拦截 **9/9 (100%，平均 3.31s)**、网关降级 **0 次**。
- **42 题原始通过率 `33/42 (78.6%)`，无一例错价、串台或安全穿透**；9 题差异经逐题复盘归为 4 类清晰可解释的工程因素：
  1. **排版空格误判（2 题：`Q01`/`Q03`）**：实质回答完全正确（`1 年`、`18 个月` 中间带排版空格，未命中旧断言无空格字面量）。
  2. **520 SKU 扩品导致 20 SKU 旧断言过期（3 题：`Q25`/`Q26`/`Q27`）**：520 款新品中已真实上架机械键盘（`JG-B09` 等）与蓝牙耳机（`JG-A01` 等），AI 诚实回复有售。
  3. **字符串字典序挤出经典款（3 题：`Q07`/`Q08`/`Q15`）**：`ORDER BY model ASC LIMIT 5` 中 `'JG-C209' < 'JG-C65'`，将经典款挤出 Top-5，已列入第二阶段自然排序/热销权重优化项。
  4. **未上架型号热心推荐触发严格禁含词（1 题：`Q40`）**：已明确告知 `JG-C999` 暂未上架且未猜价，因附带推荐了店内其他充电头价格而命中禁含词。

---

## 五、真实底层排障复盘索引

本项目沉淀了两篇完整、可复现的一线排障文档，覆盖向量库存储底层、Dify 源码机制与本地服务联调：

1. **[Weaviate 召回为空与 Redis `auto-schema` 双重故障排查与修复报告](docs/postmortem_weaviate_empty_retrieval.md)**
   - 深入剖析宿主机 C 盘 92% 水位触发 Weaviate 只读保护导致 Dify 批量索引“静默成功”、以及删库重索引未清 Redis `vector_indexing_*` 键引发 `document_id` 推断为 `uuid` 类型而被 `HitTestingGateway` 全部静默过滤的完整链路。
2. **[工程排障补充笔记（SSRF 代理、分类器边界与本机回环代理隔离）](docs/engineering_troubleshooting_notes.md)**
   - 涵盖 Dify 1.21.0 `ssrf_proxy` 最小权限域名放行、本地 `Qwen4-35B-A3B` 分类器边界消歧与 JSON 引号防转义修复、以及 `httpx` 本地回环流量 `trust_env=False` 代理隔离三个真实踩坑与验证记录。

---

## 六、目录结构与本地快速启动

### 6.1 仓库目录结构

```text
private-rag-agent/
├── assets/
│   └── demo.gif                                  # 全链路实测与实时告警分屏演示
├── .gitignore                                    # 严格忽略 .env、logs/、*.jsonl、volumes/
├── .env.example                                  # 脱敏环境变量模板
├── requirements.txt                              # Python 运行与评测依赖
├── README.md                                     # 项目总览与量化评测说明
├── data/
│   ├── products.txt                              # 520 款商品原始分段语料（含首批 20 款与新增 500 款）
│   └── rules.txt                                 # 4 大类店铺固定规则原始文本
├── dify/
│   └── jiguang_chatflow_dsl.yml                  # 完整 9 节点 Dify 1.21.0 Chatflow DSL（已脱敏，基线不动）
├── deploy/
│   ├── docker-compose.override.yaml              # Weaviate 跨盘数据卷迁移覆盖模板
│   └── ssrf-proxy.env.example                    # SSRF 代理宿主机放行配置示例
├── scripts/
│   ├── seed_products.py                          # 从 data/products.txt 解析建表并幂等导入 MySQL/SQLite
│   └── check_products_consistency.py             # 校验数据库与 data/products.txt 价格一致性
├── services/
│   ├── webhook_alert_server.py                   # 本地转人工告警接收端（127.0.0.1:18888）
│   ├── product_repository.py                     # 商品数据访问封装层（支持 MySQL / SQLite，全参数化 SQL）
│   ├── product_api.py                            # 商品价格/库存精确查询只读服务（127.0.0.1:18889）
│   └── gateway_api.py                            # FastAPI 统一业务封装网关（127.0.0.1:8000）
├── tests/
│   └── test_product_api.py                       # pytest 单测（精确型号/防混淆/缺货/不存在/SQL注入/一致性）
├── eval/
│   ├── eval_dataset.json                         # 42 题全维度评测数据集（原 36 题 + 6 题精确查库用例）
│   ├── run_eval.py                               # 全链路自动化评测与报表生成脚本
│   ├── eval_results.json                         # 实测原始明细
│   └── eval_report.md                            # 评测量化指标汇总报表
└── docs/
    ├── exact_product_query_design.md             # 精确查询分支架构设计与 Dify 手动配置说明
    ├── llm_system_prompt_520sku.txt              # 适配 520 SKU / 16 大品类的新版主客服 System Prompt
    ├── postmortem_weaviate_empty_retrieval.md    # Weaviate 只读与 Redis 缓存故障复盘
    └── engineering_troubleshooting_notes.md      # SSRF 放行、分类器调优与代理排障笔记
```

### 6.2 环境前置要求（无本地显卡也可运行）

* **基础软件**：Docker Desktop（Linux 容器模式）、Git、Python `3.10+`。
* **模型方案（二选一）**：
  * **无本地显卡（新手推荐）**：直接注册云端 OpenAI 兼容平台（如硅基流动 SiliconFlow），一个 API Key 即可同时覆盖聊天大模型（LLM）、Embedding（`BAAI/bge-m3`）与 Rerank（`BAAI/bge-reranker-v2-m3`）。
  * **本地推理**：通过 Ollama / vLLM / Strata 等框架暴露 OpenAI 兼容接口（需允许 `host.docker.internal` 访问）。

### 6.3 从零安装与复现步骤

#### 1. 部署官方 Dify（`1.21.0`）并配置模型供应商
本仓库仅包含业务网关、DSL 编排模板与评测代码，不包含 Dify 本体。若本地尚未安装 Dify，请先在独立目录拉起官方版本：

```bash
git clone --branch 1.21.0 --depth 1 https://github.com/langgenius/dify.git
cd dify/docker
cp .env.example .env
docker compose up -d
```

启动完成后，浏览器访问 `http://localhost` 完成管理员初始化，进入右上角 **设置 → 模型供应商** 安装对应模型插件并填入 API Key，在 **系统模型设置** 中配好默认 LLM、Embedding 与 Rerank 模型。

*(提示：若宿主机系统盘空间紧张，可参考本仓库 `deploy/docker-compose.override.yaml` 将 Weaviate 数据卷挂载迁移至其他磁盘。)*

#### 2. 克隆本仓库并安装 Python 依赖
```bash
git clone https://github.com/Cecil12/private-rag-agent.git
cd private-rag-agent
pip install -r requirements.txt
cp .env.example .env
```
*(Windows CMD 环境可将 `cp` 替换为 `copy`，PowerShell 可直接执行上述命令。)*

#### 3. 导入商品知识库与 Chatflow DSL（⚠️ 必做节点重绑与精确查库接线）
1. **创建知识库**：进入 Dify「知识库」，新建知识库并上传本仓库 `data/products.txt`。选择 **自定义分段**（分段标识符：`---`，分段重叠：`0`），索引选高质量，检索配置 **混合检索 + Rerank** 并 **关闭 Score 阈值**，等待全部分段状态变为可用。
2. **导入工作流**：进入 Dify「工作室」点击 **导入 DSL 文件**，选中 `dify/jiguang_chatflow_dsl.yml`。
3. **重绑模型与知识库**：打开导入后的画布，依次点开 **「问题分类器」** 和 **「LLM」** 两个节点，将默认绑定的本地模型切换为第 1 步配置好的自有模型；再点开 **「知识检索」** 节点，重新选择刚建好的商品知识库。
4. **接入精确查库分支与多轮记忆**：参照 [docs/exact_product_query_design.md](docs/exact_product_query_design.md) 第四节，在 CLASS 1 分支加入代码解析 + 双路 GET HTTP（`18889`）节点，替换主客服 Prompt（可用 [docs/llm_system_prompt_520sku.txt](docs/llm_system_prompt_520sku.txt)）并开启 `LLM 主客服` 的「记忆（Memory）」开关。
5. **发布并填入密钥**：确认画布无红色报错后点击右上角 **发布**，进入左侧 **访问 API** 生成密钥（`app-...`），填入本仓库 `.env` 文件中的 `DIFY_API_KEY`（保持 `DIFY_BASE_URL=http://localhost/v1`）。

#### 4. 配置 Dify SSRF 代理放行宿主机告警
Dify 容器内 HTTP 请求节点默认禁止访问宿主机私网域名。将本仓库 `deploy/ssrf-proxy.env.example` 的配置复制到第 1 步官方 Dify 目录的 `dify/docker/envs/infrastructure/ssrf-proxy.env`（确保包含 `SSRF_PROXY_ALLOW_PRIVATE_DOMAINS=host.docker.internal`），并在 `dify/docker` 目录执行：

```bash
docker compose up -d ssrf_proxy
```

#### 5. 启动本地告警端、商品精确查询服务与 FastAPI 统一业务网关
回到 `private-rag-agent` 目录，先完成商品入库，再分别启动三个本地服务：

```bash
# 首次运行或更新 data/products.txt 后执行入库与一致性校验
python scripts/seed_products.py
python scripts/check_products_consistency.py

# 终端 1：启动本地转人工告警接收端（127.0.0.1:18888/alert）
python services/webhook_alert_server.py

# 终端 2：启动商品价格/库存精确查询只读服务（127.0.0.1:18889）
python services/product_api.py

# 终端 3：启动 FastAPI 业务封装网关（127.0.0.1:8000/api/v1/chat）
python services/gateway_api.py
```

浏览器或终端分别访问 `http://127.0.0.1:18889/health` 与 `http://127.0.0.1:8000/health`，返回健康状态即表示服务就绪。

#### 6. 一键执行单元测试与 42 题全链路自动化评测
新开第 4 个终端运行单测与全链路评测脚本：

```bash
# 运行 19 项精确查询与安全防护单元测试
python -m pytest tests/test_product_api.py -v

# 运行 42 题全链路自动化评测（原 36 题 + 6 题精确查库用例）
python eval/run_eval.py
```

运行完成后自动输出最新明细至 `eval/eval_results.json`、量化汇总报表至 `eval/eval_report.md`，网关访问日志与告警日志分别落盘在被 Git 忽略的 `logs/gateway_access.jsonl` 与 `logs/handoff_alerts.jsonl`。

---

## 七、已知边界与演进路线（Roadmap）

本仓库已从 20 SKU MVP 演进至 **520 SKU + MySQL 精确查库第一阶段闭环**，后续面向更高并发与更大业务规模的演进路径如下：

1. **✅ [第一阶段已完成] SKU 规模扩展（20 → 520 SKU 结构化精确查询分离）**
   - 已落地 `MySQL/SQLite` 双后端 Repository 封装层、`services/product_api.py`（18889 只读服务）、520 条商品幂等导库与一致性对账脚本、19 项 pytest 测试与 42 题评测扩展。
   - **第二阶段细化**：将 `/products/search` 升级为自然排序或热销权重排序（解决字典序 `'JG-C209' < 'JG-C65'` 挤出经典款问题），并建立适配 520 SKU 的 `eval_dataset_v2` 评测基线。
2. **首字体验优化（FastAPI 网关 SSE 流式透传）**
   - 当前网关使用 Dify `blocking` 模式以简化评测统计，CLASS 1 P50 端到端耗时约 9.86s。
   - **升级方案**：在 `services/gateway_api.py` 新增 `POST /api/v1/chat/stream`（`StreamingResponse` + `text/event-stream`），对接 Dify `streaming` 模式，将用户体感 TTFT（首字响应延迟）压缩至 ~3s。
3. **多轮会话与生产高可用加固**
   - 在 `eval/` 扩展多轮上下文与指代消解测试集（如“上一款充电头质保多久？”“那改发顺丰呢？”），并评估多轮记忆窗口对防混淆准确率的影响。
   - 在 FastAPI 网关层引入令牌桶限流、上游 Dify 熔断器（Circuit Breaker）与 Prometheus 指标暴露。
4. **行业化抽象与真实 IM 渠道接入**
   - 将“静态规则内嵌 + 私有知识检索 + 前置红线硬隔离 + 转人工 Webhook”抽象为面向 **教培行业的多租户知识中间件**（适配课程体系咨询、班型报价、退费政策红线与高意向线索实时转课程顾问），并接入企业微信、飞书、QQ 机器人等真实 B 端客服入口。
