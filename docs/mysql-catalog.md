# 智绘本地商品库

智绘在本机的 MySQL 8.4 实例中保存商品信息和原始图片。打开快照目录下的 `index.html` 可以离线查看，即使 MySQL 已停止也能看图。商品页链接会打开对应的外部站点。

## 启动与连接

从智绘项目根目录运行。当前 Mac 已安装 MySQL 和 PyMySQL。首次在新 Mac 建库时，先执行 `brew install --skip-post-install mysql@8.4` 和 `uv sync --frozen`。

```bash
.venv/bin/python -m scripts.local_mysql start
.venv/bin/python -m scripts.mysql_catalog status
.venv/bin/python -m scripts.mysql_catalog verify
```

启动命令会在首次运行时创建实例和表。重复启动保留已有数据。实例在后台运行，关闭终端后仍可使用。没有注册开机自启，重启电脑后再次运行第一条命令。停止时执行 `.venv/bin/python -m scripts.local_mysql stop`。网页服务单独运行。

在 PyCharm 的数据库面板中新建 MySQL 数据源，填写下列信息。

| 项目 | 值 |
| --- | --- |
| 主机 | `127.0.0.1` |
| 端口 | `3307` |
| 数据库 | `mopian_catalog` |
| 用户 | `mopian` |
| 密码 | 查看本机 `runtime/mysql/client.cnf` 中的 `password` 字段 |

该账号有查询、插入和更新权限。管理账号通过项目专属 Unix 套接字操作实例。两个账号的随机密码仅写入当前用户可读的本地配置文件。请勿上传、分享或提交这些文件。数据目录为 `runtime/mysql/data`，日志为 `runtime/mysql/server.log`。保留整个 `runtime/mysql` 目录，清缓存时不要清理这里。

本机也可以在项目根目录直接打开 MySQL 命令行。

```bash
/opt/homebrew/opt/mysql@8.4/bin/mysql --defaults-file="$PWD/runtime/mysql/client.cnf" --no-login-paths
```

## 采集与导出

```bash
.venv/bin/python -m scripts.mysql_catalog collect 头戴式耳机 随行杯 背包 键盘 --platforms jd amazon
.venv/bin/python -m scripts.mysql_catalog collect 头戴式耳机 随行杯 背包 键盘 --new-only --limit 4 --platforms jd amazon
.venv/bin/python -m scripts.mysql_catalog verify
.venv/bin/python -m scripts.mysql_catalog export runtime/catalog-preview-03
```

按固定品类词查找公开页面，京东搜索不可用时会尝试项目内的品类目录。默认尝试京东和 Amazon 美国站，另可在 `--platforms` 中指定 `taobao`。用 `collect --help` 查看品类。只发品类词和页面资源请求，无需个人账号、模型密钥或付费图搜接口。遇到访问限制、验证码或不允许采集的路径会跳过。页面上未公开的价格、品牌等字段可为空。价格文本按采集时的页面保留，不代表实时价格。

上面两条采集命令可按需选择。第一条会更新已有商品，第二条用 `--new-only` 只补新商品。增量采集先排除库中已有的商品链接，再核对平台、商品号与 SKU。京东还会从 `configs/jd-catalog.json` 中的候选列表补充链接。候选需要通过商品页品类校验，结果可能不足指定数量。

`--limit` 指定每个平台每个品类的商品上限，可选 1 至 6，默认 2。每件最多取一张主图、两张详情图。校验格式、图片尺寸和可解码性后，按商品提交事务。没有有效图片的商品会跳过。相同字节的图片只存一份，图片本身不同的相似款仍可分别追溯。

导出使用新目录，包含 `index.html`、`images/`、`商品清单.csv` 和兼容批量导入的 `products.jsonl`。HTML 是导出时的快照。更新商品库后重新导出到新目录即可。导出的原图用摘要作为文件名，商品清单按品类分组，每行一款。

## 批量扩充候选

京东采集器读取与 `configs/jd-catalog.json` 同格式的品类及编号清单。多个文件按品类交替取样，采集器只在京东固定域名上构造商品链接。它会再次核对商品页标题、品类和图片。各图床独立限速，同一图床串行读取。

品牌采集器复用 `app/infrastructure/commerce/shops.py` 内的商店和品类白名单。每条来源保留品牌官网的商品页链接。首张商品图用作主图，商品描述中的静态图片可用作详情图。相册的其他角度不自动算作详情图。品牌目录的价格可能受地区影响，当前保留为空。

```bash
.venv/bin/python -m scripts.expand_jd configs/jd-catalog.json --target 1000
.venv/bin/python -m scripts.expand_brands --limit 50 --target 1000
```

`--target` 是整个 MySQL 库的商品记录数上限。扩充命令会跳过已知商品与重复主图，候选耗尽时可能提前结束。不同平台、不同规格可各自拥有一条商品记录。不要用最大自增 ID 估算商品数。

## 表与查询

[建表 SQL](../configs/mysql-catalog.sql) 包括三张表。

| 表 | 用途 |
| --- | --- |
| `products` | 商品编号、平台、SKU、标题、描述、品类、品牌、价格文本、币种、来源链接和时间 |
| `images` | SHA-256 摘要、MIME 类型、宽高、字节数和原文件内容 `content`，类型为 `LONGBLOB` |
| `product_images` | 商品与图片的关联、主图或详情图、显示顺序、图片来源及采集时间 |

下面的查询展示每一款商品的图片信息，避免一次读出所有二进制文件。

```sql
SELECT p.platform, p.product_id, p.category, p.title,
       pi.image_role, i.width, i.height, i.size_bytes,
       HEX(i.sha256) AS sha256, p.source_url, pi.source_url AS image_url
FROM products AS p
JOIN product_images AS pi ON pi.product_pk = p.id
JOIN images AS i ON i.sha256 = pi.image_sha256
ORDER BY p.id, pi.image_role, pi.sort_order;
```

## 从 MySQL 增量同步到 Agent 检索库

下列命令只需要本机 MySQL 和智绘的 Python 环境。同步直接读取数据库中的原图字节，校验摘要，再调用本地编码器。整个过程不联网，不使用对话、生图或付费图搜接口。

```bash
.venv/bin/python -m scripts.sync_mysql --dry-run --limit 20
.venv/bin/python -m scripts.sync_mysql --apply
.venv/bin/python -m scripts.mysql_catalog collect 音箱 鼠标 --new-only --platforms jd amazon --sync
```

第一条在临时副本中试跑最多 20 条待处理关联。第二条把库中素材用于本地检索。第三条在本轮采集结束后处理全库积压的关联。命令按启动时的 MySQL 快照工作，其他任务随后新增的图片可在下一轮同步。没有安装后台定时任务。可用 `--report 新文件.jsonl` 保存每个片段的结果。正式库与应用共用 `STUDIO_DATA_DIR`，默认是 `runtime/visual-library.sqlite3`。

- 主图使用前景轮廓、边缘和配色。可用时还生成 Apple Vision 特征。详情图保留原版式，长图按既有规则分段，编码空间配色、边缘和留白。
- 相同或近似图片共享向量。复用主图的详情图、低质量图和无法分离主体的图保留在 MySQL，并在同步结果中记录筛选原因。原图数、图片关联数、去重后可检索素材数和向量条数各有不同含义。
- 目标库的 `mysql_image_sync` 按版本、平台商品及 SKU、角色、图片摘要和片段保存进度。旧商品补图也会被发现。整张图的片段都处理完成才记进度，重跑会跳过已完成的关联。出现读取失败或任务中断时，修复问题后重复运行同步即可。若编码任务已达到重试上限，先运行 `.venv/bin/python -m scripts.vector_library retry`。
- 同步只增量添加图片，不会删除旧素材、对话或示例。原始导出清单的 `approved` 仍默认为 `false`。本地检索与对外发布素材的权限需要分别确认。
