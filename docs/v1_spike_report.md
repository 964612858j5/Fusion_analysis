# V1 第 3 轮：方案 B GL 原型与审查修复（2026-12-18）

## 结论：B 尚未验证可行；暂不推荐 V6 选 A 或 B

已编译两个独立 ViewerCore 会话共用 framebuffer 的原型，但本机未能创建 OpenGL 上下文，因此没有真实 GL readback、帧时间或显存实测。下列原型和脚本均未经过 GL 运行验证，不能视为方案 B 通过，也不能据此宣布单 ROI 像素回归通过。建议 V6 决策前先在 Ubuntu 图形会话执行本报告的检查；若 B 的画面和预算通过，优先评估 B 的较小改动面，否则再评估 A。

### 本轮实现与关键发现

- `frame.rs`、`frame/compose.rs`、`py/viewer.rs` 增加 `paint(..., keep_colour=False)` 原型参数，默认关闭仍调用原有整帧 blit；未更改产品 Python 调用。`render/output.rs` 在开启时对目标 framebuffer 清 stencil、按该会话 polygon 重建 stencil，并以现有 final-overlay 程序逐像素绘制本会话的缓存图；矩形同时使用 scissor。使用 polygon 时目标必须具有 stencil，否则返回错误；矩形裁剪无需 stencil 附件。顺序为后绘覆盖先绘，包含黑色像素。每次输出都重新绘制裁剪，避免缓存命中时整帧覆盖。
- 方案最初的假设有一处不成立：`finalize.rs` 清的是**各会话内部 final framebuffer**，后面 `render.blit` 才把整个内部图拷到目标 framebuffer。因此仅给 finalize 加 no-clear 无法实现 B，也可能污染本会话缓存；本原型改目标输出，未修改 finalize。当前实现尚未实测目标 stencil、GL 状态、标签以及渲染边界，不能用于产品。
- `scripts/spike_multiroi_viewer.py` 建立一个 QOpenGLWidget，两个 CoreGlSession/ViewerCore。它生成合成 OME-TIFF 和 float32 校正 Zarr（同名 `same`、`other` 通道，A 使用 raw、B 使用像素明显不同的校正来源；基线只构造 A），不读真实数据。脚本设置不同窗/权重和 polygon，包含相邻、bbox 相交而 polygon 分离、相交覆盖、换序、调窗、缩放平移和恢复检查。A 单独/组合及 B 单独/组合内部比较的目标容差为 RGBA8 每通道 0；几何测试排除边界 1–2 像素，边界本身仍需观察。脚本比较调窗前后 B 的累计 `reads`、`gpu_uploads` 和像素，检查 A 的像素变化、同显示参数来源对照及黑像素覆盖；报告各会话 `gpu_bytes()`、进程峰值 RSS，以及 paintGL 中含 `glFinish` 的稳态与连续调窗各 100 次 p50/p95/p99 和 capacity 标志。脚本本身尚未在有效 GL 上运行，实际可运行性也待验证。
- 上轮 CPU 实验和报告保留在下方；本轮没有改变其结果。

### 已验证和未完成项目

| 验收 | 结果 |
|---|---|
| Rust 回归 | 最终 `cargo test --offline`：113 通过、0 失败；其中包括上轮 CPU 实验。默认单 ROI GL 输出改动前后逐像素比较未完成。 |
| 实际 GL 双 ROI、同名来源、几何和显示集合 | 未完成。macOS 原生 Qt 的最小 `QOpenGLContext.create()` 在此执行环境退出码 139；offscreen 插件明确输出 `This plugin does not support createPlatformOpenGLContext!`，QOpenGLWidget 无 framebuffer。不能从 CPU 测试推断 GL 结果。 |
| 仅改 A、B 不读不上传 | 已写脚本断言，未运行到 GL。没有 B 的实测计数。 |
| 时间、内存、显存 | 没有 GL 实测数值。上轮 CPU 数值仅适用 CPU 微基准。两个会话各自管理独立 GPU store 和 CPU cache，相同 raw 也会重复缓存；`Render::target_bytes` 表明每个额外会话仅画布目标约 21 × 宽 × 高字节（256² 为 1,376,256 字节；1920×1080 为 43,545,600 字节），不含纹理块、page table、label、驱动开销。这是代码预算估算，非显存测量。 |
| 预算 | 当前 demo 的 raw 纹理预算是每会话 1536 MiB，两个会话理论上可能各自申请此预算，不能把它当整个画布共享预算；V6 需要协调分摊，并覆盖 `capacity_exceeded`、低显存和回退。脚本仅报告标志，未验证预算耗尽情形。 |
| 第 3 轮验证 | `cargo test --offline` 113/113；Qt 导入点测试 8/8；`py_compile` 通过。临时 Python 3.10 venv 加载本分支构建的扩展，并借用现有环境依赖的只读路径，`--prepare-only` 分别成功构造 1、2 个合成会话；未进入 GL。 |
| 构建隔离 | 独立临时 venv 中以 `cargo build --release --offline --features pyo3/extension-module` 构建 cdylib；macOS 另需 `RUSTFLAGS='-C link-arg=-Wl,-undefined,dynamic_lookup'`。仅复制至临时 venv 的 site-packages，确认导入的 `paint` 签名有默认关闭参数；没有向 `~/block01_testenv` 安装或替换任何东西。 |

### A / B 比较及 V6 工作量（仅估计）

B 复用各会话既有来源和缓存隔离、异步读取与单 ROI 合成，宿主需要按稳定顺序绘制及协调视图、生命期、错误和共享预算；每会话多一套全画布目标与资源，重复 raw 不共享，多个会话的调度和低显存表现未测。原型每次最终输出还要重新打 stencil，目标需 stencil 附件。若真实 GL 验证通过，正式接口可保留默认 `paint`，为多会话增加明确的目标保留/裁剪选项，并由宿主管理有序会话和总预算；粗估 5–10 工程日，再加 4–8 日测试及 Ubuntu 真机验收，不含 Step0/Regions/Step2 业务接入。

A 在一个 ViewerCore 内定义有序 `RegionDisplay {source, polygon, rows}`，可共享同 raw 的瓦片和画布目标，但来源身份要贯通 planner、异步读、CPU/GPU cache、page table，逐区域合成和失效规则也要重做；改动面和回归风险更大。此前估计 13–26 工程日，仍须实际验证。二者估计不包括业务和正式范围审批，也不是性能结论。

Step0 实时预览、Regions、Step2 DAPI 和 Python fallback 的评估沿用下方上轮报告：独立会话能否容纳 Python 动态来源、叠加次序及逐 ROI 的 Step2 来源均需各自验证；fallback 未实现多区域时应只显示当前 ROI 并明确能力不足。

### Ubuntu 图形会话检查

在 Ubuntu 桌面图形会话中使用 Python 3.10 的独立虚拟环境和本分支 wheel；安装仓库 `envs/ci/requirements-cpu.txt` 的完整依赖（包括 numpy 1.26.4、tifffile 2025.5.10、zarr 2.18.3、numcodecs 0.13.1、imagecodecs 2025.3.30、PySide6-Essentials 6.11.3、PyOpenGL 3.1.10）。需要能访问 PyPI 和 Rust 已缓存或可下载的依赖，不要改动 `~/block01_testenv`。先确认本分支、驱动与图形会话，然后：

```bash
cd /path/to/block01_wt_regions
python3.10 -m venv /tmp/block01-v1-venv
/tmp/block01-v1-venv/bin/python -m pip install -r envs/ci/requirements-cpu.txt 'maturin>=1,<2'
mkdir -p /tmp/block01-v1-wheels
cd native/fusion_viewer_core
PATH="$HOME/.cargo/bin:$PATH" /tmp/block01-v1-venv/bin/maturin build --release --locked -i /tmp/block01-v1-venv/bin/python --out /tmp/block01-v1-wheels
/tmp/block01-v1-venv/bin/python -m pip install --no-deps --force-reinstall /tmp/block01-v1-wheels/fusion_viewer_core-*.whl
/tmp/block01-v1-venv/bin/python -c 'import fusion_viewer_core as f, inspect; print(f.__file__); print(inspect.signature(f.ViewerCore.paint))'
cd ../..
/tmp/block01-v1-venv/bin/python scripts/spike_multiroi_viewer.py --prepare-only
/tmp/block01-v1-venv/bin/python scripts/spike_multiroi_viewer.py --baseline
/tmp/block01-v1-venv/bin/python scripts/spike_multiroi_viewer.py
```

输出的模块路径应在 `/tmp/block01-v1-venv`，签名应含 `keep_colour=False`；若目录已有旧 wheel，先选定唯一的本次构建 wheel 再安装。可用相同脚本和相同依赖在单独的原版构建环境运行 `--baseline` 保存 `single_A_sha256`，再与本分支 `--baseline` 对比；须同一机器、驱动、Qt、数据和 framebuffer 格式。记录单、双进程峰值 RSS（包含 Python/Qt 与合成数据，差额仅粗估）、GPU 字节、帧时间分位数及硬件/驱动。观察实际像素与交互，额外检查 polygon 边界、黑像素覆盖、快速连续切换及预算耗尽。脚本断言不替代人眼和 Ubuntu 验收。

---

# 第 1 轮 CPU 实验记录（历史，以下原型状态描述只适用于当时）

## 结论：尚不能判断 ViewerCore 可行性，V1 未完成

CPU 合成实验支持逐区域来源、窗和 polygon 的基本方案，但它没有接入 ViewerCore 的读取、规划、GPU 存储、GL 合成或 Python 接口，因此不能证明 ViewerCore 能同屏、GPU 不串区、交互流畅或显存可接受。也不能凭本实验给 V6 放行。当前结果是局部技术证据，不是完整原型或真机验收。

## 原型与边界

- `native/fusion_viewer_core/src/multiroi_spike_tests.rs`：仅编译于测试的 CPU 实验，`Region` 有 polygon 和多条 `Row`（来源、通道、Min/Max/Gamma、权重）；合成循环用项目已有 `fuse_kernel::fuse_all`、`fuse_window` 与 `cache::Cache`。合成通道像素为确定性生成的 TMA 状圆斑与纹理，不涉及科研数据。使用单个 128×128 合成瓦片，并非实际校正产品文件。
- 原有 `Cache` 键仍为 `(u16, TileAt)`；测试内把 `(source, channel)` 分配为不同 u16，原始来源相同且通道相同时共享。该映射只是实验局部数据结构，不是接入产品的来源身份方案。
- `src/lib.rs` 仅以 `cfg(test)` 加载实验。未改变 ViewerCore 或现有单 ROI 产品路径；也没有多 ROI GL 原型、独立演示脚本或 wheel。
- CPU 顺序：清空画布一次，按列表先后逐 ROI 绘制；后者覆盖重叠处（包括黑像素）。采样像素中心，polygon 使用偶奇规则；边界采用射线判断产生的半开归属。GPU stencil 边界规则及 GPU 对齐尚未验证。

## 必测结果

| 项目 | 实际结果及限制 |
|---|---|
| 1 不同窗/通道/权重 | CPU 实验通过：两个不相交 ROI 与各自单独 CPU 合成逐像素完全一致，u16 容差 0；未对照真实 Viewer 单 ROI GL 输出。 |
| 2 同名通道不同来源 | CPU 实验通过：来源 1、2 的同号通道分配不同缓存键，生成不同像素；未测试真实校正文件和 Viewer 的读取缓存。 |
| 3 同瓦片几何 | CPU 实验通过：紧邻、bbox 重叠而三角 polygon 分离、部分重叠均逐像素检查；重叠后绘覆盖先绘。未测试 GL stencil 或双线性采样边缘。 |
| 4 切换、缩放平移、重新显示 | CPU 实验通过：更换 ROI 列表与 world view 后恢复图像完全一致，缓存计数不变；同步模拟，不是 Viewer 异步读取、缩放采样和显示路径。 |
| 5 仅修改一个 ROI 的窗/权重 | CPU 实验通过：另一区域输出逐像素不变，合成数据生成计数不增加；这不是解码计数，GL 上传计数和实际交互帧时间均未测。 |
| 6 性能 | 下述仅 CPU 微基准；GPU 帧时间、显存和 Viewer 的实际内存增量未测，不能作为交互性能结论。 |
| 7 单 ROI | 原有 Rust 测试全部通过，产品渲染代码未修改；未做单 ROI GL 输出的基线图逐像素对比，因此不能证明实际输出未变。 |

### CPU 微基准

本机 Darwin arm64，release 优化，128×128 输出，单线程、热缓存，每种 100 次算术平均：单 ROI 0.1272 ms，双 ROI 0.1901 ms，增加 0.0629 ms（49.5%）。测试中的两个 ROI 各两个 u8 通道，第二来源独立，双 ROI 两个半幅区域；计时含逐 ROI 全瓦片 fuse 和 CPU polygon 采样，不含真实解码、I/O、GPU、事件循环或屏幕显示。仅一次运行，非分位数或性能验收。

测试缓存的像素字节单 ROI 32,768、双 ROI 65,536（+32,768，+100%）；画布 65,536 字节，两种相同；逐 ROI 循环临时 fused 数组 65,536 字节，不同时保留两份。数字不含源数据外的堆结构、查找表、分配器开销和进程内存，不能推算真实系统峰值；显存未测。

命令：`PATH="$HOME/.cargo/bin:$PATH" PYO3_PYTHON=/opt/homebrew/bin/python3.12 cargo test --offline`（113 通过）；`cargo test --release --offline multiroi_spike_tests::timings_and_memory -- --nocapture`（同样设置 PATH、PYO3_PYTHON）。系统默认 Python 3.9 不满足项目 abi3-py310，显式选用本机 Python 3.12。未安装或替换 `~/block01_testenv` 的 wheel。

## V6 候选接口与风险（待真正的 Viewer 原型验证）

建议 `set_regions([RegionDisplay { region_id, bounds, polygon, rows: [(source_id, channel_id, params)] }])`，保留单 ROI 适配入口；来源身份必须代表实际 raw 文件或校正产品版本及通道，不能只用名称或 ROI。相同 raw 使用同一身份。该身份必须贯通读取任务、CPU cache、planner/held、GPU store 和 page table，不能仅修改某一处缓存键；来源更新及异步旧结果的生命周期需随正式方案核实。显示参数独立于瓦片身份，修改窗和权重不应使其失效。

实际 GL 的 `render/finalize.rs` 每次区域裁剪前清空最终 framebuffer；直接循环现有 finalize 会抹掉先前区域。需要每帧只清一次颜色、每区域重置 stencil 和中间累积并带裁剪输出；确认黑色也覆盖、纹理筛选边界、混合及标签组合。`frame/compose.rs` 的单 `ComposeKey`、显示列表、单 polygon、`composed_for` 和 labels 也都需要重新设计或限定。全图多 ROI 的预算、纹理槽、异步失效和缓存淘汰可能改变观感。不能把 CPU 中使用的融合算子等同于 GPU shader 的 Overlay/Fusion 渲染。

粗略量级（工程日，单人，需重新计划）：来源身份与 planner/store 贯通 4–8 日，逐 ROI GL 合成与裁剪 3–6 日，绑定与集成 2–4 日，测试/真机与回归 4–8 日，合计约 13–26 日；不包含 Step0 校正、Regions、Step2 独立业务，风险与硬件可能使工期增加。

## 其他路径可行性（仅评估）

- Step0 实时校正预览：现有动态 Python 来源及其生命周期需要逐 ROI、逐来源隔离，校正参数更新、迟到结果和 GPU 显示需要单独验证；预计 4–8 日，取决于预览数据提供方式。
- Regions 叠加：区域几何/标签可在多 ROI 图像之上绘制，但当前标签路径只保存单一 clip；多 ROI 裁剪、重叠及坐标选择要定义并实测，约 3–6 日，不含 Regions 存储改造。
- Step2 DAPI：若每 ROI 可提供独立 source 和显示参数，可复用相同来源身份及合成接口；还需验证结果坐标和生命周期，约 2–5 日，不含 Step2 执行/存储修改。
- Python fallback `ui/step1_gpu_layer.py` 当前也按单组来源/裁剪设计；在未实现和验证多 ROI 合成前，应明确退化为仅显示当前 ROI 并告知调用方能力不足，不能把当前配置套到其他 ROI 或假称支持同屏；正式交互需单独批准。

## Ubuntu 真机检查与剩余工作

此段为第 1 轮的历史剩余工作；第 2、3 轮原型与 Ubuntu 命令见上文。演示必须从程序生成合成数据，不打开真实项目。

真机逐项看同名不同来源、不同窗/权重、邻接/交叠 polygon、反向绘制顺序、开关与缩放拖动及恢复；画面稳定后对两份独立单 ROI GL readback 作逐像素比较，指定边界容差并检查实际显示。采集单/双 ROI 稳态及调窗帧时间分布、解码和 GPU 上传次数、进程峰值内存及显存，测试热缓存与实际交互；比较原版单 ROI 截图。记录硬件、驱动、画布大小和源数据规模。自动信号或缓存命中不能代替观察实际像素与流畅度。
