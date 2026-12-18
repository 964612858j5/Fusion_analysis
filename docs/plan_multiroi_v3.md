# Block01 多 ROI 架构升级 v3 —— 定稿方案（待用户批准）
日期 2026-12-18。来源：用户方案 v3 + 用户逐条裁决（本文件为准，取代 plan_multiroi2.md 中 M2b 及之后内容，以及 M2a 的“关闭即不运行”和复选框形态）。讨论记录：.handoff/brief_multiroi_v3.md、astra_mr_v3.txt、neon_mr_v3.txt。

## 0. 用户裁决汇总（不得偏离）
R1 典型场景：一张片子上一块 TMA + 一大块非 TMA 组织（如 tonsil）；不同组织参数需分开调。
R2 ROI 块：各步骤 viewer 顶部、类似 patch 块；无复选框；点击切换开/关（亮=开），可同时开多个；Step0 的块带 × 删除。ROI 块独立一行，不占 patch 条位置。
R3 显示与编辑：开着的 ROI 都显示（各按自己的配置渲染，允许配置不同同屏）；**一次只编辑一个“当前 ROI”**，通过**点击选定**（点画布上 ROI 内部或点 ROI 块），不随鼠标悬停切换；当前 ROI 在 Tissue Navigator 中边缘高亮（同选中 mask 样式），主画面也有高亮边框。
R4 通道面板/直方图/Auto 窗：只针对当前 ROI 的像素；标题注明 ROI 名。
R5 应用按钮（ROI 块行最右侧）：“应用到所有 ROI”与“应用到指定 ROI”（弹出列表勾选）。Step0 应用 = Step0 参数；Step1 应用 = 通道选择与融合权重，**不复制 Step0 Min/Max/Gamma**。
R6 Step0 全部逐 ROI：背景校正方法（tophat/cucim/original）及参数、Min/Max/Gamma。未保存修改切换 ROI 时保留（复用 session drafts）；Step0 Save = 保存所有 ROI 的全部 Step0 参数。
R7 Step0.5：允许画到 ROI 外；Save 时**所有 ROI 并集之外一律清除**，包括 core；跨边界 core 只保留 ROI 内部分（面积与定量随之变化）；清除前弹窗提示。
R8 **工作区（存档）相互完全独立**：Step0.5 标注（mask、core、map、编号、Run/QC、排除区）按工作区各自一份；存档 2 删除不影响存档 1。——Save as 新建存档 = 复制当前存档的全部进度（含 Step0.5 标注）成为独立副本，此后互不影响；不得混入其他存档的任何内容（用户 2026-12-18）。这推翻 docs/regions_tools_redesign.md §12.1（2026-12-17 “所有工作区共享 Regions 文档”），需同步修订该文档。
R9 Step1：Save Fusion Settings 保存所有 ROI（含未开的）的融合配置。“已配置”= 该 ROI 做过 Save Fusion Settings（不看权重）。Random/预分割遇到未配置 ROI 弹窗提示，继续则跳过。
R10 Step2：加 “Skip ROIs” 按钮（类似 skip tiles，用户指定哪些 ROI 不运行）；未配置 ROI 自动跳过。关闭显示的 ROI 仍参与运行。Step3/Step4 同理（处理有结果的 ROI）。
R11 不做“命名设置方案”。D11 Rust 默认；D12 一键全部导出；D13 无旧项目，不做兼容迁移。

## 1. 分阶段（v3.1，按 Astra/Neon 方案审查修订；每阶段独立批准、验收、提交、可回退）
通用：每阶段方案须写明公开操作、持久化变化、下游可用范围、回退后数据处理；配置只保持普通可序列化 JSON，不做导出框架；D13 无旧项目，不做旧路径兼容分支。

V1 Viewer 技术验证（原型分支，不进主线；V6 按验证结论正式实施）
  - 最小双区域渲染：每 ROI 自己的来源、窗、通道/权重、polygon 裁剪。缓存规则：不同来源不得错误复用，相同 raw 来源可共享。
  - 必测：同名通道 + 不同校正来源/像素；两 ROI 落在同一瓦片（紧邻、bbox 重叠但 polygon 分离、部分重叠）不串区，重叠绘制顺序确定、裁剪无渗漏；快速切换、缩放拖动、重新显示无串区；只改当前 ROI 的窗/权重时，其他 ROI 不重新解码/上传。
  - 通过标准：与单 ROI 渲染逐像素对照（容差写入报告）；帧时间与显存相对单 ROI 的增幅给出数值；Ubuntu 真机看实际显示。Step0 实时校正预览、Regions、Step2 DAPI 只做可行性评估。
W 工作区独立 Regions（R8，独立块，V1 之后、V2 之前）
  - regions_draft.json、regions.json、tma_cores.parquet、tma_study.json（map）、dearray 候选、编号、Run/QC 全部按工作区存放；Regions 页按工作区重新加载；Step1/Step2/provenance 读取改为当前工作区；Save as = 复制当前存档全部进度为独立副本。已冻结的运行快照不变。
  - 修订 docs/regions_tools_redesign.md §12.1 等、UI_SURFACE_RULES.md 对应条目。
  - 验收：同片 A/B 两存档分别选 map、编号、改 Run/QC、删除、保存、重开，互不影响；Save as 副本独立；历史运行与导出不变。
V2 ROI 块控件 + 当前 ROI（Step0、Step1）
  - 新 ROI 块行替换 M2a 复选框条；点击规则见 §3 Q1；Navigator 与主画面高亮当前 ROI；Step0 × 删除复用现有删除。
  - 过渡期契约：V2–V5 主画布只渲染当前 ROI（开关状态先记录，V6 生效同屏）；M2a“关闭即不运行”保留到 V8/V9 被替换；不得把当前 ROI 配置套用到其他 ROI。
  - Step1 四个按钮的删除单独审批（Load Previous Step1 Session 有用户主动选文件语义），先给核实结果。
V3 Step0 逐 ROI Intensity：Min/Max/Gamma 按 region_id 分表；直方图、Auto 窗只用当前 ROI 像素，标题注明 ROI 名；drafts 按 region_id 切换保留；Save 全部；应用到所有/指定 ROI。
V4 Step0 逐 ROI 背景校正：方法与参数、草稿按 region_id；增量判重、产品签名、M0 读取、Step4 现有读取按 ROI；应用到所有/指定 ROI 覆盖校正参数。多 ROI 导出留 V10。
V5 Step1 逐 ROI 融合配置：草稿/快照/Save Fusion Settings 全 ROI；“已配置”= 做过全量 Save（未开、零权重也算）；应用到所有/指定 ROI 只复制通道与权重，验收确认不覆盖目标 ROI 的窗。
V6 多 ROI 同屏正式上线（Step0、Step1），按 V1 结论实施。
V7 Step0.5 多 ROI：同屏、当前 ROI 编辑、R7 裁剪——范围 = 本工作区全部 ROI 并集（含关闭的 ROI）；覆盖完全删除、跨界裁剪、裁剪后分裂、编号释放、Run/QC 一致、取消不改草稿；直接 Save 与跳转确认 Save 两条路径；验证 Step4 实际面积按裁剪后计算。
V8 Random 与预分割：按已配置 ROI，提示后跳过未配置；全部未配置时拒绝，绝不退化为整片。
V9a Generate：逐 ROI 冻结快照。V9b Step2：Skip ROIs 按钮，逐 ROI 串行（复用现有单 ROI worker），失败即停、保留已完成结果；全部 Skip/未配置时拒绝；Step2 Viewer 的 ROI 块与同显。
V10 Step3 + Step4：ROI 块、多 ROI 结果同屏、分 ROI 导出 + 一键全部导出。
之后：待办 1 配置导出/跨切片复用；待办 2 命令行批量。

## 2. 约束
- 不新增命名方案/新缓存层/通用调度器；未保存修改复用 session drafts。
- 新增或扩展 registry/cache/状态机须在对应阶段方案中写明并经用户批准。
- 测试只用合成数据。每阶段 Astra+Neon 审查，用户授权提交、推送。

## 3. 用户裁决（2026-12-18）
Q1 ROI 块点击：点关着的块 = 打开并设为当前；点开着非当前的块 = 设为当前；点当前块 = 关闭（当前顺延到下一个开着的 ROI）。**画布上点击 ROI 内部不切换当前 ROI**（容易误触，尤其拖拽时）。
Q2 实际像素重叠的 ROI：允许显示，不能同时正式运行，需用 Skip ROIs 跳过其一。
Q3 Random：所有 ROI 一共 N 个。
方案 3.1 获批，启动 V1。
