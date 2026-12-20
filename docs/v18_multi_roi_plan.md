# v18 多 ROI 全流程实施计划（已批准）

本文件是 v18 多 ROI 工作的封闭白名单入口。产品规则见附录 A，技术方案见第一部分，逐块逐函数白名单见附录 B。任何不在白名单内的文件、函数、界面文字和行为都不得修改。

## 用户裁定（2026-12-20）

- **P6 批准**：v18 使用新的存档格式（project schema v2），不打开、不迁移、不写入 v17 及更早的项目。项目尚未交付，不考虑兼容。
- **P1、P2、P3、P4（分段）、P5a、P5b、P7a、P7c、P8a、P9、P10、P11、P12（分段）、P13、P14、D1**：按推荐批准。
- **P7b**：先在 Ubuntu 上做原型并实测显存，再决定。
- **P8b**：暂不批准。**P15 / B15**：推迟。
- **I1–I5**：按第六节推荐。
- **Neon 的条件**：本文件写入仓库；B0 先于 B1；B4 的“显示 ROI 以外区域”开关先出样图并经用户确认；开放覆盖保存的局部失效前必须完成 B8；P7b 先做原型；B4c（Python GPU）单独验收。
- 每块需要用户单独启动。提交和推送分别取得授权。
- **B1 补充裁定（2026-12-20）**：按钮不写作用范围；单击、Shift、菜单选 ROI 时视野不动，双击像点 Patch 块一样落到该 ROI；Step0 提示改为 `Activate an ROI first.`；Tissue Navigator 中 Hidden ROI 画虚线轮廓、不填充。

---

# 第一部分　技术方案定稿


## 一、结论

**建议按已确认的《多 ROI 产品规则》实施。Astra 与 Neon 的总体技术方向已经达成共识，保留现有架构，按 ROI 扩展输入、显示、保存和运行范围。**

本轮定稿有五项重要调整。

1. **先解决同屏显示，再做全 ROI Find。** 顺序调整为 B1 → B4 → B2 → B3，尽早在 Step0.5 验证真实使用体验。
2. **Patch 归属独立成块。** 从 Regions 编辑中拆出 B3P，避免跨模块修改混在一起。
3. **校正产品采用几何身份定位。** 推荐 `region_id` 作为新版 zarr 组名，彻底解除改名与产品定位的耦合。
4. **Viewer 优先复用现有通道、缓存及渲染机制。** 推荐逻辑通道编号，先验证 Rust + CPU，再完成 Python GPU 兼容。
5. **Navigator 的逐区校正缩略图推迟。** 三态轮廓、编辑权限和导航必须完成，缩略图精确合成单独审批。

不新增全局 ROI registry、authority、独立 Viewer、联合 scheduler、事务 journal 或永久 ROI UUID。不改变科学算子及其结果语义。

**建议首先审批 B1 和 B4 的实施范围。** 后续块分别启动，本文定稿不构成实施授权。

### 实施基线

已只读核实：

| 项目 | 实际状态 |
|---|---|
| 当前分支 | `v17` |
| 当前 HEAD | `52c0e67` |
| v18 | `f86c572` |
| v18 独有提交 | 0 |
| v18 落后 v17 | 1 个提交 |
| 工作区 | 干净 |

实施前将 v18 快进到 `52c0e67`，以此作为统一开发、数值回归和性能对照基线。保留 v17，不额外生成 merge commit。

---

## 二、逐条回应 Neon 评审

| Neon 意见 | 结论 | 理由及定稿调整 |
|---|---|---|
| Step0 Explore 默认 Rust 路径漏列 | **采纳** | B7 补齐 `ViewerCore`、`PythonSourceAdapter` 和 Python source 生命周期。 |
| `MAX_LIVE=2` 无法满足多区实时预览 | **采纳** | 单独申请有限扩展，保留已有编号、退出和资源预算机制。 |
| Rust 单 `Ch` 无法混用不同来源及格式 | **采纳** | 使用逻辑 `Ch`，raw 共享，独立校正源分别编号。 |
| 不改 cache、GPU store、VT 的底层键结构 | **采纳** | 优先保持 `(Ch, TileAt)`，避免修改三套存储结构。 |
| Step3 多 pass 清屏和 stencil 冲突 | **采纳** | B4 解决底图分区合成，B13 实现逐 mask layer 裁剪。 |
| 视口外提示仍绑定单 ROI | **采纳** | 按可见 ROI 实际范围判断。 |
| 校正 zarr 组名与改名冲突 | **采纳** | 推荐使用 `region_id`，补齐全部关键读写入口。 |
| `rewrite_geometry` 仍只接收一个 ROI | **采纳** | B8 使用完整几何集合，保留 workspace manifest 的既有摘要职责。 |
| Mixed 控件缺少实现说明 | **采纳** | 按字段显示 Mixed，加载控件不得触发写回。 |
| Save dot 聚合缺失 | **采纳** | 提出明确优先级，单独确认。 |
| Regions `merge/unmerge` 漏项 | **采纳** | 同时补齐 Group、Union、删除、转换后的归属检查。 |
| Preseg 单 loader、bounds、snapshot | **采纳** | B10 按 ROI 分组执行已有任务流程。 |
| Montage 单份 LUT | **采纳** | 复用 B4 分区显示输入，按 Patch 所属 ROI 供给窗口。 |
| Step2 静态概览局部坐标 | **采纳** | 统一为全片 level-0 世界坐标。 |
| Step2 进度信号缺 ROI | **采纳** | 补齐事件发送端和接收端。 |
| Recovery、preseg contract、Fusion mismatch 漏项 | **采纳** | 联合运行前逐区预检查。 |
| StarDist 目前只检查一个输入尺寸 | **部分采纳** | 源码 `step2_page.py:1587–1608` 已检查多个输入尺寸，但共用一套网格。需要扩展为各自网格。 |
| Step3 core/exclusion 只读取一个 run | **采纳** | 各 ROI 从自己 Use 的 run 读取快照。 |
| Step4 混合结果和 `_pending_run` | **采纳** | 整批兼容性预检查，待切换内容改为完整作业清单。 |
| 旧项目拒绝必须批准 | **采纳** | 单独安排格式审批，处理 legacy 和吞错后继续写入的问题。 |
| Apply to 来源、Random 范围未明确 | **采纳** | 列入实施细节审批。 |
| 同步 UI_SURFACE_RULES | **采纳** | 单列文档块，只同步已确认规则。 |
| Rust、CPU 优先，Python GPU 延后 | **采纳** | 分阶段验收，保留 Python GPU 最终兼容要求。 |
| Navigator 逐区背景推迟 | **采纳** | 优先保证定位和三态反馈。 |
| Patch 从 B3 拆出 | **采纳** | 独立 B3P。 |
| B8 移到 B9 后 | **部分采纳** | B9 可先验证固定几何 Generate，B8 必须在开放覆盖保存及下游正式闭环前完成。 |
| B4 提前 | **采纳** | 避免先完成全区候选写入，却无法在画面上验收。 |
| schema 一次切换 | **采纳，调整时点** | B1、B2 已涉及持久化。推荐在首次写入新版格式前完成隔离，避免产生混合格式项目。 |
| 文件行号和白名单修正 | **全部采纳** | 下文按实际函数补齐，不以旧行号作为修改授权。 |

另外，本轮源码复核补充两处 Neon 未完全展开的耦合：

- `core/io_loader.py:144–216` 同样按 ROI 名称读取校正产品，必须纳入 B6。
- `ui/step0/step0_page.py:13046` 当前在校正完成前调用 `rewrite_geometry()`。B8 必须验证覆盖保存失败时，几何、配置和正式产品仍一致。

---

## 三、共识架构

### 3.1 ROI 身份与三态

复用现有 `region_id_of_roi()`，以 workspace 限定身份有效范围。

| 数据 | 处理 |
|---|---|
| workspace ID | 存档隔离 |
| region ID | ROI 几何身份、设置、产品和结果关联 |
| ROI name | 可修改的显示名称 |
| Hidden | 现有 `_disabled_region_ids` |
| Active | 新增一个有序 `_active_region_ids` |
| Shown | 全部 ROI 减 Hidden、Active |
| Visible | 全部 ROI 减 Hidden |

`session.json` 的 `roi_view` 只新增一个字段：

```json
{
  "roi_view": {
    "disabled_region_ids": ["reg_C"],
    "active_region_ids": ["reg_A", "reg_B"]
  }
}
```

保留 `_active_roi` 作为旧控件需要单一焦点时的兼容入口，逐步解除它对显示和执行范围的决定作用。

无 Active 允许 Visible 正式运行。全部 Hidden 禁止正式运行，Find 仍覆盖全部 ROI。零 ROI 保留 Full slide。

状态变化只更新视图 session，不提交科研设置，不触发自动运行。

### 3.2 数据组织

| 内容 | 实现 |
|---|---|
| Intensity | 复用 `SHARED_TABLE`、`_roi_window_records`、`_saved_roi_windows` |
| 校正 | 在现有 `correction_config.json` 和 Step0 draft 中增加 `rois[region_id]` |
| 校正产品 | 推荐 `corrected_channels.zarr/<region_id>/<channel>`，coarse/display 同步 |
| Patch | 复用现有唯一归属判定和稳定 Patch ID |
| Regions | 每 workspace 一份现有 W1 文档，一个 `DraftHolder` |
| core、exclusion | 各增加 `owner_region_id` |
| Fusion | 共享权重，逐区冻结窗口和校正产品身份 |
| Step2 | 共享方法参数，逐区网格、skip、Regions snapshot |
| Step3 | 扩展 `ProjectState`，每区一个显式 Use |
| Step4 | 复用单区量化函数，串行逐区发布独立结果 |

新 ROI 的校正从已保存整片配置继承，缺失时 Original。Intensity 从整片初始窗口取得，Reset 同源。

校正读取始终先看正式决策。Original 忽略残留校正数组，要求校正却缺少产品时明确报错，禁止补 raw。

### 3.3 同屏 Viewer

继续使用现有 `Step1WholeSlideMount`、`Step1ViewerBinding`、Step0 Engine Mount 和相机机制。

每次显示提交携带多个区域的参数：

```text
当前视口
 ├─ ROI A：polygon + sources + LUT
 ├─ ROI B：polygon + sources + LUT
 ├─ ROI C：Hidden，留空
 └─ ROI 外：按当前 Step 的背景规则处理
```

**Rust 推荐采用逻辑通道编号。**

- raw 通道共享原始编号。
- 独立校正来源按 `(region_id, channel)` 分配当前 manifest 内的逻辑编号。
- 每个编号对应唯一来源、格式及 coarse/display 层。
- 保留现有 `Ch = u16`、缓存键、VT、显存总预算。
- 避开 `python_source.rs` 从 `0x8000` 开始的保留区，明确编号容量检查和拒绝行为。
- 不新增全局编号管理器。

**Step0 实时预览推荐原生路线。**

已保存产品使用现有 Rust corrected 路径。需要实时计算的预览继续使用 `PythonSourceAdapter`，相同通道、方法、有效参数且计算输入一致时复用来源。对确实需要的多个 live source 单独申请有界扩展。

不采用逐 ROI 创建 ViewerCore，也不默认把整条读取链改成 Python 拼图。

**渲染要求**

- 每帧统一清屏，逐区完成 polygon 裁剪和合成。
- LUT 在各自区域内生效。
- Step3 每个 mask layer 按所属区域裁剪，避免其他 ROI 的 stencil 或 scissor 影响它。
- 背景开关只影响定位背景，不暴露 Hidden，不进入科研计算。
- CPU 提供数值参考，Rust 为 Ubuntu 默认验收路径，Python GPU 独立完成兼容。

### 3.4 Regions 与科学执行

一次整片 Find → 全 ROI 实际像素相交 → 去重及冲突检查 → 一次 `append_candidates()` → 同一份 draft。

~~跨界芯人工确认归属~~（用户 2026-12-20 改判）：跨界芯只保留一个对象，编号、Donor、Sample、QC、Run 只有一份，照常编辑；每个相交 ROI 只分析该芯落在本 ROI polygon 内的部分；表格 Status 末尾只标 `Multi-ROI`（如 `Numbered · Multi-ROI`，不写 ROI 名称；该标记按多边形几何判定，贴边 1–2 像素可能不标）；Find 与分析按实际像素判定，不设面积门槛；Hidden ROI 中的部分不分析、不补跑；按芯汇总时各部分合并为该芯一行，按 ROI 查看时各算各的部分。

Step2 继续根据每个 ROI 的正式 Regions 内容选择已有分析方式。共享 map，保持已有 cores、普通组织、排除区计算语义，不新增永久 ROI 类型。

### 3.5 保存与结果保护

- Patch 继续通过现有 geometry worker 持久化。
- ROI 范围变化继续要求 Step0 Save，默认 Save as。
- Overwrite 按完整几何集合比较，只使受影响 ROI 的当前结果引用失效。
- 改名保留设置、产品及结果。删除再重画不能自动恢复已删除对象的人工确认和 Use。
- 保留现有 staging、`ProductSwap`、`swap_in`、`swap_whole`、rollback。
- 冻结历史 run 和 Regions 快照，不改写、不自动删除。
- 保留 v17 校正产品原位更新语义，不擅自引入不可变历史校正版本系统。

---

## 四、实施分块与封闭白名单

### 4.1 白名单定义

为控制篇幅，**本定稿继承 附录 B 各块逐文件、逐函数白名单，叠加下列明确增删项**。两者合起来是完整白名单，下文同时列出各块主要入口。

原稿 SHA-256 前缀为 `43bca97edd2b6778`，固定此次读取版本。原稿中的可选扩围不自动生效。

缩写沿用原稿：

| 缩写 | 文件 |
|---|---|
| MW | `ui/main_window.py` |
| S0 / OP / SC | `ui/step0/step0_page.py`、`overview_panel.py`、`search_ctrl.py` |
| S2 / S4 | `ui/step2_page.py`、`ui/step4_page.py` |
| RD / RA | `core/regions/document.py`、`analysis.py` |
| VM / VB | `ui/step1_viewer_mount.py`、`step1_viewer_binding.py` |
| SMW | `workers/segment_merge_worker.py` |
| RS | `native/fusion_viewer_core/src/` |
| H | `core/step0_handoff.py` |

`+` 表示拟新增局部函数。所有列出的函数只允许修改本块职责。审批编号详见第五节。

### 4.2 实施顺序

| 阶段 | 顺序 | 验收目标 |
|---|---|---|
| 准备 | B0 | 基线、格式隔离、规则同步 |
| 第一阶段 | B1 → B4 → B2 → B3 → B3P | Step0.5 多 ROI 同屏、Find 和编辑 |
| 第二阶段 | B5 → B6 → B7 | 独立 Intensity、校正和真实同屏 |
| 第三阶段 | B9 → B8 → B10 | Generate、结果保护和预分割 |
| 第四阶段 | B11 → B12 | 多 ROI 联合正式分割 |
| 第五阶段 | B13 → B14 | 多结果选择和联合量化 |
| 收口 | 全流程验收，B15 可选 | Ubuntu 4090 完整闭环 |

### 第一阶段之前

#### B0　基线、规则及格式隔离

- **目标与可见变化**：v18 快进；同步最终产品规则；若批准 P6，新版明确拒绝不兼容项目。
- **白名单**：`UI_SURFACE_RULES.md` 仅直接冲突条款；`core/project_identity.py` 的 `PROJECT_SCHEMA_VERSION/check_project_schema/read_project_schema`；`utils/roi_project.py::ensure_project_manifest`；S0 `_rm_old_project_refused/_open_existing_workspace/_reload_from_paths/_save_and_continue`。格式部分从原 B6 移到本块。
- **不含**：迁移工具、历史项目改写、其他文档整理。
- **审批**：P6、D1。
- **风险及回退**：旧目录误写。拒绝检查必须先于清理和写入；回退代码，保留独立新版目录。
- **测试/真机**：新建、legacy、v17、未知版本合成项目，验证拒绝后原目录逐文件不变。

### 第一阶段　优先打通 Step0.5

#### B1　三态、ROI 块、定位和 Navigator 权限

- **目标与可见变化**：Step0、0.5、1 三态块，Shift、右键、双击、七块溢出菜单、Full slide、状态恢复、范围文字。Navigator 同步三态，ROI 编辑仅 Step0。
- **白名单**：原 B1；补 MW `_on_step0_complete/_discard_step1_dataset_state/_step0_rois_deleting/_apply_owner_camera_to/_refresh_roi_outlines/_draw_roi_outline`；OP `set_edit_policy/set_rois_and_patches/_on_overview_click`；S0 `_apply_navigator_edit_policy`。
- **不含**：Find、像素来源、科学运行、Navigator 背景重算。
- **审批**：P1。
- **风险及回退**：切 workspace 串状态、切 Step 丢视口。撤回三态及 session 扩展，保留 disabled 旧机制。
- **测试/真机**：0/1/3/8 区，零 Active、全部 Hidden、重新打开、单击倍率不变、双击完整居中。

#### B4　原始通道多 ROI 同屏

- **目标与可见变化**：Step0.5、1、3 原始像素真正同屏，各区独立 LUT，Hidden 留空，ROI 外背景开关。
- **白名单**：原 B4a–d；补 `ui/step1_core_adapter.py::REQUIRED_CORE_API/core_unavailable_reason`；RS `py/mod.rs::fusion_viewer_core`、`viewer.rs::new/set_display`、`frame/shown.rs::shown_rows`、`frame/covered.rs::covered_by`。原 `refresh_status/_gpu_roi_polygon/_finalize` 必须覆盖多区。
- **顺序**：B4a 公共输入 → B4b CPU → B4d Rust → B4c Python GPU。先以 CPU、Rust 验证方案。
- **不含**：校正多来源、缓存结构、预取、线程、Step3 正式结果选择。
- **审批**：P4。
- **风险及回退**：斜边泄漏、清屏覆盖、错误就绪判断。按后端逆序撤回。
- **测试/真机**：共边、凹区、窄区、极端 LUT、背景开关，逐区对照 CPU 像素；检查缩放、平移、首帧及通道加载顺序。

#### B2　全 ROI Find 与跨界芯归属

- **目标与可见变化**：包括 Hidden 在内一次 Find；跨界芯出现待确认状态及归属确认操作。
- **白名单**：原 B2，以 RD `append_candidates/new_core/+intersecting_regions/+confirm_region_owner`、`cores_actions.py::find_cores/_detect_done`、RA `analysis_mode/select_cores/select_cores_without_map/build_snapshot` 为主。补 RD `set_core_run/set_core_runs/set_runs`。
- **不含**：检测算法修改、逐 ROI 重跑、拆分 Regions 文档、提前解除 Step2 拒绝。
- **审批**：P2。
- **风险及回退**：重复芯、未确认芯进入编号或执行。撤回扩展追加和归属读取，隔离新版合成项目。
- **测试/真机**：重复 Find、空隙、Hidden、跨界、有无 map、保留既有编号及 QC、Undo/Redo，实际查看各区候选。

#### B3　Regions 多 Active 编辑

- **目标与可见变化**：编号、Run/QC、删除、排除区编辑按 Active 生效；点击 Shown 对象只激活并选中。
- **白名单**：原 B3 中 Regions 和 RD 部分，移除所有 Patch 函数。补 `ui/regions/page.py::cores_editable/undo/redo`；`cores_actions.py::_ask_exclude`；`shapes.py::merge_blocker/masks_to_exclusions`；RD `merge/unmerge/merge_plan/merge_pieces/union_pieces/delete_pieces/classify_masks/update_exclusion/set_qc`。
- **不含**：重构 DraftHolder、放开未授权的芯几何编辑、替换检测算法。
- **审批**：P3。
- **风险及回退**：表格、快捷键或合并跨区误写。撤回编辑范围扩展，保留 B2 归属记录。
- **测试/真机**：Line、框选、表格编辑、批量 Run、QC、转换、跨区合并、Undo，切区不清草稿和历史。跨不同归属的合并建议拒绝，避免静默改派。

#### B3P　Patch 唯一归属与编辑权限

- **目标与可见变化**：按绘制位置归属，保护冻结区。多 Step 使用同一 Patch 选择和写入路径。
- **白名单**：原 B3 的 OP `_find_roi_for_patch/_add_patch/add_patch_rect/add_patch_rects/_commit_patch_geometry/eventFilter`，S0 `_patch_roi_index/_select_patch/_delete_selected_patches/rename_patch`，MW `_step0_patch_choose_roi/_select_step1_patch_choice/_select_regions_patch/_select_step3_patch/_filter_patches_to_roi`。补 OP `restore_patch_records/remove_patches/_begin_patch_drag`；S0 `delete_patch/delete_patches`；MW `_step1_patch_choices/_on_preseg_patches_delete/_on_load_preseg_plan`。
- **不含**：预分割引擎、geometry worker 内部调度、Patch ID 规则修改。
- **审批**：无新机制，单独批准编辑作用域。
- **风险及回退**：拖动、计划恢复或批量删除越区。撤回权限判断，保留 Patch 记录。
- **测试/真机**：共边归属、跨区拖动、Shown 首击、Hidden 命中、删除、改名、计划恢复、持久化重开。

### 第二阶段　逐 ROI 图像条件

#### B5　多 Active Intensity

- **目标与可见变化**：Mixed、字段统一编辑、合并直方图和 Auto、Reset、独立 Intensity Apply to。
- **白名单**：原 B5；补 S0 `intensity_roi_key/_apply_windows_all_rois/_step0_roi_save_config/rm_save_shared_windows`；`ui/widgets/channel_workbench.py::_build_inspector/_on_gamma_spin_inner`。
- **不含**：Viewer 读取、缓存、校正产品、Generate。
- **审批**：无新增存储；交互细节 I1、I2。
- **风险及回退**：Mixed 被动写回或修改 Gamma 时覆盖 Min/Max。撤回多选控件绑定，原逐区窗口表继续使用。
- **测试/真机**：合并样本直接计算核对；无样本拒绝；Apply 到 Hidden 只改草稿；拖动时多个 Active 同时变化，Shown 不跟动。

#### B6　逐 ROI 校正、产品格式与增量保存

- **目标与可见变化**：逐区方法、参数、通道决策、Mixed、Correction Apply to、真实保存和恢复。
- **白名单**：原 B6 除移至 B0 的版本检查；补以下入口。

| 文件 | 函数 |
|---|---|
| S0 | `_correction_settings_changed/_save_signature/_rm_base_sigs/_rm_step0_draft/_apply_corrected_store/_apply_source_aware_identity/_corrected_available_channels` |
| SC | `read_corrected_zarr_state/WsiCorrectionWorker.__init__/run` |
| H | `ensure_empty_corrected_zarr/write_handoff/clean_correction_config` |
| `sources/corrected_zarr.py` | `CorrectedZarrSource.__init__` |
| `utils/calibration_source.py` | `corrected_ownership_matches/open_corrected_channel_array` |
| `core/io_loader.py` | `set_corrected_roi/set_corrected_zarr_store/corrected_store_binding/_read_region` |
| `core/quant_sources.py` | `_corrected_group/_corrected_decisions/_corrected_source/resolve_quant_job/JobReader.__init__` |
| `core/provenance.py` | `workspace_regions/_scope/corrected_group/register_corrected_channels/register_fused` |

- **不含**：TopHat/cuCIM 算法、数值精度、额外产品版本、journal 扩展。
- **审批**：P5a、P5b。
- **风险及回退**：错误来源、改名断链、保存误覆盖。分配置、控件、产品三个提交；旧新版目录隔离，依赖块逆序回退。
- **测试/真机**：同通道 TopHat/cuCIM/Original 与各自单区基线比较；只改 R2 一个通道，检查其余数组、身份、显示层不变；取消、失败、改名重开。

#### B7　真实校正同屏与 Step0 Explore

- **目标与可见变化**：各区显示自己的真实校正产品和 LUT，Step0 同时显示实时预览、冻结区、Hidden 空白以及区外默认背景。
- **白名单**：原 B7；追加以下必要入口。

| 文件 | 函数 |
|---|---|
| `viewer/step1_source.py` | `_product_token/decision/_resolve_coarse_plane` |
| `ui/step1_viewer_host.py` | `Step1TileProvider.read_tile_key` |
| `ui/step1_core_binding.py` | `_channel_names/_rows/build/refresh_display` |
| `ui/step0/engine_mount.py` | `_source_setup/_build_candidate/_take_selection/_converge/_retire_python/_marker_row/_push_display` |
| `ui/step0/python_source.py` | `register/retire/selection_of/_key` |
| `viewer/correction_plan.py` | `saved_product/_resolve` |
| RS `viewer.rs`、`py/viewer.rs` | `new/set_display`，后者另含 `add_python_source/drop_python_source` |
| RS `python_source.rs` | `MAX_LIVE/PythonSources.add/remove` |
| RS `viewer/demand.rs` | `add_python_source/drop_python_source` |
| RS `pool/worker.rs` | `read_tile`，仅来源及区域传递 |
| RS `frame/covered.rs` | `covered_by`，仅逐来源有效范围 |

- **不含**：`cache.rs/gpu_store.rs/vt.rs` 键结构、预算策略、调度、线程池、预取、reduction 算法。
- **审批**：P7a、P7b、P7c。
- **风险及回退**：最高风险之一。来源编号冲突、混合格式、低倍泄漏、资源增长。分下游读取和 Step0 实时预览回退，缺失正式产品不允许以 raw 冒充。
- **测试/真机**：同一 tile 跨多个来源，U8/U16/F32 混合，三个以上不同实时条件，快速切方法、Save 刷新、多通道低倍全景、显存和关闭释放。

### 第三阶段　Step1 与覆盖保护

#### B9　逐 ROI Save Fusion Settings 和 Generate

- **目标与可见变化**：冻结全部已保存 ROI 的设置，Generate 只运行 Visible，各自采用正式校正和 committed 窗口。
- **白名单**：原 B9；补 MW `_write_fusion_settings/_committed_fusion_settings/_require_committed_fusion_settings/_fusion_display_mapping/_expected_fused_zarr_meta/_rm_reuse_fuse_run`；OP `FullFusionWorker.__init__/_region_sources/_channel_norm/_build_fuse_job/run`。
- **不含**：Rust fusion kernel、权重公式、预分割、覆盖保存。
- **审批**：P9。
- **风险及回退**：草稿混入、整批错误复用。撤回新版 snapshot 和 reuse 判断，保留已发布产品。
- **测试/真机**：逐区 zarr 像素对比；只改 R2 后验证复用失效；零 Active 有 Shown；运行中切状态；整批取消和正式发布。

#### B8　几何覆盖与局部结果失效

- **目标与可见变化**：改名保留数据；改形状、删除、新增后，Overwrite 只影响相关 ROI。
- **白名单**：原 B8；补 S0 `_rm_keep_settings/_rm_restore_settings/_rm_publish_correct_run/_on_wsi_finished/_on_wsi_canceled/_on_wsi_error/_restore_workspace`；H `commit_geometry_only` 仅保护既有 Patch 边界；`utils/workspace_session.py::rewrite_geometry/workspace_regions`；MW `_rm_fuse_item/_rm_region_key/_rm_bind_step2/_a8_follow_workspace`。
- **不含**：删除历史、修改历史快照、新事务系统、自动继承人工确认。
- **审批**：P8a；P8b 条件审批。
- **风险及回退**：最高数据风险。先用现有 staging 和交换机制验证，失败恢复不成立则停止覆盖子块，保留 Save as 和旧保护。
- **测试/真机**：完整 R1/R2/R3 项目只改 R2；逐项核对 R1/R3 产品、Use、编号、QC 和结果可用性。覆盖取消、保存失败、同形重画及重新打开。

#### B10　多 Active 预分割与 Montage

- **目标与可见变化**：多个 Active 的已选 Patch 一次运行，各自采用正确来源、ROI mask、bounds、窗口及 Regions 快照。
- **白名单**：原 B10；补 MW `_random_patches_request/_on_random_patches_done/_on_preseg_use/_refresh_preseg_results`；`ui/step1_presegmentation/run_job.py::PresegRunJob.__init__/_main/_run_engine/_regions_raster`；`random_job.py::run_generation`；`montage_supply.py::request_planes/_plane_key`；`core/preseg_run.py::copy_reused/selectable`。
- **不含**：模型、HALO、mask ownership、随机采样算法修改。
- **审批**：P10、I3。
- **风险及回退**：复用跨区错误及 montage LUT 混用。撤回任务分组和记录格式，保留 B9。
- **测试/真机**：不同 ROI 同名通道、不同校正和窗口，Random、Stop、stale、Use、montage 实际像素及轮廓。

### 第四阶段　Step2

#### B11　多 ROI 输入、网格、跳过和进度

- **目标与可见变化**：Step2 ROI 块、多个输入同屏、各区有效范围、独立网格、skip 和进度。
- **白名单**：原 B11；补 S2 `set_region_inputs/_load_zarr_info/_forget_overview/_overview_tile/_tile_index_at/tile_at_clamped/_box_begin/_box_move/_box_finish/_commit_pending/_set_tiles/_on_tile_skipped/_apply_run_progress/_shows_run_grid/_run_input_shapes/_largest_tile_px`；`ui/step2_viewer.py::press/click/drag`；SMW `_skip_tile/_segment_one_zarr/run` 中的进度事件。
- **不含**：解除 Regions 拒绝、改变 tile scheduler 或分割算子。
- **审批**：P11。
- **风险及回退**：坐标错位、异步进度串区。静态和缩放路径同步回退。
- **测试/真机**：不同 origin、尺寸和网格；静态概览 fallback；Shift 批量、含组织跳过确认、运行网格切换、旧工作区迟到事件。

#### B12　多 ROI + Regions 正式联合分割

- **目标与可见变化**：解除现有多 ROI + Regions 拒绝，同次运行可包含 cores、普通组织和排除区。
- **白名单**：原 B12；补 S2 `_confirm_fusion_settings_match/_input_fusion_settings_hash/_stardist_safe_grid/_run_input_shapes/_largest_tile_px/_run`；SMW `_segment_one_zarr/_label_store/_write_run_segmentation_config/_build_step2_tiles`；RA `save_snapshot/load_snapshot/is_current`。限定输入、快照、预检查、记录关联。
- **不含**：科学算子、分割模型、核匹配、合并算法、独立联合 scheduler。
- **审批**：P12、I4。
- **风险及回退**：最高科学风险。全部区预检查完成后才启动，逐区复用 `_make_scheduler`；回退时同步恢复多区拒绝门。
- **测试/真机**：有 map、无 map、无芯、无 eligible、仅排除区、跨界已确认芯、不同网格及 Hidden。逐区比较标签、细胞归属、有效范围和排除信息。验证 Recovery、HALO、StarDist、参数来源确认和 Stop。

### 第五阶段　结果与量化

#### B13　Step3 分组、比较和逐 ROI Use

- **目标与可见变化**：Step3 ROI 块、结果按区分组、独立显式 Use、多 mask 同屏，按各自 Use 展示芯和排除区。
- **白名单**：原 B13；补 MW `_step3_mask_context/_step3_resolved/_step3_load_run/_step3_clear_masks/_rm_step2_from_viewed`；`ui/step1_display_types.py::LabelLayer`；`ui/step3_label_binding.py::set_slots/_push`；`ui/step3_core_labels.py::set_slots/_hand_over/_l1_slots`；`ui/step1_core_labels.py::set_labels/_send_labels`；`ui/step1_gpu_layer.py::_finalize/_compose_labels`；RS `py/labels.rs::LayerIn/set`、`label_store.rs::Layer`、`viewer/labels.rs::Style/set_label_slots/push_labels`、`py/viewer.rs::set_label_slots`。
- **不含**：mask 科学计算、自动 Use、跨 workspace 正式继承、物理拆分历史 run。
- **审批**：P13。
- **风险及回退**：误选、错叠、整 run 删除波及其他区。保留同切片跨 workspace 只读比较能力，涉及不可管理 ROI 的删除拒绝。回退选择及显示扩展，不删除历史。
- **测试/真机**：R1 Use A、R2 Use D；新结果完成不替换选择；Hide/Show、重开、删除、跨 workspace；核对 Cells、Nuclei、芯编号和排除区逐像素对齐。

#### B14　Step4 清单与联合量化

- **目标与可见变化**：只读 ROI 清单、逐区来源摘要、状态及缺失提示，一次启动、分别输出。
- **白名单**：原 B14；补 S4 `__init__/scope/draft/apply_draft/_update_scope/_on_run_finished/_on_run_error/_freeze/_open_pending_run`；`workers/feature_extract_worker.py::+validate_extraction`，仅提取 `run_extraction` 已有预检查。
- **不含**：量化公式、合并 h5ad、恢复 Batch、运行队列和新上游依赖模型。
- **审批**：P14、I5。
- **风险及回退**：缺 Use 被自动补齐、混合结果导致指标不一致。整批预检查，`_pending_run` 承接完整清单，回退到单任务调用，保留完成结果。
- **测试/真机**：缺任一区 Use 时零输出；不同 segment run 联合量化；核对 h5ad、CSV、provenance、QC、空间坐标；混合结果、取消、失败和运行中界面锁定。

#### B15　Navigator 逐区校正背景（建议推迟）

- **目标与可见变化**：在已有三态轮廓基础上，缩略图也逐区使用对应校正和窗口。
- **白名单**：原 B15 的 MW `_tissue_snapshot/_saved_stage_port`、S0 `tissue_render_snapshot`、`ui/block01_display.py::TissuePreviewCoordinator._snapshot/tissue_array/_saved_corrected`、`viewer/tissue_grid.py::corrected_overview/to_tissue_grid`、`core/tissue_compose.py::compose`、`workers/tissue_compose_worker.py::_compose`。已移到 B1 的权限和轮廓不重复修改。
- **不含**：中键拖动、增加入口、新缓存、调度及 worker。
- **审批**：P15。
- **风险及回退**：低倍图错误拼接和性能下降。单独撤回背景扩展。
- **测试/真机**：缩略图与主图对应，定位、快速导航、切换通道及关闭释放。

---

## 五、需用户逐项批准的机制

以下为**技术实现审批清单**。产品规则保持已确认版本。

| 编号 | 新增或扩展项及必要性 | 可见影响 | 风险与回退 | 推荐 |
|---|---|---|---|---|
| P1 | `session.roi_view.active_region_ids`，支持多 Active 恢复 | 重开恢复三态 | 低，恢复 disabled-only | 批准 |
| P2 | ~~`core.owner_region_id`，记录跨界人工归属~~ | 用户 2026-12-20 改判：不需要归属字段和确认操作，跨界芯按 ROI 分部分析 | — | 取消 |
| P3 | `exclusion.owner_region_id`，隔离逐区排除 | 正确编辑和执行 | 中，撤回字段读取 | 批准 |
| P4 | 多区域显示快照、逐区 LUT、合成键及 Rust API | 真正同屏 | 高，逐后端回退 | 分段批准 |
| P5a | `correction_config.rois`、Step0 draft、逐区签名及 handoff | 独立校正和保存 | 高，隔离新版项目 | 批准 |
| P5b | 校正 zarr、coarse、display 使用 `region_id` 组名及对应身份校验 | 改名不丢产品 | 高，读写全链同步回退 | 批准 |
| P6 | 项目 schema 一次升级至 v2，拒绝旧格式 | v17 旧项目继续由 v17 使用 | 中，禁止混写，保留旧目录 | 批准 |
| P7a | manifest 内逻辑 `Ch`，复用现有缓存键 | 同通道多来源同屏 | 高，撤回逻辑来源映射 | 批准 |
| P7b | 现有 Python live source 注册容量有界扩展 | Step0 多种实时预览 | 高，恢复现有上限 | 先验证原型 |
| P7c | 既有来源身份、`saved_product` 缓存及 Python 合成键纳入区域身份 | 避免错区复用 | 高，撤回对应键扩展 | 批准最小范围 |
| P8a | 跨模块按区域验证几何及结果有效性 | 覆盖只影响相关区 | 高，恢复覆盖保护 | 批准 |
| P8b | 必要时扩展已有 ProductSwap 组属性交换和恢复 | 防止覆盖失败损坏 | 高，撤回扩展 | **暂不批准** |
| P9 | Fusion committed snapshot 新增逐区 mapping、components 及复用身份 | Generate 正确使用各区设置 | 中高，恢复旧格式 | 批准 |
| P10 | Preseg 任务及结果记录所属 ROI、来源和快照 | 多 Active 预分割 | 中，撤回任务格式 | 批准 |
| P11 | Step2 draft 逐区 grid、skip，进度信号增加 ROI | 各区独立编辑和进度 | 中，撤回输入扩展 | 批准 |
| P12 | `regions_snapshot_<region_id>.json` 和对应运行记录 | 多区 Regions 分割 | 高，恢复拒绝门 | 分段批准 |
| P13 | `ProjectState` 和 session 逐区显式 Use；逐层 mask 裁剪参数 | 独立选用及恢复 | 中高，撤回选择和显示扩展 | 批准 |
| P14 | `FeatureExtractWorker` 串行作业清单及部分完成保留 | 联合量化，分别输出 | 中，恢复单任务 | 批准 |
| P15 | Navigator 现有缩略图合成输入扩展 | 各区真实背景 | 中，撤回预览扩展 | 推迟 |
| D1 | 同步 UI_SURFACE_RULES 中已被最终规则覆盖的条款 | 无额外 UI | 低，撤回文档修改 | 批准 |

**P8b 特别说明**：目前 `swap_in()` 已支持 `(group, channel)`，但组属性更新发生在 `_move()` 之前。不能仅凭现有 journal 存在就认定全部覆盖失败场景已经受到保护。先验证普通公开失败路径，再决定是否申请扩围。

### 明确不申请

- 新 ROI registry、authority、token、capability。
- 新全局状态机、事件总线或永久 UUID。
- 每 ROI 一份 Regions 文档或 ViewerCore。
- 新增独立缓存、GPU scheduler、联合分割调度器。
- 新事务 journal、历史产品不可变版本系统。
- Step1.5、隐藏 Batch 的多 ROI 重构。
- 跨工作区自动匹配和继承正式结果。

---

## 六、仍需裁定的实施细节与分歧

这些项目涉及尚未明确的实现选择，均不重新讨论已确认的产品规则。

| 项目 | 推荐定稿 |
|---|---|
| 旧项目兼容 | v18 使用新 schema，旧项目不迁移、不打开、不写入。开发期风险最低。 |
| zarr 组名 | 使用 `region_id`，名称仅作显示和历史记录。 |
| Step0 实时预览 | 优先 Rust 原生多来源，复用现有 Python 实时校正源；有界扩展先做实测。 |
| 后端范围 | Rust + CPU 先验证，Python GPU 独立补齐。 |
| I1：多 Active 的 Apply to 来源 | 最近一次加入且仍 Active 的 ROI；确认框明确列出来源、目标和复制内容。 |
| I2：多 Active 的 Save dot | 任一区未保存为黄；无黄且存在已保存调整为绿；全部未调整为空心。无 Active 保留最后状态，核通道保留 ★。 |
| I3：Random Patch | 总数在 Active ROI 间轮转分配，继续调用原采样算法，无法满足时提示实际数量。 |
| I4：多区 Recovery | 首版仅在能够明确证明恢复文件与逐区输入及网格匹配时允许；单目录无法确定归属时拒绝联合 Recovery。 |
| I5：Step4 混合结果 | 所选指标和主表征必须对所有 Visible ROI 兼容，否则整批拒绝并指出原因。禁止静默裁剪指标。 |
| Step4 部分完成 | 中途停止或失败时保留已完整发布的 ROI，清理当前未完成输出，不启动后续 ROI。 |
| Navigator | 先完成三态轮廓和定位，推荐使用整片 raw 定位背景；P15 待真机证据再决定。 |
| ROI 外背景按钮 | 按最终规则保留，名称和位置仍依样图确认。 |

**Astra 与 Neon 已无核心架构分歧。** 尚存的技术选择主要是 Step0 多实时来源的实现成本、Python GPU 完成时点，以及 Navigator 背景是否值得单独实施。

---

## 七、测试与最终验收

### 自动测试白名单

继承原稿 §7.2 的 B1–B15 独立测试文件，另增加：

- `tests/test_v18_project_schema.py`
- `tests/test_v18_patch_scope.py`

每个文件仅允许对应块的公开操作测试及必要合成夹具。已有测试只运行；直接断言旧规则的测试，需要另列具体函数申请修改。

### 固定合成验收项目

| ROI | 内容 |
|---|---|
| R1 | Active，TopHat，已编号芯 |
| R2 | Active，cuCIM，独立窗口和排除区 |
| R3 | Shown，Original，普通组织 |
| R4 | Hidden，有候选芯、Patch 和历史结果 |
| R5 | 凹多边形，与 R1 共边 |
| R6 | 与 R2 存在跨界芯 |
| R7–R10 | 菜单溢出、多来源与性能压力 |

### 四个重点验收节点

| 节点 | 必须取得的证据 |
|---|---|
| B4 / B7 显示 | 实际屏幕和逐区像素对照，证明来源、窗口、裁剪正确 |
| B6 / B8 保存 | 修改一区后其他区产品、人工确认、结果和 Use 保持有效，失败后原项目可用 |
| B9 / B12 科学计算 | 联合运行与各 ROI 独立基线的融合像素、标签、归属、排除信息一致 |
| B13 / B14 执行边界 | 缺 Use 不产生输出，各区量化结果、来源、QC、坐标与独立运行一致 |

最终必须在 **Ubuntu RTX 4090** 上完成 Step0 → Step0.5 → Step1 → Step2 → Step3 → Step4 全流程，包括切 Step、切存档、重开、快速平移缩放、取消、停止及关闭释放。

实际像素出现、响应速度、通道加载顺序和显存峰值与 `52c0e67` 对照。没有真机数据前，不承诺帧率或性能提升比例。

---

## 八、最终建议

首批实施只启动：

> **B0 基线与格式隔离 → B1 三态和 Navigator 权限 → B4 原始同屏 → B2 全区 Find → B3 Regions 编辑 → B3P Patch 归属。**

在这个阶段先验证用户最直接的目标——**进入 Step0.5 后能够同时看见多个 ROI，执行一次 Find，查看所有 ROI 的候选，并按照 Active 范围完成编辑和人工归属。**

随后再启动逐 ROI 校正、正式 Generate、分割和量化。各块独立审批、独立提交、独立验收；存在格式依赖的块按依赖逆序回退。

**本轮只读定稿完成。** 未修改任何文件，未切换分支、合并、提交或 push，未运行测试或启动 GUI。结束时仍为 `v17 @ 52c0e67`，工作区干净。所有新增机制及实施块均待用户批准。

---

# 附录 A　多 ROI 产品规则（用户已确认）


来源：Astra 和 Neon 讨论两轮（p3_final、q3_final），再加上用户在 2026-12-19 和 12-20 的逐条裁定。
本文件只规定**用户看到什么、做什么、数据归哪个 ROI**，不涉及技术实现。界面上的文字仍然用英文。

## 一、总规则
1. **一个工作区就是一份独立存档。** 同一张切片可以建多个存档，存档之间互不影响。
2. **一个存档里可以有多个 ROI。** ROI 之间可以相邻、共边，但面积不能重叠。没有 ROI 时按整张切片分析。
3. **ROI 的创建、改名、改形状、删除都只在 Step0 做。**
4. **每个 ROI 有三种状态：Active（激活）、Shown（仅展示）、Hidden（隐藏）。** 看得见的 ROI（Active 和 Shown）一起参加正式运行。
5. **每个 ROI 各自保存一套：** 校正（TopHat/cuCIM 的方法、参数、每个通道的选择）、Intensity、Patch、组织芯、排除区、人工确认、分析结果。
6. **整个存档共用：** 通道名称和颜色、TMA map、融合通道和权重、分割方法和参数、量化指标。
7. **主图不画 ROI 框。** ROI 的状态通过 ROI 块和 Tissue Navigator 表现。
8. **修改 ROI 范围时保护已有结果。** 默认另存为新存档；也可以选择覆盖，覆盖时只有受影响的 ROI 的结果作废。

## 二、三种状态
| 状态 | 主图显示 | 可以调整 | 参加 Generate、分割、量化 | 参加 Find cores |
|---|:-:|:-:|:-:|:-:|
| **Active** | ✓ | ✓ | ✓ | ✓ |
| **Shown**（默认，冻结） | ✓ | ✗ | ✓ | ✓ |
| **Hidden** | ✗ | ✗ | ✗ | ✓ |

- 所有 ROI **默认是 Shown**。
- 可以**同时有多个 Active**，也可以一个 Active 都没有。
- Shown 区域按它自己的校正和 Intensity 正常显示，**不变暗**。
- Find cores 作用于**全部 ROI，包括 Hidden 的**，不区分 TMA 区域和普通组织。普通组织里不需要的组织芯 mask，由用户自己删除。
- 没有 TMA 和普通组织的“类型”概念。

## 三、操作
| 操作 | 结果 |
|---|---|
| 左键单击 Shown 块 | 只激活这一个 ROI，其他 Active 的 ROI 回到 Shown |
| 左键单击唯一的 Active 块 | 退出激活，回到 Shown |
| Shift + 单击 | 把这个 ROI 加入激活组；如果它已在激活组里，就移出 |
| 左键单击 Hidden 块 | 不起作用 |
| 右键 → `Hide` | 隐藏：看不见，也不参加运行，数据保留 |
| 右键 → `Show` | 恢复为 Shown |
| 双击 | 激活这个 ROI，并把它居中、完整显示 |
| `ROI ▾` 菜单 | 保留，列出全部 ROI 和各自状态；ROI 超过 7 个时，在这里操作排不下的块 |
| 全部隐藏 | 禁止运行，提示 `All ROIs are hidden`，**不会**自动退回整张切片模式 |
| 点了冻结区域里的组织芯或 Patch | 先把它所在的 ROI 切成 Active 并选中它，这一下不改任何数据 |

- 切换状态时不会自动保存、不会自动运行，也不会丢掉草稿。
- 切换 Step 时，ROI 状态和当前观察位置保持不变。重新打开存档时，恢复上次的状态。
- 单击激活时，如果目标 ROI 的中心已经在视野里，画面不动；否则平移过去，倍率不变。

## 四、多个 ROI 同时激活时
- 调 Intensity 或校正参数时，**所有 Active 的 ROI 一起改成同一个值**。如果它们原来的值不同，控件显示“不同值”，用户一动就统一成新值。
- **Auto 和直方图**：把所有 Active ROI 的组织合在一起计算，得出一个值，然后写给每一个 Active ROI。
- 新建 Patch 或画排除区时，归属到画的位置所在的那个 Active ROI；画在不是 Active 的区域，不生效。
- 编号、Run/QC、删除 mask：可以在任意一个 Active ROI 里操作。

## 五、Apply to（保留）
- 把 **Intensity** 和**校正**分开复制：来源是当前的 Active，目标由用户勾选，执行前要确认。
- 可以复制给 Shown 和 Hidden 的 ROI，这是冻结规则唯一的例外（用户 2026-12-20 裁定）。
- 复制以后变成待保存的修改，不会自动替换正式结果。

## 六、新 ROI 的初始值
- 校正：继承整张切片已保存的校正，没有的话就用 Original。
- Intensity：用整张切片的初始窗口；Reset 也回到这个窗口。

## 七、每个 Step
| Step | 有没有 ROI 块 | 用户看到什么 | Active 的 ROI 负责 | 全部看得见的 ROI 一起做 |
|---|---|---|---|---|
| Step0 | 有 | 整张切片；隐藏的区域留空；ROI 以外的组织按整张切片的默认条件显示 | 改形状、校正、Intensity、Patch | 确定分析范围 |
| Step0.5 | 有（位置和 Step0 相同） | 看得见的 ROI 的图像、组织芯、编号、排除区；ROI 以外默认不显示 | 编号、Run/QC、排除区、删除 mask | Find cores 作用于全部 ROI，包括隐藏的 |
| Step1 | 有 | 各 ROI 按自己的 Overlay 或 Fusion 显示；ROI 以外默认不显示 | Intensity、Patch、预分割 | Generate，每个 ROI 用自己的校正和 Intensity |
| Step2 | 有 | 各 ROI 的输入、有效范围和进度 | 网格、跳过的瓦片 | 正式分割，有 cores 时也能多个 ROI 一起分割 |
| Step3 | 有 | 结果按 ROI 分组 | Use、结果管理 | 同屏比较 |
| Step4 | 没有，用只读清单 | 每个 ROI 的通道校正摘要、选用的结果、状态 | — | 一起量化，每个 ROI 分别输出 |

- Step0.5、1、2、3：ROI 以外的组织**默认不显示**，另设一个开关按钮，打开后显示为定位背景（用户 2026-12-20 裁定；按钮位置和名称在样图阶段确定）。
- ROI 块的三种样式（Shown 用颜色填满；Active 加粗边框；Hidden 用虚线加删除线）已通过样图确认。
- 0 个或 1 个 ROI 时，ROI 块也显示；0 个 ROI 时显示 “Full slide”。
- ~~按钮上写明作用范围~~：用户 2026-12-20 裁定取消，任何按钮都不写作用范围。
- ~~跨界芯由人工确认归属~~：用户 2026-12-20 改判——跨界芯仍是一个芯，各 ROI 分析自己范围内的部分，表格只标 `Multi-ROI`，编号和 Run 照常。
- Step4 里缺少已选用的结果时，阻止量化，不会自动替你选。

## 八、改变了原有规则的地方（用户已认可）
- 单击当前 ROI 块，从“关闭”改为“退出激活”。
- 校正从整个存档共用一套，改为每个 ROI 各一套。
- Generate 从所有 ROI 共用一套 Intensity，改为每个 ROI 用自己的。
- Step2 解除“有 cores 时不能多个 ROI 一起分割”的限制。
- Step4 从一次只量化一个 Region，改为一起量化、分别输出。
- 删除 ROI 只能在 Step0 做。
- 重新打开存档时，恢复各 ROI 的状态。

## 下一步
1. 用真实界面渲染样图给用户确认：ROI 块的三种状态、Shift 多选、右键菜单，以及 Step0.5 多个 ROI 同屏显示。
2. 样图通过后，再讨论技术实现、拆分实施块和白名单（并入 v18）。

---

# 附录 B　逐块逐函数白名单（第 1 轮原稿 §7，叠加第一部分的增删项）


## 7.1 总体路线

| 阶段 | 块 | 主要交付 |
|---|---|---|
| 第一阶段 | B1–B3 | 三态、Step0.5 ROI 块、全 ROI Find、人工归属与多区编辑 |
| 第二阶段 | B4–B7 | 多 ROI 原始同屏、Intensity、逐区校正、校正同屏 |
| 第三阶段 | B8–B10 | 几何结果保护、Step1 Generate、预分割 |
| 第四阶段 | B11–B12 | Step2 多区显示、逐区 Regions 正式分割 |
| 第五阶段 | B13–B15 | Step3 Use、Step4 联合量化、Navigator 和全流程验收 |

建议每块独立提交，验收通过后再启动依赖块。

以下为第 1 轮拟议的**文件和函数白名单**。只允许修改列出的职责。名称前带 `+` 的是建议新增的局部函数，尚无实施授权。

为便于阅读，采用以下缩写。

| 缩写 | 文件 |
|---|---|
| MW | `ui/main_window.py` |
| S0 | `ui/step0/step0_page.py` |
| OP | `ui/step0/overview_panel.py` |
| SC | `ui/step0/search_ctrl.py` |
| S2 | `ui/step2_page.py` |
| S4 | `ui/step4_page.py` |
| RA | `core/regions/analysis.py` |
| RD | `core/regions/document.py` |
| SMW | `workers/segment_merge_worker.py` |
| VM | `ui/step1_viewer_mount.py` |
| VB | `ui/step1_viewer_binding.py` |
| RS | `native/fusion_viewer_core/src/` |

---

## 第一阶段：尽早交付 Step0.5 操作价值

### B1 — 三态 ROI 与 Step0.5 RoiStrip

**目标：** Step0、Step0.5、Step1 使用一致的 ROI 块交互及状态。

**文件和函数白名单**

| 文件 | 函数 |
|---|---|
| `ui/roi_strip.py` | `__init__`、`rebuild`、`_fit_buttons`、`+mousePressEvent`、`+mouseDoubleClickEvent`、`+contextMenuEvent` |
| MW | `__init__`、`_build_ui`、`_sync_step0_roi_blocks`、`_choose_step0_roi`、`_choose_roi`、`_toggle_roi`、`_set_edit_roi`、`_refresh_roi_strip`、`_refresh_roi_lock`、`_load_step0_roi_result`、`_on_step0_geometry_committed`、`_regions_context`、`_apply_navigator_policy_for_step`、`+_active_rois`、`+_save_roi_view` |
| `ui/regions/page.py` | `_build`、`set_context`、`+refresh_roi_scope` |
| `ui/regions/mount.py` | `show_box`、`jump_to_point` |
| S0 | `_assemble_frame`、`set_intensity_roi`、`apply_navigator_policy` |

**允许的可见变化**

- 三态样式、Shift 多选、右键 Hide / Show、双击定位。
- Step0.5 出现 ROI 块。
- 零 ROI 显示 Full slide。
- 状态跨 Step 保持、重新打开恢复。
- 取消 Step1 删除 ROI 的权限。
- 全隐藏提示 `All ROIs are hidden`（范围按钮文字已由用户取消）。

**不包含**：Find 写入、Viewer 多来源读取、校正配置格式、科学计算。

**单独批准**：P1 Active 字段及三态交互。

**风险与验收**

- 离屏验证 0、1、3、8 个 ROI，键鼠操作、重启恢复、无 Active 与全 Hidden 的区别。
- 真机验证七个块的布局、单击不跳倍率、双击完整居中、切 Step 不重置观察位置。

**回退**：撤回本块 UI 和 session 扩展，保留既有 disabled 字段。

本块完成后可验收选择操作，同屏像素仍待 B4/B7。

---

### B2 — 全 ROI Find 与跨界芯归属

**依赖：** B1。

**目标：** 一次 Find 覆盖当前 workspace 的全部 ROI，保护现有人工标注。

**文件和函数白名单**

| 文件 | 函数 |
|---|---|
| RD | `append_candidates`、`new_core`、`core_of_object`、`+intersecting_regions`、`+confirm_region_owner` |
| `ui/regions/cores_actions.py` | `find_cores`、`_detect_done`、`piece_menu`、`row_menu`、`confirm_numbering`、`bind_single`、`run_toggled`、`runs_set` |
| `ui/regions/cores_panel.py` | `valid_parent`、`refresh`、`draw_parts`、`numbering_allowed`、`in_scope` |
| `core/regions/lock.py` | `open_issues`、`save` |
| `core/regions/numbering.py` | `plan_binding`、`apply_binding`、`confirm_number` |
| RA | `analysis_mode`、`select_cores`、`select_cores_without_map`、`build_snapshot`，仅限归属和未确认过滤 |
| MW | `_regions_context`、`_step1_core_parent` |

**允许的可见变化**

- Find 覆盖全部 ROI，包括 Hidden。
- 各区域的候选可以通过 ROI 块查看。
- 跨界对象显示待确认，并提供归属确认操作。
- 未确认对象不能编号或运行。

**不包含**：检测算法修改、逐 ROI 重跑检测、拆分 Regions 文档、解除 Step2 多区运行拒绝。

**单独批准**：P2 组织芯归属字段和确认操作。

**风险与验收**

- 离屏覆盖跨界、相邻、凹多边形、空隙、重复 Find、原有编号和 QC、隐藏区域、无 map、Undo / Redo。
- 真机执行一次 Find，逐区核对实际芯数、位置、重复检测行为和已有标注。

**回退**：恢复单 parent 追加路径。含新归属字段的合成工作区不交由旧版本继续写入。

---

### B3 — Regions 多 Active 编辑与 Patch 归属

**依赖：** B1、B2。

**文件和函数白名单**

| 文件 | 函数 |
|---|---|
| `ui/regions/page.py` | `set_context`、`edit`、`commit_transform`、`numbering_objects`、`refresh`、`refresh_view`、`_sync_enabled` |
| `ui/regions/cores_panel.py` | `_scope_probe`、`in_scope`、`_set_table_rows`、`refresh`、`draw_parts`、`numbering_sequence`、`current_plan` |
| `ui/regions/cores_actions.py` | `edit_cell`、`edit_sample`、`row_clicked`、`row_menu`、`run_toggled`、`runs_set`、`confirm_numbering`、`bind_single` |
| `ui/regions/exclusions_panel.py` | `refresh`、`draw_items`、`_row_clicked`、`_fields_edited`、`_reason_edited`、`menu` |
| `ui/regions/tools.py` | `shapes`、`editable_shape`、`click_stack`、`press`、`click`、`_finish`、`context` |
| `ui/regions/shapes.py` | `finish_shape`、`select`、`select_many`、`_delete_selected`、`merge_selected`、`mask_operation`、`exclusion_to_core` |
| `ui/regions/versions.py` | `prepare_for_next_step`、`_save` |
| RD | `add_exclusion`、`set_polygon`、`merge_exclusions`、`subtract_exclusions`、`pieces_to_exclusions`、`exclusions_to_cores` |
| OP | `_find_roi_for_patch`、`_add_patch`、`add_patch_rect`、`add_patch_rects`、`_commit_patch_geometry`、`eventFilter` |
| S0 | `_patch_roi_index`、`_select_patch`、`_delete_selected_patches`、`rename_patch` |
| MW | `_step0_patch_choose_roi`、`_select_step1_patch_choice`、`_select_regions_patch`、`_select_step3_patch`、`_filter_patches_to_roi` |

**允许的可见变化**

- 多 Active 编辑、冻结对象首次点击激活。
- 跨区保护覆盖表格和画布。
- 切换 ROI 不丢 Regions 草稿和 Undo 历史。
- 新 Patch 和排除区按实际绘制位置归属。

**不包含**：重构 DraftHolder、新建权限系统、改变核心检测和几何计算算法。

**单独批准**：P3 排除区归属字段。

**风险与验收**

- 离屏逐项验证 Shown 最初点击不会同时编辑，Hidden 不能命中，批量操作不影响冻结对象，Undo 保留，编号不抢占其他区域。
- 真机连续进行框选、Line、编号、Run、删除、拖动、切区，检查实际选中和确认行为。

**回退**：撤回本块范围判断和相关 UI，保留 B2 的候选归属记录。

---

## 第二阶段：多 ROI 真正同屏

### B4 — 原始通道多 ROI 同屏

**依赖：** B1。可以与 B2、B3 的工作顺序独立安排，但应单独验收。

建议拆成四个小提交，避免一次跨越所有后端。

| 子块 | 文件及函数白名单 |
|---|---|
| B4a 公共显示输入 | VB `open/source_moved/_source_moved/roi_bbox`；VM `_spec/_gpu_display_snapshot/_gpu_viewport_snapshot/_gpu_roi_world_rect/_gpu_roi_polygon`；`ui/step1_display_types.py` 的 `DisplaySnapshot/ViewportSnapshot`；`ui/step1_viewer_host.py` 的 `open/refresh_status` |
| B4b CPU | `viewer/step1_source.py` 的 `clip_to_roi/read_tile`；`viewer/step1_compose.py` 的 `compose/composition_key`；`ui/step1_compose_coordinator.py` 的 `_snapshot/_composition_key/_compose_in_worker`；`ui/step1_composed_layer.py` 的 `on_tile_composed` |
| B4c Python GPU | `ui/step1_gpu_layer.py` 的 `_compose/_render_vt/_render_overlay/_render_fusion/_finalize/_write_polygon_stencil`；`ui/step1_gpu_binding.py` 的 `_build_display_snapshot/refresh_display` |
| B4d Rust | `ui/step1_core_binding.py` 的 `_rows/_apply_polygon/refresh_display/build`；`RS/py/viewer.rs` 的 `set_display/set_polygon`；`RS/viewer.rs` 的 `ViewerCore/set_display`；`RS/frame/compose.rs` 的 `ComposeKey/draw`；`RS/render.rs` 的 `Clip/compose`；`RS/render/finalize.rs` 的 `finalize`；`RS/stencil.rs` 的 `write_polygon/restore` |

UI 接入另外限定在 MW `_build_ui/_build_step3_page`、`ui/regions/page.py::_build`、`ui/regions/mount.py::follow/sync`。

**允许的可见变化**

- 原始通道多个 ROI 同屏。
- 分区 LUT。
- Hidden 留空。
- 已确认的 ROI 外背景开关。
- Step0.5、Step1、Step3 对应显示。

**不包含**：校正多来源、科学算子、额外缓存、线程、预取及调度。

**单独批准**：P4 多区域显示参数、GPU 分区绘制、Rust 接口及必要的既有合成键扩展。

**风险与验收**

- 离屏同一张合成切片使用不同 ROI 的极端窗口、斜边、共享边界、低倍粗层，比较三路径输出。
- 真机分别运行 Rust、Python GPU 和 CPU，观察真实屏幕、缩放拖动、背景开启、状态切换及首帧速度。

**回退**：按后端分别撤回；公共输入最后撤回。不保留永久性的双架构维护分支。

---

### B5 — 多 Active Intensity

**依赖：** B1、B4。

| 文件 | 函数白名单 |
|---|---|
| S0 | `set_intensity_roi`、`_roi_intensity_samples`、`_workbench_pixels`、`_workbench_pixels_async`、`_snapshot_roi_windows`、`write_display_window`、`_adopt_workbench_window`、`_on_display_auto`、`_reset_intensity_window`、`_apply_windows_to_rois`、`_choose_apply_windows_rois`、`_channel_save_state`、`_restore_workspace_windows` |
| `ui/widgets/channel_workbench.py` | `_load_params_into_controls`、`_collect_params_from_controls`、`_on_histogram_window`、`_on_auto`、`_on_reset` |
| `ui/step0/window_tables.py` | `put`、`window_of`，仅在现有接口不足时 |
| MW | `_display_mapping`、`_display_window_for`、`_set_intensity_editing_enabled` |

**允许的可见变化**：Mixed、统一改值、合并直方图和 Auto、逐区 Reset、Intensity Apply to。

**不包含**：Viewer 读取、scheduler、校正、Generate。

**新增机制**：无新持久化字段，不增加窗口表。

**风险与验收**

- 离屏验证合并样本与直接计算一致，单字段修改不覆盖其他字段，Apply 到 Hidden 只改草稿，重开恢复。
- 真机拖动窗口，确认多个 Active 同时变化，Shown 不跟动，画面没有不必要的重新加载。

**回退**：恢复单区编辑接口，逐 ROI 存储格式保持可用。

---

### B6 — 每 ROI 校正与增量保存

**依赖：** B1、B5。

建议内部再拆为配置读写、控件绑定、worker 保存三个提交。

| 文件 | 函数白名单 |
|---|---|
| S0 | `_build_config`、`_apply_correction_config_to_ui`、`_effective_correction_params`、`_channel_final_decision`、`_set_channel_decision`、`_on_channel_method_changed`、`_on_method_menu_saved`、`_on_dec_param_changed`、`_apply_current_channel_decision`、`_update_decision_ui`、`_channel_save_state`、`_restore_workspace`、`rm_save_draft`、`_save_and_continue`、`_start_wsi_correction`、`_on_wsi_finished`、`_rm_publish_correct_run`、`_handoff_spec`、`_handoff_payload`、`+_apply_correction_to_rois` |
| SC | `read_corrected_zarr_state`、`WsiCorrectionWorker.__init__`、`WsiCorrectionWorker.run` |
| `ui/step0/step0_dock_adapter.py` | `_compute_state`、`_on_correction_method_changed`、`rebuild` |
| `core/step0_handoff.py` | `clean_correction_config`、`write_handoff`、`ensure_empty_corrected_zarr` |
| MW | `_load_step0_roi_result` |
| `core/project_identity.py` | `PROJECT_SCHEMA_VERSION`、`check_project_schema` |
| `utils/roi_project.py` | `ensure_project_manifest` |
| S0 版本检查 | `_rm_old_project_refused`、`_open_existing_workspace` |

**允许的可见变化**

- 校正 UI 跟随 Active。
- Mixed 和统一编辑。
- Correction Apply to。
- 各 ROI 独立保存和恢复。
- 旧项目格式拒绝。

**不包含**：修改 TopHat/cuCIM 算法、另建工作区产品目录、新 journal。

**单独批准**：P5、P6，校正配置和存档版本升级。

**风险与验收**

- 离屏 R1 TopHat、R2 cuCIM、R3 Original，同一通道分别与单区基线比较。
- 修改一个 ROI 的一个通道，检查其余数组和产品身份保持不变。
- 验证取消、一次保存失败、重新打开。
- 真机测量增量 Save 时间、GPU 占用和实际显示。

**回退**：回退实现并继续保留 v18 新格式项目，禁止旧程序写入新格式数据。开发验证使用独立合成目录。

---

### B7 — 校正通道同屏与 Step0 实时预览

**依赖：** B4、B6。

| 文件 | 函数白名单 |
|---|---|
| `viewer/step1_source.py` | `Step1SourceTable.__init__/identity_token/source_of/region/coarse_plane/read_tile` |
| `ui/step1_viewer_host.py` | `Step1TileProvider.source_identity/native_source_identity/read_tile/read_tile_native/read_region` |
| VB | `decisions/roi_name/open/source_moved` |
| VM | `_gpu_source/_gpu_display_snapshot/_gpu_source_changed/sync_source` |
| `ui/step1_core_adapter.py` | `build_corrected_manifest` |
| `ui/step1_core_binding.py` | `build/_drawable/_rows` |
| `RS/corrected.rs` | `Step1Sources/of/missing/corrected` |
| `RS/py/corrected.rs` | `parse/source` |
| `RS/step1_tile.rs` | `read/raw_tile/plane_tile/corrected_tile/corrected_u16_tile`，仅来源路由 |
| `RS/viewer/formats.rs` | `format_of` |
| `ui/step0/engine_mount.py` | `_saved/identity_for/_selection/_marker_target/_rows_for_display/_push_display` |
| `ui/step0/python_source.py` | `register/selection_of/_key` |
| `viewer/correction_plan.py` | `saved_product/_resolve` |
| `ui/step0/step0_explore_tab.py` | `show_source` |
| S0 | `_full_image_selection/_apply_full_image_display/_sync_full_image_to_channel/_compare_params_for` |
| `viewer/explore_view.py` | `_saved_for/correction_identity/_apply_display_mapping`，仅区域显示输入 |

**允许的可见变化**：不同 ROI 同时显示各自真实校正像素和 LUT，Step0 实时预览区分 Active、Shown、Hidden 与整片背景。

**不包含**：改算子、改 reduction 数值、改线程池、改预取和缓存分配策略。

**单独批准**：P7 多产品读取身份和现有缓存键扩展。

**风险与验收**

- 离屏验证同一瓦片跨越多个不同来源 ROI，raw 与 corrected 混合、缺失产品、粗细层切换、边界无泄漏。
- 真机检查十多个通道、多 ROI 低倍全景、快速拖动、修改 Intensity、切换校正方法、Save 后刷新。
- 若现有来源标识无法承载多产品，停止该子块，另报精确的 native 扩围。

**回退**：分别撤回 Step0 预览和下游多来源读取，禁止以 raw 冒充正式校正显示。

---

## 第三阶段：保存保护与 Step1 正式计算

### B8 — 几何变更与局部结果失效

**依赖：** B2、B6。

| 文件 | 函数白名单 |
|---|---|
| S0 | `_roi_context_signature`、`_ask_region_changed`、`_reconcile_roi_edit`、`_delete_rois_by_index`、`_rename_selected_roi`、`_save_and_continue`、`_rm_publish_correct_run` |
| OP | `_finish_roi`、`set_rois_and_patches`、`eventFilter`，只涉及 Step0 ROI 编辑和重叠检查 |
| `utils/workspace_session.py` | `rewrite_geometry`、`workspace_regions` |
| `core/step0_handoff.py` | `roi_geometries`、`roi_records_match`、`write_handoff` |
| MW | `_on_step0_handoff_invalidated`、`_load_step0_roi_result`、`_rm_region_key`、`_rm_bind_step2`、`_a8_follow_workspace` |
| RD | `+check_region_ownership`，仅重新判定失效归属 |
| `core/quant_sources.py` | `_corrected_group`、`resolve_quant_job`，仅区分改名和几何不匹配 |

**允许的可见变化**：Step0 独占 ROI 几何编辑、覆盖修改仅影响相关 ROI、保护未变 ROI 的结果。

**不包含**：物理删除历史运行、改写历史 Regions 快照、扩展事务 journal。

**单独批准**：覆盖保存涉及的跨模块有效性判断。若当前交换机制不足，再另报 P8。

**风险与验收**

- 合成 R1、R2、R3 完整项目，只修改 R2，核对 R1/R3 产品、结果和人工确认。
- 覆盖取消及失败时，原存档仍可打开并正确使用。
- 真机验证改名、改形状、删除、新建、Save as、Overwrite 和重新打开。

**回退**：恢复原有整范围有效性检查，保留所有历史文件。

---

### B9 — Step1 逐 ROI Save Fusion Settings 和 Generate

**依赖：** B6、B8。

| 文件 | 函数白名单 |
|---|---|
| MW | `_fusion_settings_draft`、`_fusion_settings_hash`、`_fusion_component_identity`、`_changed_fusion_components`、`_valid_committed_fusion_settings`、`_restore_fusion_settings`、`_commit_fusion_settings`、`_save`、`_expected_dapi_input_meta`、`_rm_fuse_reuse_key`、`_rm_regions`、`_rm_fuse_params`、`_rm_commit_fuse` |
| OP | `FullFusionWorker.__init__`、`_region_sources`、`_channel_norm`、`_build_fuse_job`、`_register_fused`、`run` |
| `core/fusion_domain.py` | `install_committed_snapshot`、`settings_hash`，仅在现有数据结构不能直接承载时 |
| `core/provenance.py` | `register_fused`，仅校正来源对应关系 |

**允许的可见变化**：Generate 对所有可见 ROI 使用各自正式校正和 Intensity，按钮显示范围。

**不包含**：算法公式、通道权重语义、Rust fusion kernel、预分割。

**单独批准**：P9 逐区 committed snapshot 和复用身份。

**风险与验收**

- 三 ROI 同通道不同 LUT，分别 Generate 与单区基线逐像素比较。
- 仅修改 R2 以后，不能错误命中旧的整批融合结果。
- 零 Active、有 Shown 可以运行。
- 运行中修改视图不改变已经冻结的输入。
- 真机核对最终 zarr、速度和取消行为。

**回退**：恢复原 Generate 与设置格式，保留已完成的 v18 测试产品。

---

### B10 — 多 Active Patch 预分割和 montage

**依赖：** B3、B7、B9。

| 文件 | 函数白名单 |
|---|---|
| MW | `_preseg_region`、`_preseg_source`、`_on_preseg_run`、`_preseg_regions`、`_preseg_reusable`、`_preseg_current`、`_preseg_selection_valid`、`_random_patch_cores`、`_on_random_patches_requested`、`_montage_patches`、`_montage_spec`、`_plan_montage_gpu`、`_submit_montage_gpu`、`_request_montage_images` |
| `ui/step1_presegmentation/run_job.py` | `open_loader`、`_main`、`_run_engine`、`_finish_ok`、`_regions_raster` |
| `core/preseg_run.py` | `pixel_identity`、`build_tasks`、`publish_result`、`reusable`、`is_stale` |
| `ui/step1_presegmentation/patches_panel.py` | `set_patches`、`_on_tile_toggled`、`_ask_delete_selected` |
| `ui/step1_presegmentation/montage_gpu.py` | `display_snapshot`、`plan_planes`、`source_descriptor` |
| `ui/step1_presegmentation/montage_supply.py` | `request`、`_read_plane`、`_compose` |

**允许的可见变化**：多个 Active 的已选 Patch 一次运行，montage 各自显示正确的 ROI 产品。

**不包含**：新 segmentation engine、改变 HALO、模型参数、mask ownership 算法。

**单独批准**：P10 预分割不同 ROI 的任务输入与结果记录。

**风险与验收**：合成跨区 Patch、不同校正、旧结果复用、Running 中切 Step、Stop、结果 Use、montage 实际像素。

**回退**：恢复单区预分割任务结构，不改动 B9 正式 Generate。

---

## 第四阶段：Step2

### B11 — Step2 多 ROI 输入、网格与进度显示

**依赖：** B4、B7、B9。

| 文件 | 函数白名单 |
|---|---|
| MW | `_rm_bind_step2`、`_rm_fuse_item`、`_rm_fill_step2_input`、`_enabled_step2_rois`、`_apply_owner_camera_to` |
| S2 | `_build_ui`、`_assemble_frame`、`set_rois`、`set_fuse_runs`、`_use_fuse_item`、`draft`、`apply_draft`、`_load_overview_from_zarr`、`_on_overview_ready`、`_draw_tile_grid`、`_tile_geometry`、`tile_at`、`_on_tile_clicked`、`_toggle_tiles`、`_refresh_skip_plan`、`skip_tiles_config`、`_begin_run_progress`、`_record_tile`、`_on_tile_done` |
| `ui/step2_viewer.py` | `input_key`、`compatible`、`frozen_polygon`、`dapi_spec`、`follow`、`refresh` |
| SMW | 仅 `tile_done`、`tile_skipped` 相关通知及 `run` 中的 ROI 身份传递 |

**允许的可见变化**：Step2 ROI 块、多区输入和有效范围、逐区网格、跳过瓦片、分区进度。

**不包含**：解除 Regions 多 ROI 拒绝、调整分割算子或 tile scheduler。

**单独批准**：P11 逐 ROI 网格和 skip draft。

**风险与验收**

- 离屏不同大小 ROI 使用不同网格，进度不串区。
- 验证隐藏一个已生成 ROI 后其余输入仍可用。
- 真机核对网格位置、点击、框选、Shift 批量操作和有组织瓦片确认。

**回退**：恢复单区预览，保留预先发布的 fuse 产品。

---

### B12 — Step2 多 ROI + Regions 正式分割

**依赖：** B2、B3、B9、B11。

建议内部按快照构建、worker、下游读取三个子块验收。

| 文件 | 函数白名单 |
|---|---|
| MW | `_step2_manual_regions`、`_step1_core_parent`、`_saved_core_items`、`_saved_exclusion_items` |
| RA | `analysis_mode`、`select_cores`、`select_cores_without_map`、`build_snapshot`、`identity` |
| S2 | `_run`、`_apply_cores_layout`、`_core_source_items`、`_core_states`、`_exclusion_items`、`_stardist_grid_ok_for_run`、`_check_preseg_contract` |
| SMW | `__init__`、`_regions_begin`、`_regions_run_meta`、`_requests_cores_run`、`_cores_run`、`_make_scheduler`、`_regions_for`、`_regions_write`、`_tile_skip_set`、`_record_step2_geometry`、`_write_run_metadata`、`_rm_publish_segment_run`、`run` |
| `core/provenance.py` | `register_segmentation_run` |
| `core/quant_sources.py` | `resolve_quant_job`，仅逐区快照引用 |
| `core/regions/quant_apply.py` | `load_regions`，仅对应关系校验 |

**允许的可见变化**

- 一个有 cores 的多 ROI workspace 可以联合正式分割。
- 不同 ROI 使用各自适用的 cores 或 grid 布局。
- 按实际 ROI 显示确认、错误和进度。

**不包含**：修改 Cellpose、Mesmer、StarDist、合并判定、核归属、排除算子或引入联合 scheduler。

**单独批准**：P12 每 ROI 的 snapshot 文件和正式运行记录。

**风险与验收**

必须设置专项合成案例。

| R1 | R2 | R3 | 验证 |
|---|---|---|---|
| TMA | 普通 ROI | Hidden | 只执行 R1、R2 |
| cores | 普通 ROI | 有 exclusions | 三种实际输入正确 |
| 有 Run | 无 Run | QC 排除 | 确认和拒绝范围正确 |
| 已确认跨界芯 | 相交但不拥有 | 无芯 | 芯不会重复运行 |
| 不同网格 | core units | 不同跳过配置 | 执行和进度不串区 |

每个 ROI 的标签、有效范围、细胞归属、排除信息与单区独立基线比较。

真机验证完成一整次多 ROI 正式分割、Stop、重新运行及结果加载。

**回退**：恢复多 ROI + Regions 拒绝门，同时撤回多区 worker 输入，避免新旧快照混用。

---

## 第五阶段：Step3、Step4 与闭环

### B13 — Step3 分组、结果比较与逐 ROI Use

**依赖：** B7、B8、B12。

| 文件 | 函数白名单 |
|---|---|
| `core/project_state.py` | `ProjectState.__init__`、`choose_segmentation_run`、`clear_segmentation_run`、`+selected_segmentation_runs` |
| MW | `_build_step3_page`、`_step3_refresh_masks`、`_step3_apply_masks`、`_step3_on_run_chosen`、`_step3_on_segmentation_done`、`_step3_core_items`、`_step3_exclusion_items`、`_step3_release_runs`、`_step3_row_statuses`、`_on_step2_complete`、`_a8_follow_workspace`、`_rm_release_paths`、`_rm_delete_run` |
| `core/step3_masks.py` | `entries`、`choose_entry`、`run_regions`、`resolve_masks` |
| `ui/step3_results_window.py` | `set_rows`、`set_active`、`set_row_status`、`ResultRow.set_in_use` |
| `ui/step1_gpu_layer.py` | `_compose_labels` |
| `RS/render/labels.rs` | `compose_labels` |
| `RS/frame/compose.rs` | `draw_labels` |
| `utils/run_store.py` | `session_pointers`、`repoint_session`、`validate_session`，仅逐区选择引用 |

**允许的可见变化**：Step3 ROI 块、按 ROI 分组、各区一个 Use、多区 mask 同屏、冻结结果管理保护。

**不包含**：改变 mask 计算、跨 workspace 正式结果继承、物理拆分历史 run。

**单独批准**：P13 `ProjectState` 扩展及逐区 Use 持久化。

**风险与验收**

- R1、R2 分别 Use 不同历史运行。
- 切换 Step、关闭、重新打开后恢复。
- 新分割完成不覆盖用户选择。
- 删除、失效、隐藏、恢复和跨工作区加载不会误选。
- 真机检查各区 Cells、Nuclei、core、编号、透明度及缩放后的实际对齐。

**回退**：恢复单结果选择和旧列表，不删除任何科研运行。

---

### B14 — Step4 只读清单与联合量化

**依赖：** B6、B12、B13。

| 文件 | 函数白名单 |
|---|---|
| MW | `_go_to_step4`、`_step4_choice`、`_rm_release_paths` |
| S4 | `_build_ui`、`set_run`、`_load_run`、`_resolve`、`_set_job`、`_apply_job_to_scope`、`_update_run_button`、`_run`、`_stop`、`_run_identity`、`_open_pending_run`、`_on_finished`、`_on_error`、`+set_roi_jobs` |
| `core/quant_sources.py` | `resolve_quant_job`、`_corrected_group`、`_corrected_decisions`、`_corrected_source` |
| `workers/feature_extract_worker.py` | `FeatureExtractWorker.__init__/run/stop`、`run_extraction` 的预检查提取部分、`default_output_dir` |
| `core/regions/quant_apply.py` | `load_regions`，仅逐区输入检查 |

**允许的可见变化**：只读多 ROI 清单、逐区校正摘要和结果、缺失提示、统一启动、逐区输出及进度。

**不包含**：修改量化公式、合并 h5ad、恢复隐藏 Batch、引入新的执行队列。

**单独批准**：P14 现有量化 worker 的串行多任务输入及部分完成保留策略。

**风险与验收**

- 任何 Visible 缺 Use 时，确认没有启动量化或产生输出。
- 用不同 Step2 run 的 R1/R2 进行一次联合量化。
- 对比逐区单独运行的 h5ad、CSV、provenance、QC 和空间信息。
- 覆盖仅核结果与细胞结果的指标兼容检查。
- 真机确认运行时界面冻结、停止、失败和输出文件。

**回退**：恢复单区量化界面，保留所有已完整发布的单区量化结果。

---

### B15 — Tissue Navigator 与全流程收口

**依赖：** B1–B14。

Navigator 的几何权限与状态基础已在 B1、B3 内完成。本块只完成背景产品同步和最终闭环。

| 文件 | 函数白名单 |
|---|---|
| MW | `_refresh_roi_outlines`、`_draw_roi_outline`、`_on_step1_tissue_navigate`、`_tissue_snapshot`、`_saved_stage_port`、`_apply_navigator_policy_for_step` |
| OP | `set_rois_and_patches`、`set_edit_policy`、`_on_overview_click` |
| S0 | `tissue_render_snapshot`、`_on_tissue_navigate`、`_apply_navigator_edit_policy` |
| `ui/block01_display.py` | `TissuePreviewCoordinator._snapshot`、`tissue_array`、`_saved_corrected` |
| `viewer/tissue_grid.py` | `corrected_overview`、`to_tissue_grid` |
| `core/tissue_compose.py` | `compose`，仅多区调用已有计算 |
| `workers/tissue_compose_worker.py` | `_compose`，仅数据结构传递 |

**允许的可见变化**：Navigator 各 ROI 状态正确、各区真实背景同步、导航和主图位置一致。

**不包含**：增加 Navigator 入口、修改中键拖动机制、建立新缓存或调度器、借验收重构其他模块。

**单独批准**：P15 Navigator 现有低分辨率合成输入扩展。

**风险与验收**

- 合成数据贯穿 Step0 至 Step4。
- 每个 Step 切换时状态、相机、参数、正式选择一致。
- 真机检查 Navigator 和主图各区的显示及快速导航。
- 检查关闭后现有 worker 和资源释放。

**回退**：单独撤回 Navigator 合成扩展，不影响正式计算产品。

---

## 7.2 测试文件白名单

建议每块使用独立的合成项目测试文件，按以下范围预先限定。

| 块 | 建议新增测试文件 |
|---|---|
| B1 | `tests/test_v18_roi_states.py` |
| B2 | `tests/test_v18_find_all_rois.py` |
| B3 | `tests/test_v18_regions_edit_scope.py` |
| B4 | `tests/test_v18_multiroi_raw_display.py` |
| B5 | `tests/test_v18_multi_active_intensity.py` |
| B6 | `tests/test_v18_roi_correction.py` |
| B7 | `tests/test_v18_multiroi_corrected_display.py` |
| B8 | `tests/test_v18_roi_geometry_results.py` |
| B9 | `tests/test_v18_generate_per_roi.py` |
| B10 | `tests/test_v18_preseg_per_roi.py` |
| B11 | `tests/test_v18_step2_roi_view.py` |
| B12 | `tests/test_v18_step2_regions.py` |
| B13 | `tests/test_v18_step3_roi_use.py` |
| B14 | `tests/test_v18_step4_multi_quant.py` |
| B15 | `tests/test_v18_roi_workflow.py` |

每个新增测试文件仅允许对应块的公开产品路径测试和必要合成夹具。

已有测试优先运行并保留。旧测试中直接断言旧产品规则的部分，需要在相应块实施前列明具体测试函数，获得修改授权，不能整批删掉旧测试或放宽无关断言。

重点保留已有回归覆盖：

- `test_ui_surface_contract.py`
- `test_step0_roi_no_overlap.py`
- `test_multiroi_corrected_source.py`
- `test_multiroi_identity.py`
- `test_multiroi_patches.py`
- `test_regions_roi_scope.py`
- `test_regions_roi_tma.py`
- `test_step0_save_keeps_settings.py`
- `test_step0_save_keeps_picture.py`
- `test_step1_gpu_roi_polygon_clip.py`
- `test_step2_inputs_follow_the_region.py`
- `test_v16_rm1_run_store.py`
- `test_v16_rm2_chain.py`

---

