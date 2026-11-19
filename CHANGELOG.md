# 迭代日志 (CHANGELOG)

> 校园失物检索平台 — 版本迭代记录

---

## V3.7.4 — 修复「只传图片无法匹配」 (2026-11-19)

### 1. 根因：按钮的 disabled 绑了一个不存在的变量 ✅
```html
<!-- 修复前 -->
:disabled="!imagePath && !text.trim()"
<!-- 修复后 -->
:disabled="!uploadedImages.length && !text.trim()"
```
`imagePath` 是 v3.6.0 改「1 张 → 1~3 张多图」时被 `uploadedImages` 取代后**残留的变量名**，
`<script setup>` 里已无此变量，模板中恒为 `undefined`。于是 `!undefined === true`，
disability 实际退化成 `!text.trim()` —— **只有文字能解锁按钮，上传图片完全不起作用**。

### 2. 后端本来就是支持的（已实测确认）✅
`/match` 的 `text` 是可选的，纯图走 `image` 通道 + 跨模态 `i2t`：

| 查询 | sim_ii | 判定分 | 等级 |
|---|:--:|:--:|:--:|
| #64 蓝牙耳机（同一张图） | 1.0000 | **0.9835** | confirmed |
| #97 丢失左边耳朵的蓝牙耳机 | 0.7973 | 0.8433 | high_suspect |

所以本次**不动打分逻辑**，只修 UI 契约。

### 3. 排查工具支持图片查询 ✅
`scripts/inspect_scores.py` 新增 `--image`（可重复，≤3 张，多图取「归一化均值再归一化」，
与 `api/items.py` 的聚合口径一致）；`--text` 改为可选，二者至少给一个。
以后排查「纯图为什么没命中」不必再改前端试。

### 4. 回归 ✅
- 新增 `test_match_image_only_without_text`：不带 `text` 必须 200、有结果、`match_source='image'`，
  并锁住「不要给 /match 加『必须有文本』前置校验」这条契约。
- `test_multi_image + test_temp_image_retention` **14 passed**；前端 `npm run build` 通过。

## V3.7.3 — 匹配图保留 + 拖拽上传 (2026-11-19)

### 1. 临时匹配图不再「用完即删」 ✅
- 旧行为：`/match` 结束就 `delete_file_if_exists` 掉本次用到的 `temp_*.{ext}`，前端 `finally` 里同步 `clearAllImages()`。
  用户改条件（换类别 / 补文字 / 切换「拾物 ↔ 失物」）重匹配时**必须重传**，图片选择器还会重开一次。
- 新行为：匹配后**保留**文件与预览，可直接二次匹配。
- 磁盘增长由 `purge_stale_temp_files()` 兜底：每次 `/temp-upload` 顺带扫一次目录，
  删除 `mtime` 超过 `TEMP_IMAGE_TTL_HOURS`（默认 **24h**）的 `temp_` 文件。
  选惰性清理而非定时任务，是因为它零调度成本、也不会在没人用时空转。
- `TEMP_IMAGE_TTL_HOURS=0` 表示永不清理（仅留档场景使用）。
- **正式图不受影响**：只匹配 `temp_` 前缀，测试 `test_purge_removes_only_expired_temp_files` 专门锁这条。

### 2. 上传区支持拖拽 ✅
- `MatchView` 上传区新增 `dragenter / dragover / dragleave / drop`，拖入时虚线转实线并高亮。
- 用 `dragDepth` 计数抵消「进入子元素也会触发 dragleave」的经典闪烁问题。
- **一次可拖多张**：按剩余名额截断（上限仍是 3 张），逐张校验扩展名与大小（≤ 5MB）。
- 点击选择同步加 `multiple` —— 此前只能一次选一张，与「最多 3 张」的提示不一致。
- 统一入口 `handleFiles(fileList)`，点击与拖拽走同一套校验，不会出现两条路径规则不同。

### 3. 上传请求超时放宽 ✅
- `tempUpload` 单独设 `timeout: 30000`（原为全局 10s）。多图 + 慢网下 10s 偏紧。

### 4. 回归 ✅
- 新增 `tests/test_temp_image_retention.py`（4 条）：匹配后文件仍在、同一 path 可连续复用、
  只清过期 `temp_`、TTL=0 不清理。
- 全量：**448 passed, 2 skipped**（跳过项为需真实权重的 smoke）；前端 `npm run build` 通过。

## V3.7.2 — 文本通道：标题关键词化 (2026-11-19)

### 1. 问题：正解的语义分低于噪声 ✅
实测查询「房卡」（v2 口径，不传类别/地点）：

| 物品 | 标题余弦 | 判定分 |
|---|:--:|:--:|
| #110 操场捡到一个宿舍**房卡**（正解） | **0.5621** | 0.5697 |
| #85 **眼镜**（无关） | **0.7725** | 0.5528 |

正解只比噪声高 0.017，全靠字面命中 `+0.12` 才排第一；标题换种说法（如「门禁卡」）就会被反超。
根因不在融合权重，而在**标题里大部分 token 是场景词**（操场 / 捡到 / 一个 / 宿舍），
Chinese-CLIP 把整句编成嵌合体，物品词被稀释。

### 2. 方案对比（`scripts/probe_text_channel.py`，10 条真实查询）✅
| 方案 | MRR |
|---|:--:|
| baseline（直接 cos） | 0.4728 |
| centered（去中心化 `cos(q−μ, t−μ)`） | 0.4411（**更差**，μ 混入长句噪声方向） |
| **keyword（标题关键词化）** | **1.0000** |

结论：只做关键词化，**不引入去中心化**（它需要维护背景均值 μ，收益反而为负）。

### 3. 新增 `app/utils/text_clean.py::clean_title()` ✅
- 优先级：`动作词后提取`（捡到/看到/发现 `X`）→ `谁的 X 丢/谁的 X` → 去地点前缀
- 再依次剥离：句首量词、残留修饰（落下的/丢失的）、指示领属（这个/我的）、
  **标点前或句末**的语气词（避免误伤「吗啡」）
- **剥空则退回原串**（如残缺标题「谁在落下」），宁可原样也不产出更差的短串
- 单字物品名（伞 / 笔 / 卡）合法保留
- 生产库 43 条标题已全部核对，「操场捡到一个宿舍房卡 → 宿舍房卡」「谁的衣服丢在了3号教学楼 → 衣服」

### 4. 接入点（三处编码源必须一致）✅
- `api/items.py` 发布 / 编辑：`title_vector = encode(clean_title(title))`
- `scripts/reembed_all_vectors.py`：换模型全量重算时同口径
- `scripts/backfill_title_vectors.py`：回填时同口径（`--all` 强制重算）
- `scripts/calibrate_v2.py`：**标定必须与线上同源**，否则线上与报告口径不一致

### 5. 效果与边界 ✅
- #110「操场捡到一个宿舍房卡」：**0.5697 → 0.8026**，`reference → high_suspect`，与第二名拉开 0.25（原 0.017）
- 文本通道：0.5621 → 0.8532
- **其他候选分数一分未动** —— 标题门控（`V2_TITLE_GATE=literal`）只放行字面命中的候选，
  非字面项仍走全文向量，改动精准落在真正相关的物品上
- 本库回填 43/43 成功；`444 passed, 2 skipped`（全量回归）
- **阈值不需要改**：评测集 `eval_set_v3.5.0` 的标题本就是干净名词，`clean_title` 对其为空操作，
  重跑标定得到的 manual 0.6763 / auto 0.7685 与改动前完全一致
- 局限：评测集未覆盖「脏标题」场景，清洗收益无法用该集量化，只能由 `probe_text_channel.py` 的真实查询体现

## V3.7.1 — 邮件推送的地点约束 (2026-11-19)

### 1. 地点不一致不发邮件 ✅
- 自动匹配命中且过邮件阈值后，再判断两件物品的 `location` 是否属于同一地点；**明确不同则不发送邮件**
- 站内通知**保持发送**（成本低、用户可自行核对），仅邮件受约束
- 地点任一方为空 → 无法判断 → **放行**，避免因信息缺失漏推
- 开关：`EMAIL_REQUIRE_SAME_LOCATION`（默认 `true`），置 `false` 可整条回滚

### 2. 新增 `app/utils/place.py::same_place()` ✅
文本启发式判定，顺序为：归一化（去空白/标点、全角转半角、小写）→ 相等 → **楼号冲突**（一/二号楼判不同）→ **方位冲突**（南区/北区食堂判不同）→ 包含关系（图书馆 ⊂ 图书馆三楼）→ 共有地标词（4号实验楼 ≈ 实验楼4-501）
- 15 条用例覆盖上述分支，全部通过
- 局限：不做地理编码，"图书馆二楼/三楼"按同地点处理（同一栋楼）

## V3.7.0 — 打分口径 v2：单分数 + 标题向量 + 字面门控 (2026-11-09)

> 目标：提高检索准确率。不是换模型，而是**修三个让正确结果拿不到分、错误结果拿到虚高分**的结构性缺陷。

### 1. 单一分数：消灭「展示分 ≠ 判定分」 ✅
- 旧口径同时返回 `score`（含时间衰减与跨模态惩罚）/ `content_score`（内容尺度）/ `reference_score`（最强通道），
  房卡（id=67）实测三者分别为 **0.5677 / 0.5677 / 0.7569** —— 界面显示 0.7569，判定用 0.5677，用户与开发者都被误导。
- v2 起 `score == content_score == reference_score`，`ranking_score = score × 时间衰减` **只用于排序**。
- 时间衰减不进判定分：阈值是在「不含时间」的内容尺度上标定的，乘进去会让 81 天前的强命中（0.905 → 0.565）被系统性过滤。

### 2. 跨模态通道：去掉硬截断（恒零缺陷）✅
- 旧逻辑把跨模态余弦线性映射到 `[0,1]` 并 **clip**；真实数据上跨模态余弦恒为 **0.107~0.191**，全部低于 `MATCH_CROSS_REF_LO=0.194` → 映射后**一律为 0**。
- 纯文字查询下退化为 `content_score = 0.75×tt`，等效门槛被抬到 `tt ≥ 0.8333`：正解房卡（tt 0.7569）被挡，错解眼镜（0.8599）漏过。
- v2 改为**仿射缩放但不截断** `(x−LO)/(HI−LO)`：正负差距放大 9.6 倍，且低于 LO 的取值保留序关系（0.1908 → −0.031）。
- 消融实测（关键教训）：直接喂原始余弦 → Precision **0.75 → 0.46**；仿射缩放但保留截断 → 两字查询全部归 0；**仿射不截断** → P 回到 0.825。

### 3. 标题独立向量 `title_vector` ✅
- 全文向量是 `encode(title + description)`，描述会把标题稀释成嵌合体（房卡：标题 1.0000 / 全文 0.7569）。
- `items` 新增 `title_vector` 列（`init_db` 内 PRAGMA 检测 + `ALTER TABLE` 幂等迁移），发布/编辑时写入，历史数据用 `scripts/backfill_title_vectors.py` 回填（本库 13 条）。
- 文本通道取 **max(标题, 全文)** 而非加权平均 —— 取 max 才能让「描述写歪了」不拖累正解。

### 4. 字面命中：短文本各向异性下的唯一确定性证据 ✅
- Chinese-CLIP 短文本余弦存在严重各向异性：查询「笔记本」对「学生证」竟有 **0.8436**，高于真解「一本蓝色的笔记本」的 0.7877。
- 新增确定性特征 `_literal_hit` → {1.0 完全相同 / 0.8 标题包含 / 0.4 仅描述命中 / 0 无重合}，乘 `V2_LITERAL_BONUS=0.15` 加分。

### 5. 标题通道信任门槛 `V2_TITLE_GATE`（本轮新发现并修复）✅
- 标题通道常开会引入新的误报：查询「房卡」对「一个手机」的**标题余弦 0.7783**（其全文仅 0.4571），直接越过手动阈值 → 搜「房卡」带出「一个手机」。
- 根因同第 4 条：两字标题的余弦普遍落在 0.75~0.85。此时唯一可信的是字面。
- 修复：仅当字面命中（≥0.8）时才允许标题通道取代全文，否则退回全文向量（`"always"` 可回滚）。
- 真实库混淆度量（`scripts/eval_literal_pairs.py`，7 条 approved 条目 / 42 对非字面配对）：
  | 门控 | 均值 | 最高 | 越阈值率 @0.6763 |
  |---|:--:|:--:|:--:|
  | `always` | 0.7299 | 0.8500 | **26/42 = 61.9%** |
  | `literal` | 0.6482 | 0.8500 | **8/42 = 19.0%** |

### 6. 阈值按口径分派 ✅
- 新增 `match_threshold(kind)`：`manual / auto / email` 三类业务门槛按 `MATCH_SCORING_MODE` 取对应字段，杜绝「改了公式忘了改阈值」。
- `/match`、`/items/{id}/matches`、自动匹配服务、`resolve_legend` 全部改走该函数。
- v2（含门控）标定结果：`V2_THRESHOLD_MANUAL=0.6763`（R≥0.90 处 P=0.8049）、`V2_THRESHOLD_AUTO=0.7685`（P≥0.90 处 R=0.5833）、`V2_THRESHOLD_EMAIL=0.8500`。

### 7. A/B 消融（`scripts/calibrate_v2.py`，`eval/eval_set_v3.5.0.json`，有效 n=78）
| 口径 | Recall@1 | Recall@3 | P@手动阈值 | R@自动阈值 |
|---|:--:|:--:|:--:|:--:|
| legacy（v3.6.x） | 0.7778 | 1.0000 | 0.7500 | 0.6111 |
| v2（标题常开） | 0.7500 | 1.0000 | 0.8250 | 0.5833 |
| v2+（字面门控） | 0.7222 | 1.0000 | 0.8049 | 0.5833 |

> 该评测集的正样本查询**被约束为不得含目标 title 原词**，因此字面特征基本为 0，且无法体现门控收益 ——
> 报告详见 `docs/review/scoring-v2-ablation.md`，真实查询形态的收益以第 5 节混淆度量为准。

### 8. 接口与可解释性
- `/match` 返回新增 `literal_hit`；`similarity`（判定分）/ `content_score` / `match_score`（排序分）三者语义显式区分。
- 新增 `scripts/inspect_scores.py`：按与线上完全相同的代码路径打印每个候选的通道拆解，答辩演示与调参排错用。

### 9. 测试
- 新增 `tests/test_scoring_v2.py`（19 例）：单分数同源、空通道、标题优于全文、无全文向量时标题通道关闭、字面分级、加分封顶、时间只进排序、阈值分派、未知 kind、legacy 回滚、**标题门控 4 例**。
- 全量：**328 passed / 2 skipped**（跳过项为需真实权重的 smoke）。

### 10. 版本
- `APP_VERSION` → `3.7.0`；`MATCH_SCORING_MODE` 置 `legacy` 可整口径回滚。

### 11. 评测集 v3.7.0：素材图重建（自包含 · 七分类 · 字面子集）✅
- **问题**：旧集锚定 `backend/uploads/` + `lost_found.db`，两者均被 `.gitignore` 排除 → 新克隆上 6 个图片引用**全缺失**；且只有 4 个类别，`包袋箱包 / 服装配饰 / 其他` 零正样本。
- **做法**：素材图（桌面 `校园失物招领-素材图`，7 类 76 张）经人工认物后写入清单，复制到 `eval/images/<ascii-slug>/`（**不受 gitignore 影响**），由 `scripts/build_eval_set_v3.7.0.py` 生成 **69 件 / 293 对**：
  改写正样本 69 + 字面正样本 69 + 跨类负 69 + **同类硬负 68** + 图片查询负 18。
- **隐私**：一张含姓名与签名的「学生请假条」刻意不收；身份证照片对**姓名行打码**（`REDACT`，只改副本）。
- **标定脚本配套**：字面查询（`literal_query=true`）**排除在阈值标定之外**、单列「手动阈值通过率」；新增**负样本切片**（跨类/同类/图片查询的均分与越阈值率）与 `P@硬负`；`auto < manual` 时显式告警（负样本偏易的信号）。
- **结果**（真实 ViT-H-14，224 对改写样本 / 69 件候选）：

  | 口径 | R@1 | R@3 | P@手动 | 同类 FP | P@硬负 | 字面通过率 |
  |---|:--:|:--:|:--:|:--:|:--:|:--:|
  | legacy | 0.8261 | 0.9275 | 0.8182 | 12/68 (17.6%) | 0.8400 | **71.0%**（最低 0.2982） |
  | v2 | 0.8986 | 1.0000 | 0.9130 | 6/68 (8.8%) | 0.9130 | 100%（最低 0.8695） |
  | **v2+（现行）** | **0.9275** | 0.9855 | **0.9265** | **5/68 (7.4%)** | **0.9265** | 100% |

  → v2+ 在每一项上领先；**legacy 有 29% 的字面查询过不了阈值**（最低 0.2982），正是旧口径「等效门槛被抬到 tt≥0.8333」的直接后果。
- **用途边界**：该集用于**口径相对比较 / 覆盖补盲 / 可复现回归**；因查询与标签同源、负样本仍以跨类为主，**不作为生产阈值重标依据**（生产仍用 v3.5.0 集）。报告见 `docs/review/scoring-v2-ablation-v3.7.0.md`。

### 12. 同义词/别名词典（`app/utils/synonyms.py`）✅
- **问题**：`V2_TITLE_GATE="literal"` 要求字面命中 ≥ 0.8 才放行标题向量，而字面是**子串匹配** →
  「校园卡 × 一卡通」「课本 × 高等数学教材」判 0，标题通道被误关，系统退化为只剩全文向量。
  用户明明知道东西叫什么，系统却不认。
- **做法**：13 组同义词（校园卡≡一卡通≡饭卡 / 门禁卡≡门卡≡出入卡 / 充电宝≡移动电源 /
  数据线≡充电线 / 耳机盒≡充电盒≡耳机仓 / 教材≡课本≡教科书 / 双肩包≡书包≡背包 /
  钱包≡钱夹≡皮夹 / 雨伞≡折叠伞≡遮阳伞≡太阳伞 / 伞套≡伞袋 / U盘≡优盘≡闪存盘 /
  保温杯≡水杯≡茶杯 / 笔记本≡记事本）。
- **四条硬约束**（导入时断言，违反即抛错）：只收「同一实物不同叫法」不收上下位；
  **不改写文本**只做同组交叉判断（否则「校园卡套」会变成「一卡通套」）；每词 ≥ 2 字；
  组内任意两词互不相含（否则子串逻辑先命中，词典形同虚设）。
- **关键发现（差点踩坑）**：词典只知道「同一类」，不知道「同一件」。v3.7.0 集上 7 对受影响，
  其中 **5 条正样本 +0.12，2 条同类负样本也 +0.12**（课本×办公软件教材、折叠伞×格纹雨伞）
  → 判别力不增，但「同类负样本最高分」从 0.7774 抬到 **0.8554，越过邮件阈值 0.85**。
  修复：同义命中强度仍记 0.8（放行门控），但加分打 3 折（`ALIAS_BONUS_SCALE=0.3`）——
  只放行通道，不放大加分。修复后同类最高分回到 **0.7774**，误报数不变。
- **效果**（v3.7.0 集，v2+ 口径）：`R@自动阈值 0.9710 → 0.9855`；R@1 / R@3 / P@手动 /
  同类 FP（5/68）/ 字面通过率（100%）全部不变。v3.5.0 集（生产锚定）指标**完全不变**，
  故生产阈值不受影响。
- **开关**：`V2_SYNONYM_ENABLED=false` 可整口径关闭（消融对比用）。
- **测试**：`tests/test_synonyms.py` 25 例（结构约束 4 + 语义 13 + 接口 4 + 门控联动 4）。
  全量 **353 passed / 2 skipped**。

### 13. 加权融合算法独立成 `app/services/fusion.py`（论文式 4-1 ~ 4-4）✅
- **动机**：答辩要能指着一段代码说"这是算法"。原实现散在 `clip_service.compute_score_v2` 与
  `config` 的十几个 `V2_*` 字段里，公式只存在于注释，论文难以引用。
- **做法**：拆成两个**纯函数**，与模型/数据库/配置完全解耦：
  - `channels_from_sims()` —— 一级：通道级加权（式 4-1 标题门控、式 4-2 仿射映射）
  - `fuse()` —— 二级：证据级加权（式 4-3 缺通道归一化、式 4-4 先验 + 字面加分）
  - `FusionWeights`（frozen dataclass）+ `with_overrides()`，参数不可变、便于消融
  - `compute_score_v2` 退化为**参数装配层**，委托 fusion 计算；数值逐位不变（353 测试全绿）
- **权重敏感性实验**（`scripts/fit_fusion_weights.py`，5×5×5 网格、目标 J=½(R@1+R@3)）：
  设计取值与搜索最优 **同分**（0.9565）；125 个组合中 **32 个（26%）落在最优值 0.5pp 内**，
  $w_{mod}$ 覆盖 0.60~1.00、$w_{cross}$ 覆盖 0.15~0.30。
  → 结论：**权重在本数据规模上不可辨识，只有比值 $w_{cross}/w_{text}$ 有意义**，
  设计取值落在平台区内。论文表述为"对参数不敏感"，而非"调到最优"。
- **论文底稿**：`docs/algorithm/weighted-fusion.md`（问题形式化 / 符号表 / 式 4-1~4-4 /
  参数来源表 / 权重平台区 / 决策规则 / 伪代码与复杂度 / 消融 / 局限）。
- **测试**：`tests/test_fusion.py` 24 例（仿射三点定标 + 不截断、门控回退、缺通道归一化、
  先验与封顶、与 `compute_score_v2` 数值一致性）。

### 14. 发布者撤销认领：补上「认领中」的回退回路 ✅
- **问题**：同意认领后物品 `active → claiming`，公共大厅立即不可见（列表硬过滤 `status='active'`）、
  详情页对非属主 404。若申请人爽约，**只有管理员**能通过后台把状态改回 `active`，
  发布者没有自救入口 → 物品"静默下架"，且没人知道原因。
- **新增** `POST /api/claims/{id}/revoke`（`claims.py`）：
  - 权限：物品发布者或管理员；拒绝非属主（403）；
  - 前置：申请为 `1（已通过）` 且物品为 `claiming`（若已 `claimed` 说明交接完成 → 400）；
  - 动作：申请 `→ 4（已撤销，review_remark="发布者撤销认领"）`，物品 `claiming → active`，
    事务内带状态条件更新（`WHERE status=1` / `WHERE status='claiming'`），并发下第二个请求 409/400；
  - 通知：站内 + 邮件通知**申请人**（与申请人主动撤销的通知方向相反）。
- **前端**：`ClaimsPanel.vue`「收到的申请」页，`status===1 && item_status==='claiming'` 时显示
  「撤销认领」按钮（二次确认，文案说明适用于未按时交接）。
- **测试**：`tests/test_claims.py` +4 例（正常撤销后物品回到公共列表、非属主 403、
  交接完成后 400、重复撤销 400）。全量 **383 passed / 2 skipped**；`vite build` 通过。

### 15. 修复「同意认领后，认领中心点不进详情页」✅
- **现象**：物品进入 `claiming` 后，申请人从「个人中心 → 认领中心」点物品 → 详情页显示
  「物品不存在」；发布者能跳转，但页面弹窗同样提示「物品不存在」。
- **三个独立成因**（都在“非 active 即不可见”这条过度简化的规则上）：
  1. `GET /api/items/{id}` 对非属主要求 `status='active'` → 申请人 404。
     **但 `claims.py` 的分级可见设计恰恰要求“同意后申请人能看到发布者完整号码”，
     这条链路在页面上根本走不到**；
  2. `GET /api/items/{id}/similar` 与 `GET /api/comments/item/{id}` 同样只认 `active` → 返回 404，
     被前端全局拦截器 `ElMessage.error` 弹成「物品不存在」。发布者虽能看详情，也躲不过这两个子请求；
  3. 前端 `loadClaimState()` 以 `canClaim`（要求 `status==='active'`）作门控 → 物品变 `claiming`
     后**根本不去拉** `claimStatus` / `ownerContact`，即使后端已返回完整号码也不会展示。
- **修复**：
  - `items.py::get_item`：可见性改为「已审核 + （active **或** 该用户是 `status∈{1,3}` 的申请人）」。
    新增 `_is_claim_party()`，只认已通过/已完成，**待审核不享受例外**（否则“提交申请即可围观”）。
  - `items.py::similar_items`：只要求 `review_status='approved'`（相似推荐只读、不涉隐私）。
  - `comments.py::_item_visible`：同步去掉 `status='active'` 限制（留言对已认领物品保留展示有意义）。
  - `ItemDetailView.vue::loadClaimState`：门控从 `canClaim` 改为「是否登录」，未登录才跳过。
- **测试**：`tests/test_claims.py` +4 例（申请人可开详情并拿到 `owner_contact` 完整号码、
  无关用户仍 404、属主的详情+相似+留言全 200、完成后双方仍可回看）。
  全量 **387 passed / 2 skipped**；`vite build` 通过。

### 16. 收紧相似推荐门槛 + 等级与分数同源 ✅
- **现象**：详情页「相似推荐」把 **69.7%** 的「笔记本 × 学生证」推出来，并标注**高度疑似**。
- **两个独立原因**：
  1. `similar_items` 的展示门槛取 `match_threshold("manual")`（0.6763）—— 相似推荐是
     **系统主动呈现**（用户没在搜），误报成本高于手动检索结果，不该与手动列表同档；
  2. `level` 由 `build_evidence()` 按**单通道阈值**（文-文 ≥ 0.606）判定，与 v2 的单一判定分
     脱节。短标题的两字词余弦普遍 0.75~0.85 → 一条 0.697 的弱相关因为「标题余弦 0.84」
     被判成 high_suspect，界面上出现「69.7% + 高度疑似」自相矛盾。
- **修复**：
  - `similar_items` 门槛改为 `match_threshold("auto")`（0.7685）；0.70 的弱相关不再上详情页。
  - 新增 `clip_service._level_from_score()`：v2 下等级由**判定分**决定，与三档阈值一一对应
    （≥0.85 confirmed / ≥0.7685 high_suspect / ≥0.6763 related / 其余 reference），
    `basis` 仍由通道给出（保留可解释性）。
- **测试**：`test_similar_recommend.py` +1（0.70 不进、0.90 进，且门槛取 auto）；
  `test_scoring_v2.py` +2（等级随分数分档、0.68 的弱匹配不得标高度疑似）。
  全量 **390 passed / 2 skipped**。

### 17. 取消管理员对已发布物品的编辑豁免 ✅
- **理由**（用户提出，属实）：管理员能改数据本身就是风险 —— 一次「顺手改标题/换图」
  会让「已审核」退化成**一次性动作**，且改动**不留审核痕迹**（`reviewer_id` / `review_time`
  仍是原审核人，事后无法判断线上内容是否等于被审内容）。
- **改动**：
  - `items.py::update_item`：`if item['review_status'] == 'approved'` → 403，**不再区分角色**
    （原为「仅拒绝非管理员」）。提示语改为「请联系管理员下架后重新发布」。
  - `ItemDetailView.vue::canModify`：去掉 `authStore.isAdmin ||`，已通过物品对**所有人**隐藏「编辑物品」，
    仅保留「删除」与状态操作。
- **管理员的替代手段**（均有留痕）：`PUT /api/admin/items/{id}/status` 下架/关闭、
  `DELETE` 删除、审核队列处置。**待审核/已驳回**的物品仍可编辑（纠正错误→重新送审）。
- **测试**：`test_items.py` +2（管理员改已通过物品 → 403 且内容未变；管理员改待审核物品仍 200）。
  全量 **392 passed / 2 skipped**。

### 18. 修复「发布者点认领通知无反应」✅
- **现象**：认领流程启动后，**申请人**能从消息页跳到物品详情，**发布者**点了没反应。
- **原因**（不是缺设计，是链接写错）：`claims.py` 给发布者的两条通知用了
  `link="/claims/received"`，而前端路由只有 `/claims` + `?tab=received`，
  **没有 `/claims/received` 这个路径** → `router.push` 匹配不到路由，静默失败。
  申请人的通知一直写的是 `/items/{item_id}`，所以正常。
- **修复**：
  - `create_claim`（收到申请）与 `cancel_claim`（申请被撤销）两处链接改为 `/items/{item_id}`：
    发布者点开即到物品详情，页面已内置「有用户申请处理该物品 + 处理申请」入口，再跳认领中心；
  - 前端 `NotificationsView.vue` 增加 `LEGACY_LINK_MAP`：**库中已存在的旧通知**
    （`/claims/received`）点击时映射到 `/claims?tab=received`，避免存量数据继续点不动；
  - 全仓核对其余通知链接：`/items/{id}`、`/reports/mine`、`/announcements/{id}` 均为有效路由。
- **测试**：`test_claims.py` +1（收到申请/撤销申请两条通知的 link 均为 `/items/{id}`，
  且不再出现 `/claims/received`）。全量 **393 passed / 2 skipped**；`vite build` 通过。

### 19. 邮件统一 HTML 版式（此前通知邮件全是纯文本）✅
- **现象**：所有邮件都没有格式（用户反馈）。
- **根因**：`notification_service.send_notification()` 调用的是
  `send_email(email, title, content, html=False)` —— **认领申请 / 审核通过 / 驳回 / 撤销 /
  举报处理 / 交接完成**全部走这条路径，正文被当作 `text/plain` 原样发送。
  只有「匹配通知」和「公告」两处手写了 HTML，所以只有它们有版式。
- **修复**：
  - `email_utils.render_email_html()`：统一模板（560px 卡片 + 品牌绿 `#0F6E56` + 标题 +
    正文 + 可选按钮 + 页脚），正文默认 **HTML 转义 + 换行转 `<br>`**，防用户输入（物品标题等）注入；
    公告富文本用 `escape=False`。
  - `send_email()` 增加 `text` 参数：`html=True` 时构造 **`multipart/alternative`**
    （`text/plain` 降级 + `text/html`），不支持 HTML 的客户端至少能读到纯文本；
    未传 `text` 时用 `html_to_text()` 自动抽取。
  - `send_notification()` 改走模板；`announcements` 公告邮件去掉手写 HTML 复用模板；
    `send_match_notification()` 也统一到同一版式（顺带把「参考相似度」文案改为「判定分」，
    与界面口径一致）。
  - `notification_service` 改为 `email_utils.send_email(...)` 模块属性调用 ——
    原来的 `from ... import send_email` 是独立绑定，测试里的 monkeypatch 打不中。
- **测试**：新增 `tests/test_email_format.py` 10 例（模板结构/转义/绝对链接/无链接无按钮/
  换行、`multipart/alternative` 双段、纯文本单段、通知必须走 HTML 且保留纯文本副本）。
  全量 **403 passed / 2 skipped**。

### 20. 冗余文件与死代码清理 ✅
- **删除**：
  - `scripts/_send_test_mail.py`（与 `send_test_mail.py` 重复的临时脚本）；
  - `clip_service._map_cross_unclipped()` —— 算法已迁到 `fusion.affine_cross`，
    该方法只剩一处 docstring 引用（已改为指向 fusion），属**死代码**；
  - 10 个文件中的无用导入：`logger.py`(os)、`validators.py`(re)、`api/auth.py`(FileResponse)、
    `api/notifications.py`(mark_notification_read)、`utils/file.py`(os)、`inspect_scores.py`(Dict)、
    `build_eval_set_v3.7.0.py`(sys)、`test_ablation_study.py`/`test_clip_load_singleflight.py`(pytest)、
    `test_match_scale_consistency.py`(os, sys)。
- **核查后判定「不是冗余」而保留**：`verify_real_clip.py`（真机权重校验，文档引用）、
  `eval_literal_pairs.py`/`fit_fusion_weights.py`/`inspect_scores.py`/`calibrate_v2.py`（论文实验链）、
  `eval_set_v3.5.0.json`（生产阈值标定集，v3.7.0 集不替代它）、全部 views/components 与 `api/*.js`
  （均有路由或组件引用）。
- **有意保留的两处「并存」**：`_map_cross`（legacy 的 clip 映射）与 `fusion.affine_cross`
  （v2 的不截断仿射）分别服务两套口径，**不是重复实现**，删任一都会破坏对应口径。
- **未清理（附理由）**：`__pycache__`（395 目录 / 3089 文件）与 `.pytest_cache` 均在 `.gitignore`，
  清除对仓库无影响且会触发沙箱批量删除确认；`frontend/dist`（3.9M）为可重建产物；
  `lost_found.db.bak-*` ×3（真实数据备份）与 `logs/`（排查依据）建议保留。
- **验证**：全量 **403 passed / 2 skipped**；`app/`、`scripts/`、`tests/` 全文件 AST 语法检查通过。

### 21. 移除深色模式，改为明色单主题 ✅
- **现象**：切到暗色后 UI 紊乱，管理后台尤其明显（表格、下拉、弹窗、表单黑白混排）。
- **根因**：这是一套**半成品暗色**——`theme.css` 的 `[data-theme="dark"]` 只额外覆盖了
  `el-table / el-dropdown-menu / el-popper / el-message-box / el-dialog` 五六个组件，
  其余 Element Plus 组件仍走亮色变量；而业务侧只反转了 44 个设计令牌。
  组件库与自绘样式各亮一半，必然花。**半套暗色比不做更糟**。
- **处理**（全链路移除，避免"删了按钮但系统暗色仍触发"）：
  - 删除 `src/composables/useTheme.js`（含 `localStorage` 持久化与 `prefers-color-scheme` 监听）；
  - `DefaultLayout.vue`：删主题按钮（Moon/Sunny）、`useTheme` 导入与 `.theme-btn` 样式；
  - `theme.css`：删除末尾 `[data-theme="dark"]` 整段（97 行，文件 718 → 619 行）；
  - `AdminStatsView.vue`：图表主文字色不再按主题分支，固定深墨色。
- **安全性校验**：脚本比对了暗色块定义的 **44 个 CSS 变量**，全部在亮色 `:root` 中仍有定义
  → 删除不会产生 `undefined` 变量；全仓 `data-theme / useTheme / toggleTheme / app-theme`
  残留为 **0**；`vite build` 通过。
- **代价**：放弃"跟随系统暗色"这一卖点；已有用户 localStorage 里的 `app-theme` 变成死数据，
  不影响渲染（没有代码再读取）。

### 22. 核实 `closed` 状态并补全管理后台状态列 ✅
- **疑问**：管理后台「状态」筛选里的「已关闭」是否属于弃用的旧设计？
- **核实结论：不是弃用**，`status='closed'` 有三条活跃写入路径：
  1. 账号注销 / 管理员删除用户 → 其 `active/pending` 物品置 `closed`（`auth.py`、`admin.py`）；
  2. 管理员批量操作「关闭」（`admin.py` 批量分支）；
  3. 管理员单个物品「关闭」（`PUT /api/admin/items/{id}/status` 允许 `active|closed|claimed`）。
  语义上 `closed` = **下架**（不再公开展示），与 `claimed`（已找回/已归还）不同，不可合并。
  只因库里暂无该状态记录（现为 claimed 7 / active 6），所以日常看不到。
- **顺手修的真实缺陷**：管理后台物品表格的状态列只处理了 `active/claiming/pending/claimed`，
  其余落到 `v-else` 直接渲染英文原值——`closed` 会显示成 `closed`，`rejected` 会显示成 `rejected`。
  已补 `closed → 已关闭（灰色描边）`、`rejected → 已驳回（红色描边）`。
- **文档化**：`database.py` 的 `items.status` 旁补了枚举说明，并标注 **`done` 是遗留值、
  当前无任何代码写入**（SQLite 无法原地改 CHECK 约束，保留以兼容老库）。
- **验证**：`vite build` 通过；`database.py` 语法检查通过。

### 23. 移除管理员手动「关闭」，`closed` 降级为系统内部状态 ✅
- **决策依据**：用户确认「关闭」不在需求设计内；它与「删除」功能重叠（删除是硬删除，关闭是保留数据停止展示），
  且管理后台暴露一个没有需求支撑的操作按钮，答辩时无法解释来源。
- **移除**（手动路径）：
  - `PUT /api/admin/items/{id}/status`：允许值从 `active|closed|claimed` 收紧为 **`active|claimed`**；
  - `POST /api/admin/items/batch`：action 白名单从 `approve|close|delete` 收紧为 **`approve|delete`**，
    并删除 `close` 分支；
  - 前端 `ItemManage.vue`：删除行操作「关闭」、批量工具栏「关闭」按钮、状态筛选「已关闭」选项。
- **保留**（系统兜底，**不可删**）：`closed` 仍由「删除用户 / 账号注销」写入
  （`admin.py`、`auth.py`），保证物品保留数据但停止展示，避免挂在已注销账号下的僵尸帖。
  表格状态列保留 `closed → 已关闭` 的展示分支。
- **测试**：新增 `tests/test_admin_item_actions.py` 4 例 —— 单个关闭 400 且数据未变、
  批量关闭 400、**删用户后物品仍自动 closed**（锁住兜底）、`claimed` 仍可设置（防止误删过头）。
  全量 **407 passed / 2 skipped**；`vite build` 通过。
- **文档**：SRS/PROJECT 的批量接口与 `status` 枚举说明更新为「`closed` = 系统内部状态」。

---

## V3.6.3 — 消除「启动后首个请求 10 秒超时」(2026-11-08)

### 现象
冷启动后第一次发布物品 / 智能匹配，前端必弹 `timeout of 10000ms exceeded`；刷新页面后物品已发布成功、匹配结果也在——即后端其实算完了，只是响应晚于前端放弃。

### 根因 ✅（日志实测）
- 前端 `request.js` 全局 `timeout: 10000`；后端 `clip_backend._ensure_loaded` 为**懒加载**，`main.py` 的 `lifespan` 只做 `init_db()`，**没有预热**。
- 首个触发 CLIP 的请求承担全部冷启动成本：日志「正在加载 → 加载完成」实测 **7.9 / 8.6 / 11.5 / 13.6 / 15.1 / 17.6 / 18.6 s**（典型 11~15s），**必然越过 10s**。
- 成本构成（本机实测）：权重 3653.3 MiB（本地已缓存，**不联网**）、`import torch` 2.9~4.2s、`import cn_clip` 1.8s、`torch.load` 1.9s；主体是模型构造——957.6M 参数（783 张量 / fp32 3.57GB），`cn_clip` 走「随机初始化 → `convert_weights` 转 fp16 → `load_state_dict` → CPU 分支 `model.float()` 转回 fp32」，同一份权重在内存里搬运约 19GB。
- 波动到 18.6s 的原因：加载峰值内存 ≈ 7GB（state_dict 3.57 + 模型 3.57），而机器空闲仅 6.7GB → 触发换页。

### 修复
1. **启动预热**（`main.py`）：`lifespan` 起后台守护线程 `clip-warmup` 调一次 `get_text_feature`，把 8~18s 挪出用户请求。**不阻塞端口监听**——同步 await 会让端口在该窗口内不可用，前端先启动时直接连接失败。
   - 新增开关 `CLIP_WARMUP_ENABLED`（默认 `true`，置 `false` 回滚为纯懒加载）。
   - 预热失败只记 `warning`，不阻断启动；首个业务请求会重新尝试并抛明确错误。
2. **加载单飞锁**（`clip_backend.py`）：`_ensure_loaded` 改为「快路径判断 + `threading.Lock` 内双检」，真正加载下沉到 `_load_model()`。
   - 修复已发生的真实缺陷：日志 2026-10-18 09:06/09:07 出现**两次「正在加载」+ 两次「加载完成」**（14.46s / 24.65s），即两个并发请求**各加载一份 3.6GB 模型**，内存翻倍。
   - `OpenClipBackend` 同步加锁；`clip_service._initialize` 也加锁双检（预热线程与首个请求可能并发进入）。
3. **版本**：`APP_VERSION` → `3.6.3`。

### 测试
- 新增 `tests/test_clip_load_singleflight.py`（5 例）：并发 5 线程只加载 1 次、已加载走快路径、预热失败不抛、预热确实调用文本塔、开关默认开启。

### 已知边界
- 预热期间（启动后约 10~20s 内）进来的请求会在加载锁上排队，仍可能等满整个加载时间；若演示时「启动即点发布」，可等日志出现 `CLIP 预热完成` 再操作。
- 前端未改动：仍为全局 10s。若后续换机器/换模型导致加载超出窗口，建议对发布与匹配接口单独放宽 timeout。

## V3.6.2 — 会话机制重构：30 分钟滑动会话 + 重启失效 (2026-11-08)

### 1. 会话有效期：7 天单 token → 30 分钟滑动会话 ✅
- `config.py`：`JWT_EXPIRATION`（天）替换为 `ACCESS_TOKEN_MINUTES=30`；`ACCESS_TOKEN_RENEW_MINUTES` 默认 None → 派生「有效期 - 1」，即每次鉴权请求续满期
- `dependencies/auth.py`：`renew_token_if_needed()` —— 剩余有效期不足阈值时，通过响应头 `X-Renewed-Token` 下发新令牌
- `main.py`：CORS 增加 `expose_headers=["X-Renewed-Token"]`，否则浏览器 JS 读不到该头
- 前端 `request.js`：响应拦截器静默替换本地令牌（请求拦截器每次从存储读取，无需改 store）
- 效果：页面开着（未读数 30s 轮询）持续续期；**离开页面超过 30 分钟 → 令牌过期 → 必须重新登录**

### 2. 服务重启即失效（boot id） ✅
- `auth.py` 增加进程级 `BOOT_ID`（uuid4），签发时写入 `boot` 声明，校验时与当前值比对
- 后端重启后，重启前签发的所有 token 立即失效，强制重新登录（与 `uvicorn` 单进程部署匹配，启动脚本无 `--reload`）

### 3. 修复 401 后无法跳转登录页 ✅
- 根因：旧逻辑只 `removeToken()`（清浏览器存储），Pinia `authStore.token` 仍为旧值 →
  `/login` 命中 `requiresGuest` 被重定向回 `/items`；同时 30s 轮询继续发请求，无令牌 → FastAPI `HTTPBearer` 返回 **403**
- 修复：401 改为 `useAuthStore().logout()` 全量清理 + `handling401` 单飞（并发 401 只弹一条提示、只跳一次）
- `router.beforeEach` 增加一致性兜底：store 有 token 但存储已空 → 强制 logout
- 后端 `HTTPBearer(auto_error=False)`：未携带凭证统一返回 **401**（此前为 403，与「账号被禁用」语义混淆）

### 4. 未读数请求去重 ✅
- `DefaultLayout`：移除 `onMounted` / `watch(route.path)` 中的 `refreshUnread`，首次拉取统一由 `router.afterEach` 负责（单次加载 2~3 次 → 1 次）

### 5. 启动时会话校验：消除「先闪一下首页再提示过期」 ✅
- 根因：`beforeEach` 是同步守卫，只能判断 token **存在**，无法判断**有效**；`/items` 等页均已 `requiresAuth`，但守卫先放行了，直到首个 API 401 才回退 → 必然先渲染再跳转
- `stores/auth.js` 新增 `verifySession()`：调用 `GET /api/me` 确认令牌；401/403 → `logout()`，网络异常（后端未启动）保留凭证不误伤
- `router/index.js`：守卫改 `async`，首次携带 token 的导航先 `await verifySession()` 再放行；导航完成前目标组件不渲染
- `api/auth.js`：`getMe(config)` 支持透传配置；`request.js` 支持 `silentAuth` —— 校验失败**不弹「登录已过期」**，由守卫直接落到登录页
- `main.js`：改为 `router.isReady().then(mount)`，避免 App 先用 `START_LOCATION` 的默认 meta 渲染出布局
- `index.html`：`#app` 内置「正在加载…」占位，校验期间不白屏

### 6. 文档
- `PROJECT.md` 环境变量说明同步为新会话参数

## V3.6.1 — 联系方式可见性调整 (2026-10-18)

### 1. 认领通过后可见完整号码 ✅
- `GET /api/claims/{id}`：status∈(1,3) 时返回 `owner_contact`（**完整**号码，用于线下交接）；未通过仍为 null，发布者/管理员侧为 null
- 字段由 `owner_contact_masked` 改为 `owner_contact`，前端 `ItemDetailView` 同步：通过申请后展示完整号码，并隐藏公开侧脱敏行

### 2. 补齐公开接口脱敏（此前遗漏） ✅
- `GET /api/items/`、`GET /api/items/{id}`：非发布者且非管理员，`contact` 一律返回 `138****1234`（此前直接下发明文）
- 详情接口新增 `contact_masked` 标记，前端显示「为保护隐私已脱敏」提示
- `mask_phone()` 抽到 `backend/app/utils/privacy.py`，claims / items 共用同一口径

### 3. 审核通过后不可编辑（只能删除） ✅
- `PUT /api/items/{id}`：发布者对 `review_status='approved'` 的物品编辑返回 **403**（「该物品已审核通过，无法修改；如需更正请删除后重新发布」），管理员不受限
- 前端：详情页隐藏「编辑物品」并给出说明；个人中心「我的发布」对已通过物品隐藏编辑按钮；`/publish?edit=` 直达时拦截并跳回详情
- 删除能力保持不变

### 4. 测试与文档
- `tests/test_items.py` 新增 2 例（详情三方视角 / 列表脱敏）；`tests/test_claims.py` 1 例改为断言完整号码
- `pytest tests/test_items.py tests/test_claims.py tests/test_multi_image.py tests/test_admin.py` → **49 passed**
- SRS / PROJECT / README 中「脱敏」相关表述同步为「分级可见」

## V3.6.0 — 融合参考项目八大设计：社区化与运营闭环 (2026-10-14)

### 迭代目标
对照参考项目 campus-lost-and-found-ai 的功能面，补齐社区类业务功能（认领闭环/举报/留言/多图/统计看板/内容运营），并让证据链在前端可见——同时**零破坏**既有匹配口径（三检索模式/阈值标定/229 项契约测试）。

### 1. 认领闭环升级 ✅
- 新增 claims 表（status 0待审核/1已通过/2已拒绝/3已完成/4已撤销），`backend/app/api/claims.py` 全套端点
- 防冒领：申请需物品特征描述 + 可选证明图（proof_ 前缀持久文件，独立于 temp_ 清理）
- 互斥审批：同意时同一事务内自动拒绝同物品其他待审核申请，物品置「认领中」（items.status 枚举新增 claiming，SQLite CHECK 表重建迁移）
- 隐私：联系方式脱敏（138\*\*\*\*1234），仅申请通过后对申请人可见
- 兼容：`POST /items/{id}/claim` 保留为薄包装、`mark-claimed` 联动已完成申请且计数器不重复计数（v3.5 契约不破）

### 2. 举报体系 ✅
- reports 表（5 类举报 + handle_status 0/1/2 处理留痕：结论/处理人/时间），`backend/app/api/reports.py`
- 举报人「我的举报」进度卡片；管理端并排详情（举报内容 × 被举报物品快照）

### 3. 留言互动 ✅
- comments 表（parent_id 楼中楼、公开可见/登录可发/本人可删/管理员隐藏、删除父留言级联删回复），`backend/app/api/comments.py`

### 4. 多图上传与多图综合评分 ✅
- items 新增 cover_image/images（JSON 有序列表）/is_recommend；发布/编辑支持 1-3 张、首图封面、拖拽排序（原生 HTML5）
- **仅封面参与向量检索**（匹配口径零改动）；多图匹配聚合 = 各图向量 L2 归一化 → 均值 → 再归一化（查询侧向量层面）

### 5. 管理端统计看板 ✅
- `/stats/admin/overview|recovery|publish-trend|category-pie` 四端点（找回率仪表盘/近30天趋势/分类占比，北京时间口径复用）
- 前端 AdminStatsView（指标卡 + gauge + 折线 + 环形图），图表色板经 dataviz 验证器校验

### 6. 相似推荐与首页推荐位 ✅
- `GET /items/{id}/similar`：复用 compute_match_detail 同口径打分，失物推招领/招领推失物
- `GET /items/recommend` + 审核端「设为推荐」开关，首页「为你推荐」板块

### 7. 证据链可视化 ✅
- 匹配结果展示证据等级徽章（高度确定/高度疑似/可能相关/仅供参考）+ 命中依据文案（与后端 LEVEL_TEXT/BASIS_TEXT 对齐），后端零改动（CHANGELOG §14 遗留项）

### 8. 内容运营模块 ✅
- 轮播图（排序/启停/跳转）、分类表化（种子 7 类 + 使用中删除保护 + 排序）、公告草稿/发布分离（status 列 + publish/unpublish）

### 测试与质量
- 新增 9 个测试文件共 75 例（claims/reports/comments/banners/categories/stats_admin/multi_image/similar_recommend/announcement_draft），全套 **302 passed / 2 skipped**
- 真实库迁移实测：9 行数据完整保留、幂等可重复执行（迁移前备份 `backend/lost_found.db.bak-20261014-105411`）

### 9. 版本与文档同步 ✅
- `APP_VERSION` 3.5.0 → **3.6.0**；PROJECT.md / SRS.md / README.md / docs/README.md 全面同步
- 本轮同步同时补齐 V3.5.0 遗留的「文档全面同步」欠账（§14 遗留项）：三检索模式 / 主辅证据权重（0.75 / 0.75 / 0.25）/ 跨模态尺度映射（0.194→0.298）/ 证据链（level·basis·channels）/ 时间衰减调参（240 天 · 下限 0.6）/ 三档阈值标定值（MANUAL 0.624956 · AUTO 0.733952 · EMAIL 0.832069）/ 自动匹配改用 `content_score` 判定

---

## V3.1 — 体验增强迭代 (2026-06-29)

### 迭代目标
依据 [PROJECT.md](PROJECT.md) 中 V3.1 路线图，在不破坏现有功能的前提下增强用户体验。

---

### 1. 骨架屏组件化 ✅

**改动文件：**
- `lost-found-frontend/src/components/SkeletonCard.vue`（新建）
- `lost-found-frontend/src/views/HomeView.vue`（修改）

**实现内容：**
- 抽取 `.skeleton` 相关 HTML/CSS 为独立的 `<SkeletonCard />` 组件
- 组件复用全局 `@keyframes shimmer` 动画
- HomeView 从内联骨架 HTML 迁移至 `<SkeletonCard>`，加载时渲染 6 个占位卡片
- 后续可直接在 MatchView、NotificationsView 等列表页复用

---

### 2. 深色模式 ✅

**改动文件：**
- `lost-found-frontend/src/styles/theme.css`（追加 120+ 行）
- `lost-found-frontend/src/composables/useTheme.js`（新建）
- `lost-found-frontend/src/layouts/DefaultLayout.vue`（修改）

**实现内容：**
- 完整暗色主题 CSS 变量覆盖（品牌色提亮、中性色反转、阴影加深）
- Element Plus 暗色组件精细适配（表格/下拉菜单/弹出框/对话框）
- `useTheme` 组合式函数：
  - 首次访问自动检测系统 `prefers-color-scheme`
  - 手动切换后写入 `localStorage` 持久化
  - 监听系统主题变化（仅用户未手动设置时生效）
- DefaultLayout Header 添加 🌙/☀️ 主题切换按钮（圆形图标按钮，悬停高亮）
- `color-scheme: dark` 声明确保原生表单控件同步

---

### 3. 个人中心页面 ✅

**改动文件：**
- `backend/app/api/auth.py`（新增 `PUT /api/me` 端点）
- `lost-found-frontend/src/views/ProfileView.vue`（新建）
- `lost-found-frontend/src/api/auth.js`（新增 `updateProfile`）
- `lost-found-frontend/src/router/index.js`（新增 `/profile` 路由）
- `lost-found-frontend/src/layouts/DefaultLayout.vue`（修改下拉菜单）

**实现内容：**

**后端：**
- `GET /api/me` 响应扩展：新增 `phone`、`email`、`created_at` 字段
- `PUT /api/me` 新增端点：
  - 支持更新密码（bcrypt 重新哈希，完成后强制重新登录）
  - 支持更新邮箱（格式校验）
  - 支持更新手机号（11 位校验）
  - 参数化查询防注入

**前端：**
- 双栏布局：左侧用户信息卡片（头像、ID、注册时间、联系方式），右侧修改表单
- 修改密码表单（含验证 + loading + 成功后自动退出）
- 联系方式表单（手机号 + 邮箱，更新即时刷新）
- 用户下拉菜单「个人信息」从 Toast 升级为导航至 `/profile`

---

### 4. 物品认领确认流程 ✅

**改动文件：**
- `backend/app/api/items.py`（新增 `POST /{id}/claim` + `PUT /{id}/claim/confirm`）
- `lost-found-frontend/src/api/items.js`（新增 `claimItem`、`confirmClaim`）
- `lost-found-frontend/src/views/ItemDetailView.vue`（新增认领 UI）

**实现内容：**

**后端：**
- `POST /api/items/{id}/claim` — 申请认领：
  - 校验：不能认领自己的物品、物品必须为 active+approved
  - 防重复：同一物品同一用户不可重复申请
  - 发送站内通知给物品发布者（标题含认领人用户名）
- `PUT /api/items/{id}/claim/confirm` — 确认/拒绝认领：
  - 仅物品发布者（或管理员）可操作
  - 确认：物品状态 → `claimed`，标记相关通知为已读
  - 拒绝：不改变物品状态
  - 结果通知发送给认领申请人

**前端：**
- 非本人查看活跃物品时，显示绿色「申请认领」提示卡片
- 物品发布者看到待处理认领通知时，显示橙色确认/拒绝操作区
- 点击认领 → 确认弹窗 → API 调用 → 成功反馈
- 确认认领后物品详情即时刷新（状态变为「已认领」）

---

### 5. 30 秒轮询未读通知数量 ✅

**改动文件：**
- `lost-found-frontend/src/layouts/DefaultLayout.vue`（修改）

**实现内容：**
- `onMounted` 中启动 `setInterval(refreshUnread, 30000)`
- `onUnmounted` 中 `clearInterval` 防止内存泄漏
- 保留原有的路由切换时拉取（`router.afterEach`），双保险机制
- 导航栏铃铛图标实时显示最新未读数

---

### 构建验证

```
✓ 1673 modules transformed (+5 new modules)
✓ built in 966ms
✓ 零错误（仅 @vueuse/core 第三方 INFO）
```

新增模块：`SkeletonCard.vue`、`ProfileView.vue`、`useTheme.js`

### 功能测试

| # | 测试用例 | 结果 |
|---|---------|:--:|
| 1 | 骨架屏组件渲染（HomeView 加载态） | ✅ |
| 2 | 深色模式切换 + 持久化 | ✅ |
| 3 | 系统主题自动检测 | ✅ |
| 4 | `GET /api/me` 返回 phone/email/created_at | ✅ |
| 5 | `PUT /api/me` 更新密码 | ✅ |
| 6 | `PUT /api/me` 更新联系方式 | ✅ |
| 7 | 个人中心页面渲染 | ✅ |
| 8 | `POST /api/items/:id/claim` 认领申请 | ✅ |
| 9 | 防重复认领 | ✅ |
| 10 | `PUT /api/items/:id/claim/confirm` 确认认领 | ✅ |
| 11 | 物品状态变为 claimed | ✅ |
| 12 | 认领 UI 正确显示/隐藏 | ✅ |
| 13 | 30 秒轮询未读数量 | ✅ |
| 14 | 生产构建零错误 | ✅ |

---

### 文件变更统计

| 类型 | 数量 | 文件 |
|------|:----:|------|
| 新建 | 4 | `SkeletonCard.vue`, `ProfileView.vue`, `useTheme.js`, `CHANGELOG.md` |
| 修改 | 7 | `theme.css`, `DefaultLayout.vue`, `HomeView.vue`, `ItemDetailView.vue`, `auth.py`, `items.py`, `router/index.js` |
| 后端新增端点 | 3 | `PUT /api/me`, `POST /api/items/{id}/claim`, `PUT /api/items/{id}/claim/confirm` |
| 未修改 | 9 | LoginView, RegisterView, PublishView, MatchView, AdminView, NotificationsView, config.py, database.py, match_service.py |

---

### 回滚指南

如需回滚至 V3.0，执行：
```bash
git checkout HEAD~1
```

或手动恢复：
- 删除 `src/components/SkeletonCard.vue`、`src/views/ProfileView.vue`、`src/composables/useTheme.js`
- 从 `theme.css` 中移除 `[data-theme="dark"]` 及后续所有样式
- 从 `auth.py` 中移除 `PUT /api/me` 端点
- 从 `items.py` 中移除 claim 相关端点
- 还原 `HomeView.vue` 内联骨架 HTML
- 还原 `DefaultLayout.vue` 中主题按钮和轮询代码

---

---

## V3.1.1 — 功能补全 + UI 修复 (2026-06-29)

### 迭代目标
补全 V3.1 中未完整实现的功能（头像上传、认领邮件通知），修复多个页面的 UI 排版问题，新增一键已读。

---

### 1. 头像上传 ✅

**改动文件：**
- `backend/app/database.py`（修改 — users 表迁移 avatart_path 列）
- `backend/app/api/auth.py`（新增 `POST /api/me/avatar`、`GET /api/avatars/{filename}`）
- `lost-found-frontend/src/api/auth.js`（新增 `uploadAvatar`）
- `lost-found-frontend/src/views/ProfileView.vue`（重写）

**实现内容：**
- 数据库自动迁移：`users` 表新增 `avatar_path` 列
- `POST /api/me/avatar` — 上传头像（≤2MB，自动删旧文件）
- `GET /api/avatars/{filename}` — 公开访问头像
- ProfileView 头像区域：圆形裁剪、悬停覆层+相机图标、点击上传即时预览

---

### 2. 认领/归还流程完善 ✅

**改动文件：**
- `backend/app/api/items.py`（重写 claim/confirm 端点）
- `lost-found-frontend/src/views/ItemDetailView.vue`（重构模板+样式）

**实现内容：**
- 根据物品类型自动区分语义：lost→"认领"、found→"归还"
- 通知标题格式化为 `[认领申请]` / `[归还申请]`
- 双向邮件通知（申请时→发布者、确认/拒绝→申请人），HTML 格式 + 品牌绿按钮
- `loadItem()` 自动拉取未读通知检测待处理申请
- 确认/拒绝时传入正确的 `claimer_username`

---

### 3. 物品详情页 UI 重构 ✅

**改动文件：**
- `lost-found-frontend/src/views/ItemDetailView.vue`（模板+样式完全重写）

**实现内容：**
- 返回按钮移出网格独立成行
- 图片卡片：类型徽章浮于右上角、毛玻璃模糊背景
- 信息卡片：行分隔线替代网格、联系方式左绿边框+
- 认领卡片：圆形图标 + 双行文字 + 提示说明 + 按钮
- 三级响应式：768px 单栏、480px 按钮全宽堆叠

---

### 4. 一键已读 ✅

**改动文件：**
- `backend/app/api/notifications.py`（新增 `PUT /api/notifications/read-all`）
- `lost-found-frontend/src/api/notifications.js`（新增 `markAllRead`）
- `lost-found-frontend/src/views/NotificationsView.vue`（新增按钮+逻辑）

**实现内容：**
- `PUT /api/notifications/read-all` — `UPDATE ... SET is_read=1 WHERE user_id=? AND is_read=0`
- 前端「全部已读」按钮：仅在有未读时显示、loading 状态、成功后清空列表+归零红点
- 路由 `/read-all` 置于 `/{notif_id}/read` 之前避免 FastAPI 路径匹配冲突

---

### 5. UI 排版修复 ✅

**改动文件：**
- `lost-found-frontend/src/styles/theme.css`
- `lost-found-frontend/src/views/AdminView.vue`
- `lost-found-frontend/src/views/PublishView.vue`
- `lost-found-frontend/src/views/NotificationsView.vue`

**修复内容：**
- `.page-desc` 负上边距 `-16px` → `2px`，消除描述文字与标题重叠
- AdminView `.page-header` 加 `min-width:0` + `margin-bottom` 防 flex 换行重叠
- PublishView 移动端 `form-row` 的 `gap:0` → `gap: var(--space-4)` 防表单域贴死
- PublishView 加 `margin: 0 auto` 居中，`max-width` 统一 640px 与 MatchView 一致
- NotificationsView `.page-header` 加 `margin-bottom: var(--space-5)` 拉大标题与列表间距

---

### 构建验证

```
✓ 1678 modules transformed
✓ built in 856ms
✓ 零错误
```

### 功能测试

| # | 测试用例 | 结果 |
|---|---------|:--:|
| 1 | 头像上传 + 数据库存储 | ✅ |
| 2 | `GET /api/me` 返回 avatar_path | ✅ |
| 3 | 头像悬停覆层 + 点击上传 | ✅ |
| 4 | 认领（lost）→ 通知标题含"认领" | ✅ |
| 5 | 归还（found）→ 通知标题含"归还" | ✅ |
| 6 | 认领邮件通知发布者 | ✅ |
| 7 | 确认/拒绝邮件通知申请人 | ✅ |
| 8 | 物品详情页双栏布局 | ✅ |
| 9 | 类型徽章毛玻璃效果 | ✅ |
| 10 | 一键已读全部通知 | ✅ |
| 11 | `.page-desc` 不再重叠标题 | ✅ |
| 12 | AdminView 标题/徽章不重叠 | ✅ |
| 13 | PublishView 表单居中 | ✅ |

---

### 文件变更统计

| 类型 | 数量 | 文件 |
|------|:----:|------|
| 后端新增端点 | 3 | `POST /api/me/avatar`, `GET /api/avatars/{filename}`, `PUT /api/notifications/read-all` |
| 后端修改 | 3 | `database.py`, `auth.py`, `items.py` |
| 前端新增 | 1 | `auth.js`（`uploadAvatar`） |
| 前端修改 | 7 | `ProfileView.vue`, `ItemDetailView.vue`, `NotificationsView.vue`, `AdminView.vue`, `PublishView.vue`, `theme.css`, `vite.config.js` |

---

> **当前版本**: V3.2 | **下一迭代**: V3.3 — 多图上传 / 公告系统 / 饼状图 / 搜索高亮

---

## V3.2 — 需求驱动迭代 (2026-06-29)

### 迭代目标
依据新增需求文档评审建议，实现登录自动跳转、管理面板增强、数据看板、个人中心补全。

---

### 1. 登录自动跳转 ✅

**改动文件：** `LoginView.vue`

**实现内容：**
- 登录成功后根据 `user.role` 自动跳转：管理员→`/admin`，普通用户→`/items`
- 不再需要手动选择身份，更安全（后端 role 为唯一真相源）

---

### 2. 认领/归还按钮文案优化 ✅

**改动文件：** `ItemDetailView.vue`

**实现内容：**
- lost 物品按钮文案：`申请认领` → `我要认领`
- found 物品按钮文案：`申请归还` → `我要归还`

---

### 3. 个人中心补全 ✅

**改动文件：**
- `backend/app/api/auth.py`（新增 `DELETE /api/me` + `PUT /api/me` 扩展 username）
- `lost-found-frontend/src/api/auth.js`（新增 `deleteAccount`）
- `lost-found-frontend/src/views/ProfileView.vue`（新增用户名修改 + 注销按钮）

**实现内容：**
- 修改用户名：`PUT /api/me` 新增 `username` 字段，含重名校验（2-20字符）
- 注销账号：`DELETE /api/me` 软删除（用户名标记 `_deleted_`，所有活跃物品关闭）
- 前端：修改用户名表单 + 注销确认弹窗（红色警示卡片）

---

### 4. 管理面板增强 ✅

**改动文件：**
- `backend/app/api/admin.py`（审核驳回通知+邮件 + 用户管理端点）
- `lost-found-frontend/src/api/admin.js`（新增 `getUsers`, `updateUser`）
- `lost-found-frontend/src/views/AdminView.vue`（el-tabs 双标签重构）

**实现内容：**

**审核驳回增强：**
- 驳回时发送站内通知（含驳回理由 + 物品链接）
- 驳回时发送 HTML 邮件（含驳回理由 + "重新编辑"按钮链接到发布页）
- 驳回物品状态设为 `rejected`（前端可识别为草稿，支持 `?edit=` 重新提交）

**用户管理（新增）：**
- `GET /api/admin/users` — 分页列表（ID/用户名/角色/手机/邮箱/注册时间）
- `PUT /api/admin/users/{id}` — 设为管理员 / 取消管理 / 禁用 / 启用
- 前端：AdminView 新增「用户管理」标签页，表格+操作按钮+分页

---

### 5. 数据看板 ✅

**改动文件：**
- `backend/app/api/stats.py`（新建）
- `backend/app/main.py`（注册 stats 路由）
- `lost-found-frontend/src/views/HomeView.vue`（统计卡片 + API 调用）

**实现内容：**
- `GET /api/stats/dashboard` — 返回当日总量/失物/拾物/找回 + 累计活跃 + 分类占比
- 首页顶部 4 个统计卡片（展示中/今日失物/今日拾物/今日找回），彩色数字
- 响应式 2×2 网格（≤640px 时）
- 使用 `LIKE` 前缀匹配替代 `date()` 函数，兼容所有 SQLite 版本

---

### 6. 后端架构优化 ✅

**改动文件：** `backend/app/main.py`（新增 stats_router 注册）

---

### 构建验证

```
✓ 1685 modules transformed
✓ built in 1.11s
✓ 零错误
```

### 功能测试

| # | 测试用例 | 结果 |
|---|---------|:--:|
| 1 | 管理员登录→自动跳转 /admin | ✅ |
| 2 | 普通用户登录→自动跳转 /items | ✅ |
| 3 | 修改用户名（含重名校验） | ✅ |
| 4 | 注销账号（软删除 + 物品关闭） | ✅ |
| 5 | 审核驳回→站内通知 + 邮件 | ✅ |
| 6 | 用户管理列表（分页） | ✅ |
| 7 | 设管理员 / 禁用 / 启用 | ✅ |
| 8 | 数据看板 API 返回正确数据 | ✅ |
| 9 | 首页统计卡片渲染 | ✅ |
| 10 | 生产构建零错误 | ✅ |

---

### 文件变更统计

| 类型 | 数量 | 文件 |
|------|:----:|------|
| 后端新建 | 1 | `stats.py` |
| 后端修改 | 3 | `auth.py`, `admin.py`, `main.py` |
| 前端修改 | 6 | `LoginView.vue`, `ItemDetailView.vue`, `ProfileView.vue`, `AdminView.vue`, `HomeView.vue`, `admin.js`, `auth.js` |
| 后端新增端点 | 5 | `DELETE /api/me`, `GET /api/admin/users`, `PUT /api/admin/users/{id}`, `GET /api/stats/dashboard` |

---

## V3.3 — 逻辑收敛 + 体验重构 (2026-06-30)

### 迭代目标
依据新增需求评审 + 竞品分析 + 用户角色与场景设计，实现角色收敛、认领流程简化、个人中心重设计、批量审核、统计聚焦五大核心变更。

---

### 1. 角色体系重构 — 去除访客 + 禁用拦截 ✅
- `backend/app/api/auth.py` — login 增加 disabled 检查(403) + GET /me 移除 avatar_path + 删除头像端点 + 新增 history
- `lost-found-frontend/src/router/index.js` — 重写 beforeEach：去访客 + disabled 拦截 + 角色分流
- 所有功能页面均需登录；disabled 用户自动清除登录态

### 2. 认领流程重构 — 自标记替代确认/拒绝 ✅
- ➕ `PUT /api/items/{id}/mark-claimed` — 发布者自标记
- 🔧 `POST /api/items/{id}/claim` — 通知含申请人手机号 + 邮件含联系方式
- ❌ 删除 `PUT /api/items/{id}/claim/confirm`
- 🎨 ItemDetailView 操作区重写

### 3. 个人中心完全重写 ✅
- 🎨 ProfileView 从 394 行重构：首字母头像 + Tab 分段(账户/联系/历史) + inline edit + Danger Zone
- 🚫 砍掉头像上传(API + UI)
- ➕ `GET /api/me/history` + 历史记录 Tab

### 4. 批量审核通过 ✅
- ➕ `POST /api/admin/reviews/batch-approve` (最多 50 条/次)
- 🎨 AdminView: 复选框多选 + 全选 + 工具栏 + 确认弹窗

### 5. 数据统计聚焦 — 总计找回 ✅
- 📊 第4卡片: "今日找回" → "🏆 总计找回"(累计值)
- ❌ 移除分类占比和累计活跃

---

### 文件变更统计

| 类型 | 后端 | 前端 |
|------|:----:|:----:|
| 新增端点 | 3 | — |
| 删除端点 | 4 | — |
| 修改文件 | 4 | 8 |

### 构建验证

```
✓ built in 8.81s
✓ 零错误
```

### P2P 全链路测试

| 模块 | 测试数 | 通过 | 通过率 |
|------|:------:|:----:|:------:|
| M1-认证系统 | 7 | 7 | 100% |
| M2-物品+管理员 | 3 | 3 | 100% |
| M3-批量审核+认领 | 4 | 4 | 100% |
| M4-统计+历史 | 7 | 7 | 100% |
| M5-自标记闭环 | 4 | 4 | 100% |
| **总计** | **26** | **26** | **100%** ✅ |

---

---

### V3.3.1 — Bug 修复 (2026-06-30)

修复 6 个 UI 功能测试发现的 Bug，回归测试 12/12 通过。

**修复清单：**
| Bug | 根因 | 修复 |
|-----|------|------|
| #1 未审核物品计入统计 | stats.py SQL 缺少状态过滤 | 增加 `review_status='approved' AND status='active'` |
| #2 展示中卡片显示异常 | 同上 + 前端防御性不足 | SQL 修复 + loadStats 显式字段映射 |
| #3 全选框失效 | 自定义 checkbox 与表格冲突 | 改用 el-table 内置 selection 列 |
| #4 批量审核报错 | 路由顺序 + catch 混淆 | batch-approve 移至参数化路径前 + 分离 try/catch |
| #5 认领弹窗文案不匹配 | handleClaim 文案硬编码 | 根据 item.type 动态生成 |
| #6 标记已找回报异常 | try/catch 混淆 + 已认领物品仍显示列表 | 分离 try/catch + 列表查询排除 claimed/closed |
| #7 mark-claimed 路由 404 | `PUT /{id}/mark-claimed` 在 `PUT /{id}` 之后被拦截 | 移至参数化路径之前（同 Bug #4 根因） |
| #8 自动匹配通知异常 | `sqlite3.Row` 无 `.get()` 方法 | `match_service.py` 中 `row` → `dict(row)` |

**改动文件：** `stats.py`, `admin.py`, `items.py`, `match_service.py`, `HomeView.vue`, `AdminView.vue`, `ItemDetailView.vue`
**回归测试：** 18/18 通过 (100%)

---

> **当前版本**: V3.3.1 | **下一迭代**: V4.0 — PostgreSQL + pgvector / Celery / OSS / PWA

---

## V3.3.2 — 匹配算法增强 + UI 升级 (2026-07-02)

### 迭代目标
五阶段匹配算法重构、公告系统、物品管理统一Tab、Inter字体、桌面适配、消息优化。

---

### 1. 五阶段智能匹配算法 ✅

- **类别/位置双向调节**：同类+5%, 不同-8%; 同位置+3%, 不同-4%
- **时间衰减**：90天线性衰减至50%
- **分层阈值**：手动0.20/自动0.65/邮件0.75
- **动态权重**：图+色→0.50+0.30+0.20; 纯文→1.0
- **交叉验证**：图文矛盾→降权50%-75%
- **颜色增强**：27维RGB直方图+余弦相似度

### 2. 公告系统 + 物品管理Tab ✅

- `announcements` 表 + CRUD + 分页 + `target_role`
- 首页入口卡片 → el-drawer → 内联展开
- 物品审核+管理合并为统一Tab + 多维筛选 + 批量操作

### 3. UI 升级 ✅

- Inter 字体 + 1440px/1920px 桌面适配
- 去 emoji → Element Plus 图标
- ElMessage 全局优化（2000ms+关闭按钮+max=2+grouping）
- 系统更名：校园失物检索平台

### 4. 后端优化 ✅

- 手机号注册必填 + 邮箱唯一性
- 管理员新增/删除用户端点
- `get_current_user` deleted 角色拦截
- 统计计数器持久化（`stats_counters` 表）

---

### 文件变更

| 类型 | 数量 | 文件 |
|------|:----:|------|
| 后端新建 | 2 | `stats.py`, `announcements.py` |
| 后端修改 | 6 | `clip_service.py`, `match_service.py`, `items.py`, `admin.py`, `auth.py`, `database.py` |
| 前端修改 | 10+ | `HomeView`, `AdminView`, `MatchView`, `ItemDetailView`, `ProfileView`, `LoginView`, `RegisterView`, `theme.css`, `main.js`, `router` |

---

> **当前版本**: V3.3.2 | **下一迭代**: V4.0 — PostgreSQL + pgvector / Celery + Redis / OSS / PWA

---

## V3.3.3 — 工程加固 + 文档对齐 (2026-09-12)

### 迭代目标
在交付答辩前的架构评审基础上，补齐仓库首个自动化回归测试套件，修复评审确认的 3 项 P0 缺陷，并将全部文档与代码对齐。

> 依据：[架构评审报告](docs/archive/architecture-review-2026-09-12.md)（共识别 P0×3 / P1×4 / P2×4，本轮处理 P0 三项）。

### 1. 自动化测试套件（仓库首个）✅
- ➕ `backend/tests/`：pytest + FastAPI TestClient，**45 用例全绿**
  - `test_auth.py`(8) / `test_items.py`(14) / `test_admin.py`(7) / `test_stats.py`(4)
  - `test_adversarial_auth.py`(5) / `test_adversarial_stats.py`(4) / `test_adversarial_meta.py`(2) / `test_adversarial_admin_toggle.py`(1)
- ➕ `backend/pytest.ini`、`backend/requirements-dev.txt`（pytest / httpx）
- `conftest.py` 隔离方案：临时 DB 文件 + CLIP 假向量桩 + SMTP 阻断 + 上传目录重定向；**不加载 ~600MB 模型、不触网**
- 运行：`venv\Scripts\python.exe -m pytest tests/ -v`

### 2. P0 缺陷修复 ✅
| 编号 | 缺陷 | 修复 |
|------|------|------|
| R1 | 禁用用户已签发 JWT 仍可越权访问全部接口 | `dependencies/auth.py` 增补 `role=='disabled'` → 403 拦截 |
| R2 | 「今日失物/今日拾物」东八区 00:00–08:00 统计错位 | `api/stats.py` 改为北京时间当日的 UTC 半开区间范围比较 |
| R3 | `bcrypt` 未直接声明依赖（`passlib` 实际未使用） | `requirements.txt` 直接将 `passlib[bcrypt]` 替换为 `bcrypt==5.0.0` |

### 3. 文档与代码对齐 ✅
- `PROJECT.md`：§2 目录树 / §3.3 匹配权重与阈值 / §3.4 自动匹配阈值 / §3.6 轮询说明 / §4 补公告与计数表 / §5 补公告端点与端点总数 36 / §8.4 环境变量 / §9 算法公式 / §10 增自动化测试 / §11 版本演进
- `README.md`：移除已删除的 `POST /api/me/avatar`、补 `GET /api/me/history`、补迭代路线 V3.3.1–V3.3.3、新增「运行测试」
- 逐条对照见 [docs/archive/doc-sync-2026-09-12.md](docs/archive/doc-sync-2026-09-12.md)

### 文档勘误
- 早期 V3.3 条目记载「❌ 移除分类占比和累计活跃」，但**代码实际仍保留分类占比**（`api/stats.py` 仍返回 `categories`，`views/HomeView.vue` 仍用 ECharts 渲染饼图）。历史条目按惯例保留原文，此处注明其与现状不符。

> **当前版本**: V3.3.3 | **下一迭代**: V4.0 — PostgreSQL + pgvector / Celery + Redis / OSS / PWA

---

## V3.4.0 — 语义与性能加固 (2026-09-12)

### 迭代目标
在架构评审（P0 三项已随 V3.3.3 修复）基础上，落地增量修复设计 [docs/archive/design-fix-batch-2026-09-12.md](docs/archive/design-fix-batch-2026-09-12.md) 中确认的 **C1 / C2 / R4 / R5 / R6 / R7 / R9 / R10 / O2** 整改项，重点是**账户状态语义拆分**、**颜色特征持久化**、**匹配性能与异步化**、**路由与契约健壮化**，并将回归测试扩充至 **70 用例**。

> 依据：[架构评审报告](docs/archive/architecture-review-2026-09-12.md)、[增量修复设计](docs/archive/design-fix-batch-2026-09-12.md)。本轮以**后端 schema / 语义 / 契约**为主，前端除路由守卫状态字段外无改动；文档同步见 [变更总结](docs/archive/v3.4.0-change-summary-2026-09-12.md)。

### 1. 数据结构变更（S1）✅
| 变更 | 说明 |
|------|------|
| `users.status` 新增 | 账号状态 `active`/`disabled`/`deleted`；迁移在「加列」分支内完成旧值折算（`role='disabled'` → `status='disabled'` 且 `role='user'`；`role='deleted'` → `status='deleted'` 且 `role='user'`；其余 `active`） |
| `items.color_vector` 新增 | 27 维 RGB 颜色直方图（JSON），用于颜色相似度增强与跨请求复用 |
| 迁移方式 | `database.py:126-143` 幂等迁移（`PRAGMA table_info` 探测后按需 `ALTER TABLE ADD COLUMN`），可重复执行 |

### 2. 账户状态语义拆分（S2 / C2）✅
- `role` 收敛为 `user`/`admin`；禁用/注销迁移到 `status`
- `PUT /api/admin/users/{id}` 的 `toggle_status` **只翻转 `status`、保留 `role`**
- 登录（`api/auth.py`）按 `status` 分流：`disabled` → 403「账号已被禁用，请联系管理员」；`deleted` → 403「账号已注销」
- 前端路由守卫判定字段由 `role==='disabled'` 改为 `status==='disabled'`

### 3. 公开接口账号状态校验（C1）✅
- 新增 `resolve_optional_viewer(request)`：公开接口对携带 token 的禁用/注销用户**降级为匿名**（返回公开内容而非 403）
- 应用于 `GET /api/items/`、`GET /api/items/{id}`

### 4. 匹配性能与异步（S3 / R4 / R5）✅
- **R4** 颜色特征持久化到 `items.color_vector`：发布/换图时计算，匹配时优先读取、缺失时回退现算
- **R5** 邮件与自动匹配通知改为 `BackgroundTasks` 异步投递，避免阻塞请求

### 5. 路由 / 契约 / 健壮化（S4 / R6 / R7 / R9）✅
- **R6** 物品路由改用 Starlette `{item_id:int}` 路径转换器，消除 `/{id}` 与其子路径的匹配顺序问题
- **R7** 去除静默吞异常，关键路径显式记录日志
- **R9** 请求体改用 Pydantic 模型（宽松声明），非法参数保持返回 **400**（而非 422），维持既有契约

### 6. 清理与版本（S5 / R10 / O2）✅
- **R10** 依赖声明与配置清理（移除失效 CORS 配置项）；`APP_VERSION` 提升至 `3.4.0`
- **O2** 管理员不能禁用/删除**自己的**账号（target==current → 400）；允许操作其他管理员账号

### 7. 文档对齐 ✅
- `PROJECT.md` / `README.md` / `SRS.md` 同步改写至 **v3.4.0**
- 7 份根目录产品文档归档至 `docs/product/`（英文 slug、加历史横幅）；评审类归位 `docs/review/`、图件归位 `docs/diagrams/`
- 新建 `docs/README.md` 文档总索引、`docs/review/v3.4.0-change-summary-2026-09-12.md` 变更总结
- ⚠️ **路径迁移说明**：本版将原 `docs/*.md` 迁入 `docs/review/`（图件迁入 `docs/diagrams/`）；更早条目中出现的 `docs/architecture-review-2026-09-12.md`、`docs/doc-sync-2026-09-12.md` 等旧路径，即对应 `docs/review/` 下同名文件（上述链接已同步修正为现行路径）。

### 自动化测试
| 测试文件 | 用例数 |
|----------|:--:|
| `test_auth.py` | 8 |
| `test_items.py` | 14 |
| `test_admin.py` | 7 |
| `test_stats.py` | 4 |
| `test_adversarial_auth.py` | 6 |
| `test_adversarial_stats.py` | 4 |
| `test_adversarial_meta.py` | 2 |
| `test_adversarial_admin_toggle.py` | 1 |
| `test_adversarial_batch_fixes.py` | 24 |
| **总计** | **70**（70 passed / 0 failed ✅）|

### 数据库备份
- 升级前备份：`backend/lost_found.db.bak-20260912`

---

> **当前版本**: V3.4.0 | **下一迭代**: V4.0 — PostgreSQL + pgvector / Celery + Redis / OSS + PWA

---

## V3.4.1 — 契约补齐 (2026-09-12)

### 迭代目标
补齐 v3.4.0 评审遗留的最后一处一致性问题：`POST /api/items/match` 此前在后端**无鉴权依赖**（仅依赖前端路由守卫），本轮将其补齐为需登录端点，使接口契约与页面访问控制一致。

> 历史背景：v3.4.0 文档（`SRS.md` §5.2 / §9.3、`PROJECT.md` §11.1）曾如实标注该端点为「无鉴权」遗留项；本轮即针对该项的收尾修复。

### 1. 补齐 `POST /api/items/match` 鉴权 ✅
- 源码：`backend/app/api/items.py:458` → `async def match_items(req: MatchRequest, current_user: dict = Depends(get_current_user)):`
- 实测契约：
  - 缺 `Authorization` 头 → **403** `{"detail":"Not authenticated"}`（`HTTPBearer` auto_error）
  - token 非法 / 过期 → **401** `{"detail":"无效或过期的 Token"}`
- 前端无改动：`/match` 路由本就有 `requiresAuth` 守卫，axios 拦截器自动附带 token

### 2. 版本与测试 ✅
- `backend/app/config.py:8`：`APP_VERSION` → `"3.4.1"`（OpenAPI `version` 随之）
- 更新 3 条路由顺序用例 + 新增 2 条鉴权契约用例（`backend/tests/test_items.py`：14 → 16）
- **72 passed / 0 failed**（原 70）

---

> **当前版本**: V3.4.1 | **下一迭代**: V4.0 — PostgreSQL + pgvector / Celery + Redis / OSS + PWA

---

## V3.5.0 — 中文化模型 + 图文跨模态检索 (2026-09-14)

### 迭代目标
把「以文搜图」从**名不副实**变为**真能力**：默认模型由英文预训练的 `open_clip ViT-B-32` 换为中文图文跨模态的 **Chinese-CLIP ViT-H-14**（OFA-Sys `cn_clip`），并**启用 img·text 跨模态通道**（此前系统只比两个自相似度、从不计算图文对齐）；同时把阈值/权重 config 化、可回滚、可标定，并加装维度错配的运行期防线。保留 `open_clip` 作为**可一键回滚**后端。

> 依据：增量 PRD [docs/product/PRD-v3.5.0-incremental.md](docs/product/PRD-v3.5.0-incremental.md)、架构设计 [docs/archive/v3.5.0-incremental-design.md](docs/archive/v3.5.0-incremental-design.md)、QA 回归 [docs/review/qa-v3.5.0-regression-2026-09-13.md](docs/review/qa-v3.5.0-regression-2026-09-13.md)。

### 1. 模型双后端抽象（D1）✅
- ➕ `backend/app/clip_backend.py`：新增 `ClipBackend` **协议**（`encode_image` / `encode_text` / `embed_dim` / `is_available`）+ `OpenClipBackend`（回滚，行为等价 v3.4.1）+ `ChineseClipBackend`（默认）+ `get_backend()` **工厂**（按 `settings.CLIP_BACKEND` 选择）。
- 默认 `CLIP_BACKEND="cn_clip"` → **ViT-H-14**（`embed_dim=1024`，**联合投影维度**，非视觉宽度 1280、非 512）；回滚 `"open_clip"` → **ViT-B-32**（512 维）。
- **未知 `CLIP_BACKEND` 取值 → 抛 `RuntimeError`，禁止静默降级**（新旧向量空间不兼容，静默降级会拿新查询向量比旧库向量）。
- `cn_clip` 为 **lazy import**（仅在后端 `_ensure_loaded` 内导入），保证未安装该包时 pytest **收集阶段不崩**。
- `CLIPService` 退化为**兼容壳**，公开方法名/签名冻结（`_initialize` / `get_image_feature` / `get_text_feature` / `get_color_histogram` / `compute_color_similarity` / `compute_weighted_similarity`）。
- 安装：`cn_clip` 须 **`pip install cn_clip --no-deps`**（其 `setup.py` 硬钉 `lmdb==1.3.0`，Windows 无 wheel 会编译失败；推理不需要 lmdb）；权重默认走 **ModelScope**（`CLIP_CN_USE_MODELSCOPE=True`），或置 `CLIP_CN_CKPT_PATH` 指向本地 `.pt` 实现**运行期零网络**。

### 2. 跨模态四通道打分 + 阶段5 重构（D2 / D3）✅
- 打分通道由「图-图 0.50 / 文-文 0.30 / 色 0.20」三自相似，扩为**四通道跨模态**：
  - `sim_img_img`（`q_img·t_img`）权重 **0.35**；
  - `sim_cross`（**0.35**）= 可用方向加权平均，内权重 `W_CROSS_T2I`（`q_text·t_img`）/ `W_CROSS_I2T`（`q_img·t_text`）各 **0.5**；
  - `sim_text_text` 权重 **0.15**；`sim_color` 权重 **0.15**。
  - 缺维度按比例**动态归一化**（权重和恒为 1），全缺 → `0.0`。
- **阶段5 升级为真跨模态一致性惩罚**：`cc = min(可用跨模态方向)`；仅当 `max(sim_ii, sim_tt) ≥ CROSS_PENALTY_SELF_HIGH`（0.55）触发；**只降权、对 cc 单调**，因子 ∈ `[CROSS_PENALTY_FLOOR, 1.0]`（默认下界 **0.50**，即最大对折）；`CROSS_PENALTY_ENABLED` 可一键关闭。旧「两自相似比大小」的假交叉验证**移除**。
- 全部权重/阈值/开关**经 config 驱动**（`app/config.py` 新增 `MATCH_W_*` / `MATCH_W_CROSS_*` / `CROSS_PENALTY_*` 等），代码内不硬编码。

### 3. 匹配接口契约（不新增端点）✅
- `POST /api/items/match` 结果项**新增 `match_source`**（∈ `text` / `image` / `mixed`，按查询实际可用输入判定）；
- 响应顶层**新增 `legend: {high, mid}`**，默认由 `MATCH_THRESHOLD_AUTO` / `MATCH_THRESHOLD_MANUAL` **派生**（可由 `MATCH_LEGEND_HIGH` / `MATCH_LEGEND_MID` 覆盖），**修掉前端硬编码图例**（v3.4.1 前端 0.75/0.5 vs 后端 0.20 的割裂）；
- **403/401 契约冻结不变**：缺 `Authorization` → 403 `{"detail":"Not authenticated"}`；非法 token → 401；
- 手动阈值默认值统一走 `_match_threshold_default()`（**每次访问 settings**，消除导入期快照导致的「配置变更只在图例生效」割裂）。

### 4. 阈值重标定与可回滚 ✅
- 三档阈值重设（**均为初值**）：`MATCH_THRESHOLD_MANUAL` **0.20 → 0.35**、`AUTO` **0.65 → 0.55**、`EMAIL` **0.75 → 0.70**；
- 新增 `AUTO_MATCH_ENABLED` 自动推送总开关（灰度期置 false，重嵌入期间暂停推送）；
- 自动匹配路径新增**维度预检**：库中向量维度 ≠ 当前模型维度 → 记 `ERROR` 并跳过（避免被静默吞成「未找到」）。

### 5. 运维脚本（3 个新增）✅
- ➕ `backend/scripts/reembed_all_vectors.py`：**全量重嵌入** `image_vector` / `text_vector`——库文件**冷备**（`lost_found.db.bak-*`）/ `--dry-run`（只读 + 输出 **ETA**）/ **断点续跑**（`--resume`，含 fingerprint 校验）/ **幂等**；`color_vector`（27 维，与模型无关）不动。
- ➕ `backend/scripts/calibrate_thresholds.py`：**PR 曲线** + `Recall@1/3/5/10` + `--grid` 权重网格（步长 0.05、和 = 1.0）+ `--degenerate-check`（确认 `sim_ii ≡ 1.0` 的接线自检）/ `--stats`（结构自检，不加载模型）。
- ➕ `backend/scripts/backfill_color_vectors.py`：回填历史 `items.color_vector`（27 维）。

### 6. 评测集 ✅
- ➕ `backend/eval/eval_set_v3.5.0.json`：**70 对 = 30 正 / 40 负**（50 对纯文查询 + 20 对图片查询）；其中 **6 对「同图自比」退化对**（`sim_ii ≡ 1.0`）已在标定计算中**剔除** → **有效样本 24 正 / 40 负（n=64）**。负样本含 **10 对同类硬负样本（N31–N40）**，见 §9。
- 小样本免责继续有效：`n` 小、置信区间宽，阈值须随真实数据增长**持续复标**。

### 7. 维度错配的运行期防线（R4 / R2）✅
- **编码后断言**：`app/clip_backend.py::_assert_embed_dim`——每个 `encode_*` 在 L2 归一化后、返回前断言输出维度 == 声明的 `embed_dim`，不符抛 `RuntimeError`（拦下「声明 512、实际 1024」类契约漂移）；
- **打分前预检**：`/match` 在逐条打分前调用 `_assert_vector_dims_match`，库中向量维度 ≠ 当前模型维度 → **HTTP 500**（提示先运行 `reembed_all_vectors.py`）；自动匹配路径同样预检 → 记 `ERROR`。
- 动机：原先 `np.dot` 维度不符被 `except: continue` **静默吞成空结果**，与「真的没找到」外观一致 → 全站匹配静默失效。

### 8. 文档与测试 ✅
- 文档同步至 v3.5.0：`PROJECT.md` / `SRS.md` / `README.md` / `docs/README.md` / 增量 PRD（含 ViT-H-14 维度 512 → **1024 联合投影**修正）。
- 自动化测试扩至 **209 用例（207 通过 / 2 门控跳过）**〔数值随套件演进，以 `--junitxml` 为准〕；新增 `test_match_contract_v350.py` / `test_cross_modal_scoring.py` / `test_cross_consistency_penalty.py` / `test_embed_dim_runtime_contract.py` / `test_config_rollback.py` / `test_reembed_script.py` / `test_qa_v350_*` / `test_calibrate_*` / `test_reembed_encoder_wiring.py`（见 §9）等；2 个 skip 为 `test_real_clip_smoke.py` 的**真实权重门控**用例（设 `RUN_REAL_CLIP=1` 时转通过）。
- 重嵌入脚本补强：`reembed_all_vectors.py` 修复「假绿迁移」缺陷——`main()` 曾恒返回 0，会让真实写库失败时仍以成功退出；现新增 `_ServiceEncoderAdapter`（对齐冻结的 `clip_service` 接口）与 `_exit_code` 守卫（`failed_encode>0` → 2、`ok==0 且 total>0` → 3、`--dry-run` 仍 0），并补 `test_reembed_encoder_wiring.py` 8 例锁定回归。

### 9. 真实权重验证轮（v3.5.0 收尾，2026-09-14）✅
解决了本版长期悬置的「**本机从未加载真实权重**」问题，并把标定从「打桩验证」推进到「**已用真实模型验证**」。

- ➕ `backend/scripts/download_cn_clip_weights.py`：**断点续传**下载器（urllib + HTTP Range；服务器忽略 Range 返回 200 时**从零重下**，杜绝半截坏文件）。经 ModelScope 源 `AI-ModelScope/chinese-clip-vit-huge-patch14` 取得 `clip_cn_vit-h-14.pt`（**3,830,716,726 字节**，字节级校验通过），**无需 `pip install modelscope`**（纯 urllib）；配合 `CLIP_CN_CKPT_PATH` 实现**零网络加载**（16.2s）。
- ➕ `backend/scripts/verify_real_clip.py`：端到端真机验证 —— 结构契约比对（对 `_MODEL_INFO`）、真实加载、编码 **1024 维 + L2 归一**、语义合理性（`cos(查询,正例) > cos(查询,跨类别负例)`）。**全部 PASS**；`test_real_clip_smoke.py` 2 例由 **skip 转通过**。
- **真实标定结果**：`Recall@3 = 1.0` / `Recall@1 = 0.7917` / `Recall@5 = Recall@10 = 1.0`；**跨类别检索已解**，5 个 rank-2 误排**全是同类近重复**（item64↔68 白色蓝牙耳机、item77↔67 卡片）。
- 🐞 **修复 3 处「桩路径掩盖真实路径」的缺陷**（真实权重下才暴露，均已补守卫测试）：
  1. **编码器接口漂移**：`calibrate_thresholds.py` 内部调用 `encode_text/encode_image`，而真实 `clip_service` 只暴露 `get_*_feature` —— 假编码器定义了接口、真实编码器从未接上。修法：加 `_ServiceEncoderAdapter` 适配（**改脚本去迁就冻结的服务接口**，不改服务）。
  2. **候选集重复计数**：候选按 `item_ref or text` 去重，导致**同一条物品被拆成两个候选**（实测 10 个候选 = 6 物品 + 4 幻影），真目标被自己的幻影挤出 Top-3 → `Recall@1/@3` 被算成 **0.0**（真实 0.7917/1.0），并触发一次**错误的**「阻塞性发现」。修法：按 `item_id` 去重 + 字段合并。
  3. **标定未接颜色通道**：`score_pair` 不传 `color1/color2`，而线上两个调用点（`match_service.py:104` / `items.py:614`）都传 → `has_col` 恒为 False → **`W_COLOR` 数学上完全惰性**（实测 `color_weight` 取 0.0/0.15/0.5/0.9 得分完全相同），网格里那列 `W_COLOR 0.7~0.9` 是**假象**。修法：与线上一致传入颜色直方图。
- ➕ 3 个守卫测试：`test_calibrate_candidates.py`（7）/ `test_calibrate_color_channel.py`（5）/ `test_calibrate_grid_summary.py`（4）。
- **网格「并列退化」方法论修正**：`grid_search` 现同时输出**合格集合分布**（`summarize_grid`）——实测合格组合 **103** 个、其中 **102** 个并列 `Recall@3=1.0`，故 Top-N 顺序**无意义**；有信息量的是集合结构（`W_COLOR` 取值直方图单调递减 ⇒ `W_COLOR≈0`、文本主导）。
- **评测集补充 10 对同类硬负样本（N31–N40）**：复用既有正样本查询文本、只换目标，构造「高相似但不同物」的假阳性场景（原负样本全为易分跨类别错配）。结果：`Recall@K` **完全不变**（印证跨类别已解、同类近重复才是残差），而 Precision 上界进一步下降 —— 这是**预期且正确**的。
- ⚠️ **`AUTO`/`EMAIL` 仍不可标定**：默认配置下 PR 曲线 Precision 上界仅 **0.6129**（补硬负样本前约 0.77），`Precision≥0.90/0.98` **无解** → 返回 `None`。**不得为凑出 0.90 而放宽口径**。

### 10. 生产库重嵌入执行轮（2026-09-14，用户授权）✅
解决了「代码已切 cn_clip、库中向量仍为 512 维旧数据」的**悬挂态**（此前 `/match` 因维度防线触发 HTTP 500，cn_clip 尚未真正生效）。

- **执行前预检（只读）**：确认权重在位（3.83GB）、`AUTO_MATCH_ENABLED=false` 已在 `.env` 生效（防止重嵌入后自动推送按未标定初值 0.55 开启）、DB MD5 留档。
- **冷备**：`lost_found.db.bak-20260914121815`（与原库字节一致，回滚可用）。
- **全量重嵌入**：`scripts/reembed_all_vectors.py` 正式跑 —— 模型加载 16s + 编码写库 28.9s，统计 `total=6 / processed=6 / ok=6 / failed_encode=0`，`_exit_code` 守卫 → **EXIT=0**。
- **写库后验证**：6 条 `image_vector`/`text_vector` 全部 **1024 维 + L2 归一**（JSON 长度翻倍）；`color_vector`（27 维）**逐字节未动**。
- **端到端验证**：`POST /api/items/match {"text":"蓝牙耳机","target_type":"lost"}` → **HTTP 200**（此前 500）——4 条 lost 候选全部完成跨模态打分，item68「蓝牙耳机」score=0.3872 过手动阈值 0.35 排第一（`source=text`），found 类被正确排除，`legend={high:0.55, mid:0.35}` 派生正确。
- **灰度保持**：`AUTO_MATCH_ENABLED=false` 不变；门禁步骤 8（回填 `MATCH_THRESHOLD_AUTO/EMAIL`）**仍禁止**——须扩充真实评测集复标（默认配置 Precision 上界 0.6129 ＜ 0.90）。
- 配套：`.gitignore` 补 `backend/scripts/.reembed_state.json`（断点状态文件，含本机模型指纹，不入库）。

### 11. 评测集扩充轮 + V4 截断实验（2026-09-14）✅
按文档顺序执行的三项收尾优化（灰度验证 → 评测集扩充复标 → V4 实验）。

- **灰度验证（门禁步骤 10 冒烟补齐）**：`/match` 纯图搜 3 组 + 图文混合 2 组端到端全部 HTTP 200 —— 同类图搜正确命中（item68 耳机 0.62~0.70 排第一）、混合模式自匹配满分排第一（0.70/0.66）、`match_source` 三态（text/image/mixed）与 `legend` 派生全部正确；跨类别查询低分符合预期。
- **评测集扩充**：`eval_set_v3.5.0.json` 70 → **84 对**（+12 条查询变体正样本 P41–P52，每物品 +2、不含 title 原词、与既有查询查重；+2 对 img→img 同类不同物硬负样本 N53–N54）→ 有效标定集 **36 正 / 42 负（n=78）**。
- **复标结论（真实模型）**：`Recall@3=1.0` / `Recall@1=0.75`；Precision 上界 0.6129 → **0.6889**（threshold≈0.343 处），仍 ＜ 0.90 → **`AUTO`/`EMAIL` 结构性无解**，返回 `None`。瓶颈不在正样本数量（+50% 仅 +7.6pp，边际收益显著递减），而在**负样本结构**——同类近重复（3/6 物品为电子产品）与正样本在分数上不可分。**门禁步骤 8 继续禁止**；解除路径 = 真实物品类别多样性增长，而非继续堆查询变体。**未放宽口径**。
- **V4 截断实验闭环（真实模型）**：① 截断一致性：64 字完整串 vs 人工前 50 字向量 `cos=1.000000`（证实截断点 = 50 字、静默无异常）；② 关键信息完全落在 50 字窗口外时，`cos 0.6736 → 0.5220`（**相对损失 ~22.5%**）；③ 长文本本身稀释相似度（74 字长查询 0.67 vs 短查询 0.84）。工程结论：**物品特征前置**可显著保住检索力；前端 `maxlength=300` 与真实 50 字窗口的矛盾应加用户提示。至此 QA 报告 V1–V5 全部「已用真实模型验证」。
- 配套：QA 报告 V4 项与发版门禁待办、标定报告（脚本重生成）、PROJECT/SRS/README/docs 索引、`eval/README.md` 现行描述已同步至 84 对口径；历史轮次记录保留原数字。

### 12. 打分通道收敛为「三通道等权」+ 颜色通道废弃（2026-09-16）✅
起因：用户实测「纯文搜分数偏低」（输入「白色蓝牙耳机」匹配到同名的正确物品，却只有 45%）。逐阶段拆解发现**匹配没找错**，是**分数标度**被低分通道压住：纯文搜索时跨模态通道占 70% 权重，而跨模态余弦天然只有 0.2~0.3 量级。

**用户决策**：通道收敛为三个 —— ①文-文 ②图文跨模态（双向合并）③图-图；**各自独立、等权**（权重均为 1，缺通道动态归一化 ⇒ 等价于可用通道算术平均）；**颜色通道彻底废弃**。

- **配置（`app/config.py`）**：`MATCH_W_TEXT_TEXT` / `MATCH_W_CROSS` / `MATCH_W_IMG_IMG` = **1.0**；`MATCH_W_COLOR` = **0.0**（键位保留仅兼容旧配置）。
- **打分（`app/clip_service.py`）**：`compute_weighted_similarity` 通道列表收敛为三项；颜色通道不再参与；`color1/color2/color_weight` 形参**保留但一律忽略**（冻结接口兼容），`compute_color_similarity` / `get_color_histogram` 方法保留不参与打分。
- **调用点清理**：`api/items.py` 与 `services/match_service.py` 移除查询/目标的颜色直方图读取与回退计算（**顺带省掉每次匹配的 27 维直方图计算与磁盘 IO**）。
- **标定脚本**：`--grid` 权重网格由四维降为三维（`{text_text, cross, img_img}`）；`summarize_grid` 不再输出颜色直方图；`score_pair` 不传颜色。
- **实测效果（真实模型 + 真实库）**：同一查询「白色蓝牙耳机」→ item64 **45% → 58%**（`source=text`，跨过 `legend.high=0.55` 从「中等」升为「高置信」）；**Recall@K 完全未退化**（@1=0.75 / @3=1.0 / @5=1.0 / @10=1.0，与四通道口径一致）→ 属**分数标度**改进而非排序改变。`AUTO`/`EMAIL` 仍无解（结构性瓶颈未变）。
- **测试**：209 → **213 用例 / 211 passed / 2 门控 skip / 0 failed**。其中 8 例因口径变更按新口径**重算期望值**（`test_cross_modal_scoring` 2 / `test_qa_v350_math` 4 / `test_qa_v350_precheck` 1 / `test_adversarial_batch_fixes` 1），2 个文件重写为「颜色废弃守卫」的反向断言（`test_calibrate_color_channel` / `test_calibrate_grid_summary`）——断言强度不变（仍是精确值比较），仅方向随口径反转。
- **文档**：`PROJECT.md`（§9.2 算法、§3.3/§8.4 配置、版本清单）/ `README.md`（简介、功能表、架构图、设计系统）/ `SRS.md`（FR-MATCH-03/04、§8.2 算法）现行口径同步；标定报告由脚本重新生成。
- ⚠️ **遗留（未修，待决策）**：时间衰减阶段因 `days_old` 解析缺陷**恒不生效**（`datetime.fromisoformat` 返回 naive → 与 aware 相减抛 `TypeError` → 被 `except` 兜底为 0）。修复会让 76 天前物品的分数再乘 0.2（58% → 12%），**必须与阈值下调同步**，故本轮未动。

### 13. 时间衰减失效修复 + 衰减参数调温和（2026-09-21）✅
**缺陷（「静默失败」家族）**：`api/items.py` 与 `services/match_service.py` 各自用 `try/except` 解析 `created_at`：

```
target_date = datetime.fromisoformat("2026-07-02 01:06:44")  # 解析「成功」但返回 naive
days_old = max(0, (datetime.now(timezone.utc) - target_date).days)  # aware − naive → TypeError
except Exception:
    days_old = 0   # ← 异常被吞：衰减恒失效，且无任何日志
```

SQLite `CURRENT_TIMESTAMP` 存 UTC 但不带时区标记 → `fromisoformat` 返回 naive → 与 aware 的 `now` 相减抛 `TypeError` → 被兜底吞掉。**后果**：所有物品都被视为「今天创建」，阶段2 时间衰减恒等于 ×1.0（老物品分数不降、无任何可观测症状）。实测对比：item64（81 天前）旧行为 58%，正确衰减后应为 38%。

**修复**：抽出公共函数 `utils/time_utils.days_since_utc()`（统一处理 ISO 含 Z/偏移、SQLite 空格格式含微秒、naive→补 UTC；解析失败返回 0 **并记 warning**，绝不静默），两处调用点改为调用它；新增 5 例回归守卫测试 `tests/test_time_decay.py`（含「SQLite 无时区格式必须算出真实天数」的核心守卫 + 「衰减必须真的影响打分」的集成断言）。

**参数调温和（用户确认方案）**：`MATCH_DECAY_DAYS` 90 → **240**、`MATCH_DECAY_FLOOR` 0.2 → **0.6**。原 90 天/0.2 过激——76 天物品会被打到 0.2（12%），配合 0.35 手动阈值会使**结果集体消失**；温和档下老物品降至 38% **仍可见，无需改动阈值体系**。

**实测（真实模型 + 真实库）**：

| 创建时间 | 衰减乘数 | 匹配分数 |
|---|---|---|
| 今天 | ×1.000 | 58%（高置信）|
| 30 天前 | ×0.875 | 51% |
| 81 天前（库中实际） | ×0.662 | 38%（中等）|
| 300 天前 | ×0.600（触底）| 35% |

端到端：`POST /api/items/match` 返回 item64 = 0.3849（38%）。**测试 213 → 218 用例 / 216 passed / 2 门控 skip / 0 failed**。

### 14. 打分口径重构：按查询形态分三种检索模式 + 跨模态尺度映射 + 证据链（2026-09-21）✅
**起因**：用户实测「拿原图匹配只有 52%」，并判断「**算法思想有问题**」。逐阶段归因确认：
匹配没错（图-图 = 1.000），但**三个异质相似度被等权平均**——强证据被弱通道稀释，
跨模态惩罚又误伤，最终 52%。

**实验证据（真实评测集 78 有效对）**：正负样本分布重叠从单通道的 **0.067~0.158**
恶化到混合综合分的 **0.397**（2.5~6 倍）—— 这就是 AUTO/EMAIL 阈值长期「结构性无解」
的机制性原因。**不是样本不够，是尺子错了。**

**用户决策**：按查询形态分三种检索模式 —— ①文字检索 ②图片检索 ③图文混合检索；
每种模式**独立打分**，混合模式才合并。

**实现（巧妙之处：零分支代码）**
- 权重改为「**主证据 + 辅助证据**」：同模态（文-文 / 图-图）各 **0.75**、跨模态 **0.25**。
  配合既有「缺通道动态归一化」，三种模式**自动成形**：
  文字检索 → 0.75/0.25；图片检索 → 0.75/0.25；图文混合 → 0.43/0.43/0.14。
- **跨模态尺度映射**：跨模态余弦天生只落 0.15~0.35（CLIP 固有特性），按实测分布
  （负样本均值 0.194 → 0，正样本均值 0.298 → 1）线性拉伸到可读尺度。
  仅作用于外层加权与展示；阶段5 惩罚仍用原始余弦。
- **跨模态一致性惩罚触发条件收窄**：仅当「文-文高 **且** 图-图不高」时触发（真·文本撞车）。
  原条件 `max(图-图, 文-文)` 会误伤最可靠的匹配（原图自比被无谓压低 15.6%）。
- **三分数分离**（解决「阈值尺度」与「展示口径」两种需求）：
  `content_score`（不含类别/位置/时间，**与标定同尺度 → 阈值判定**）、
  `match_score`（含时间衰减 → 排序，实现新物品优先）、
  `similarity`（**最强证据通道 = 展示分**，供界面与邮件）。
- **证据链**：新增 `level`（确定为同一物品 / 高度疑似 / 相关 / 参考）、
  `basis`（命中依据）、`channels`（各通道原始值，透明可解释）。

**实测效果（真实模型 + 真实库）**

| 场景 | 改造前 | 改造后（展示分）| 等级 |
|---|---|---|---|
| 拿原图搜自己 | 52% | **100%** | 确定为同一物品 |
| 文字描述命中同款 | 58% | **96%** | 确定为同一物品 |
| 描述命中「眼镜」 | — | **100%** | 确定为同一物品 |

**★ 突破：AUTO / EMAIL 阈值首次标定成功**（此前多轮均为「无解」，Precision 上界 0.6889）

| 阈值 | 建议值 | Precision | Recall |
|---|---|---|---|
| MANUAL | 0.624956 | 0.75 | 91.7% |
| **AUTO** | **0.733952** | **91.7%** | 61.1% |
| **EMAIL** | **0.832069** | **100%** | 19.4% |

Recall@1 亦由 0.75 提升至 **0.7778**（@3/@5/@10 保持 1.0）。
⚠️ 样本量仍小（36 正样本）：EMAIL 阈值处仅 7 个正样本，**建议灰度观察后再启用自动推送**。

**测试**：218 → **226 用例 / 224 passed / 2 门控 skip / 0 failed**。
其中 22 例因口径变更按新口径**重算期望值**（含构造调整以适配映射与惩罚新条件），
断言强度不变；新增 8 例守卫（映射边界、主辅权重、证据链、惩罚触发条件）。

**遗留（下一步）**：前端结果卡片改用 `level` 上色与展示依据（当前仍按 similarity 与
阈值比较，尺度已不一致）；`match_service` 自动匹配路径与邮件模板适配新字段；文档全面同步。

### 15. 邮件通知排查 + 自动匹配阈值尺度修正（2026-09-21）✅
**用户反馈**：发布物品后「邮件通知机制没有触发」。

**排查结论（逐环核对触发链）**

| 环节 | 状态 |
|---|---|
| **灰度开关 `AUTO_MATCH_ENABLED`** | ❌ `.env:27` = **false** → `match_service.py:14` 直接 return（不打分/不落库/不通知/不发邮件）—— **直接原因** |
| **阈值尺度不一致** | ❌ 真实缺陷：判定用 `compute_weighted_similarity()` 返回值（**含时间衰减的排序分**）比 `MATCH_THRESHOLD_AUTO/EMAIL`，而阈值标定在**内容分**尺度 |
| EMAIL 阈值 | ⚠️ 新标定值 0.832（仅 19.4% 正样本可过），叠加尺度问题后几乎不可能触发 |
| SMTP 配置 | ✅ smtp.qq.com:465 + 授权码齐备；用户表 38/54 有邮箱 |
| 推送逻辑 | ✅ 完好（历史 85 条 matches + 166 条双向通知为证，最近一次 2026-07-02）|

**尺度缺陷的实测证据**：`「蓝牙耳机 ↔ 蓝牙耳机」`（真正匹配的一对）
内容分 **0.9377**、81 天衰减后排序分仅 **0.6278** ＜ AUTO 阈值 0.733952
→ 旧逻辑**永不推送**；修复后正确进入推送（且内容分 ≥ EMAIL 阈值 → 会发邮件）。
遍历全部 25 组跨类型物品对：旧逻辑通过 **0** 组，新逻辑通过 **2** 组（双向对），跨类别 23 组仍正确挡掉（无误报）。

**修复**
- `match_service.auto_match_and_notify` 改用 `compute_match_detail`：
  **判定用 `content_score`**（与标定同尺度）、排序用 `match_score`（含衰减 → 新物品优先）、
  通知与邮件展示用 `reference_score`（最强证据通道，不再被弱通道稀释）。
- 邮件触发同样改用 `content_score` 比较。
- 站内通知与邮件均加入**匹配等级**文案（「高度确定 / 高度疑似 / 可能相关 / 仅供参考」）
  与**命中依据**（图像高度一致 / 文字描述高度吻合 / 图片与描述相互印证）；
  `send_match_notification()` 新增 `level_text` / `basis_text` 参数，邮件模板显示「匹配等级 + 参考相似度 + 命中依据」。
- **测试有效性修复**：`test_qa_v350_precheck.py` 原有 4 处 mock 了**旧接口名**
  `compute_weighted_similarity`（现已改为 `compute_match_detail`）→ mock **全部静默失效**，
  其中 3 处因「期望不落库」而侥幸通过。全部适配新接口，并新增
  `tests/test_match_scale_consistency.py`（3 例）作为尺度守卫：
  ①内容分达标而排序分不达标时仍须落库；②邮件按内容分判定；③通知文案含等级。
- 测试：226 → **229 用例 / 227 passed / 2 门控 skip / 0 failed**。

⚠️ **仍未开启**：`AUTO_MATCH_ENABLED=false`（灰度期）。开启后新审核通过的物品会**真实推送**
站内通知与邮件；且只对之后新审核的物品生效（不回溯已审核的历史物品）。

### ⚠️ 如实声明（重要）
- **`MATCH_THRESHOLD_AUTO` / `EMAIL` 仍不可用**（Precision 上界 0.6129 → 扩充轮后 0.6889，均 ＜ 0.90）：线上**自动匹配 / 邮件通知**的阈值**尚未收敛**，禁止表述为「已可靠标定」；扩充评测集复标已完成（2026-09-14，84 对），结论为**结构性无解**——解除须待真实物品类别多样性增长。
- **权重只能给方向性结论**（`W_COLOR≈0`、文本主导）：合格集合 102 个并列，**不存在唯一最优权重**。
- ✅ **「已用真实模型验证」这一档已非空**：真实权重已在本机下载并端到端验证（真实 `Recall@3=1.0` / `Recall@1=0.7917`）——与上一轮「本机从未加载真实权重」的声明已不同。
- 换模型后**必须重嵌入全库向量**（`image_vector` / `text_vector`）；**两代向量空间不兼容、不可混用**（`color_vector` 27 维不受影响、不重算）。
- 历史 `matches.similarity_score` 存的是**旧口径**分数，展示时不得与新的「相似度 XX%」并列比较。

### 回归基线
- 升级前备份：`backend/lost_found.db.bak-*`（重嵌入脚本自动冷备）。

---

> **当前版本**: V3.6.0 | **下一迭代**: V4.0 — PostgreSQL + pgvector / Celery + Redis / OSS + PWA
