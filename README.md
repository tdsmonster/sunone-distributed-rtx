<div align="center">

# ⚡ Sunone Distributed RTX
### 双机分布式超低延迟目标视觉系统 (Rust DDA 144Hz & NVIDIA TensorRT)

<p align="center">
  <img src="https://img.shields.io/badge/Language-Rust%20%7C%20Python-orange.svg" alt="Languages">
  <img src="https://img.shields.io/badge/Capture-Rust%20DXGI%20DDA-blue.svg" alt="Capture">
  <img src="https://img.shields.io/badge/Inference-NVIDIA%20TensorRT-76B900.svg?logo=nvidia" alt="Inference">
  <img src="https://img.shields.io/badge/Throughput-144Hz%20Locked-brightgreen.svg" alt="Throughput">
  <img src="https://img.shields.io/badge/Network_RTT-2.4ms~3.8ms-success.svg" alt="Network">
  <img src="https://img.shields.io/badge/Precision-Sub--Pixel%20Float-blueviolet.svg" alt="Precision">
</p>

[English Documentation](#-english-overview) • [中文技术架构](#-中文技术文档) • [快速部署](#-快速上手-quick-start) • [性能实测](#-实测遥测数据)

</div>

---

## 📌 架构示意 (Architecture Overview)

```text
┌────────────────────────────────────────────────────────┐
│                   游戏端主机 (Client)                   │
│                                                        │
│  [144Hz 屏幕 / 640×640 ROI]                            │
│         │                                              │
│         ▼ (DDA 零等待抓屏 + 高精度 WaitableTimer 144Hz)   │
│  [Rust fast_capture] ── 3级环形显存缓冲区 (Ring Buffer) │
│         │                                              │
│         ▼ (TurboJPEG BGRA 直编 + YUV420, ~0.66ms)       │
│  [UDP 传输流] ── (v2 序列号协议, 1MB SO_SNDBUF, Q60/Q50) │
└─────────┬──────────────────────────────────────────────┘
          │
          │ 📡 UDP RTT ~2.4ms ~ 3.8ms (v2 seq 回显)
          │
┌─────────▼──────────────────────────────────────────────┐
│                  推理副机 (Server - RTX)                │
│                                                        │
│  [UDP 接收栈] (零拷贝 recvfrom_into + 仅收包不解码)       │
│         │                                              │
│         ▼ (nvJPEG 显存直接解码 + 原地 FP16 归一化)         │
│  [CUDA Graph] ──> [TensorRT FP16 引擎 (5.6ms~6.2ms)]   │
│                                       │                │
│                                       ▼                │
│                              [按类 NMS 目标提取]         │
└───────────────────────────────────────┬────────────────┘
                                        │
                                        │ 🎯 目标坐标与置信度 (SUN2 回包)
                                        ▼
┌────────────────────────────────────────────────────────┐
│                 游戏端执行 (Client Mouse)               │
│                                                        │
│  [纯 P 控制 + 亚像素残差累积器] ──> [多后端鼠标注入]       │
│  (G-HUB / SendInput / Interception / Serial 全覆盖)    │
└────────────────────────────────────────────────────────┘
```

---

<a name="-english-overview"></a>
## 🌐 English Overview

**Sunone Distributed RTX** is a distributed, low-latency real-time computer vision inference and targeting framework built specifically for Dual-PC setups.

By offloading neural network decoding and inference to a secondary machine with an **NVIDIA GeForce RTX GPU**, the gaming machine keeps CPU overhead minimal (~1–2% total CPU at 144Hz) and avoids GPU contention in competitive games.

### 🌟 Key Highlights

> **⚠️ Note on Compatibility & Discussions:** This codebase is strictly tailored to and tuned for the **author's personal hardware environment and specific dual-PC setup**. No individual technical support or compatibility guarantees are provided for custom setups. Users are expected to explore and adapt independently. Technical discussions on **low-latency streaming, Rust DDA capture, and TensorRT pipelines** via GitHub Issues / Discussions are warmly welcomed!

- **Rust High-Performance Desktop Duplication (`rust_capture`)**
  - Native Rust implementation via `windows-rs` interacting with the DirectX 11 DXGI Desktop Duplication API (`DXGI_MAP_FLAG_DO_NOT_WAIT`).
  - Uses a Windows high-resolution waitable timer (`CREATE_WAITABLE_TIMER_HIGH_RESOLUTION`) with fixed-phase pacing to lock **144Hz** without a 1.5ms CPU busy-wait spin loop.
- **Direct BGRA → TurboJPEG YUV420 Encoding & Adaptive Quality Ladder**
  - Encodes 4-channel `BGRA` frames directly via `TurboJPEG` (`TJPF_BGRA` + `TJSAMP_420`), skipping per-frame `BGRA→BGR` conversion and cutting client encode time from ~0.91ms to ~0.66ms.
  - Monotonic `Q60 → Q55 → Q50` fallback ladder with automatic step-up recovery after 30 stable frames and `1MB` `SO_SNDBUF` / `SO_RCVBUF` to prevent large-frame UDP stalls.
- **Full-Chain Sub-Pixel Float Precision & Pure P-Control**
  - Pure linear P-control (`AimState.compute_float`) with soft-deadzone ramp and FOV decay, paired with a unified thread-safe sub-pixel remainder accumulator (`MouseMover._quantize`) across **G HUB**, **SendInput**, **Interception**, and **Serial** backends.
- **TensorRT + nvJPEG + CUDA Graph GPU Pipeline**
  - Server UDP receiver queues raw JPEG bytes with zero decoding; `FastEngine` decodes via `nvJPEG` directly into CUDA VRAM and normalizes in-place into pre-allocated input buffers (`din[0]`) without intermediate tensor allocations.
  - Observed server inference + decode latency: **5.6ms ~ 6.2ms** on `RTX 3050 Laptop (4GB)` at 640×640 FP16 (`~144Hz` sustained).
- **Dynamic Hot Reload via [F4] & Protocol v2**
  - Adjust sensitivities, FOV, deadzones, and confidence thresholds in real-time via `[F4]` without restarting; `SUN2` v2 UDP protocol echoes `seq` to drop stale/out-of-order packets and measure real RTT.

---

<a name="-中文技术文档"></a>
## 🚀 中文核心技术特性

### 1. Rust 原生 DXGI DDA 采集 + 内核高分辨率 144Hz 节拍
* 采用 **Rust** 原生编写 `rust_capture`（`windows-rs` + `PyO3`），利用 DXGI Desktop Duplication (`DXGI_MAP_FLAG_DO_NOT_WAIT`) 在显存侧完成中心 640×640 裁切。
* 放弃高耗电、抢占游戏 P 核的 CPU 忙等自旋，改用 Windows `CreateWaitableTimerExW` 高分辨率定时器 + 固定相位累加器精确锁定 **144Hz**，客户端 Python 进程总 CPU 占用压低至 **<2%**（单核 ~33%）。

### 2. TurboJPEG BGRA 直编（YUV420）与单调自适应降级
* 采集出的 4 通道 `BGRA` 帧不再做 `cv2.cvtColor(BGRA→BGR)` 拷贝，直接由 `TurboJPEG`（`TJPF_BGRA` + `TJSAMP_420`）硬件 SIMD 直出 JPEG，编码均值耗时实测从 `0.906ms` 降至 **`0.662ms`**（降幅约 27%）。
* 内置单调画质阶梯（`Q60 → Q55 → Q50` 兜底，切除 `Q45` 以下马赛克档），连续 30 帧体积稳定在上限 80% 以内时自动回升，并将 UDP `SO_SNDBUF` / `SO_RCVBUF` 扩至 `1MB` 防边界阻塞。

### 3. 全鼠标后端亚像素残差累积 + 纯 P 平滑控制
* 瞄准控制收敛为纯粹的线性 P 控制器 + 软死区过渡（剔除易引发画圆自激的速度预测与漏电积分），支持 `[F4]` 游戏内无感热重载。
* 亚像素小数残差累加器（`MouseMover._quantize`）现已统一覆盖 **G HUB / SendInput / Interception / Serial** 四种后端，`<1px` 的远距离微调不再被 `int()` 截断丢步。

### 4. TensorRT + nvJPEG + CUDA Graph 全 GPU 原地推理
* 服务端 UDP 线程只收包不解码（`recvfrom_into` 预分配缓冲），`FastEngine` 通过 `nvJPEG` 在显存内直接解码，并原地拷入预分配输入张量 `din[0]` 完成归一化（省去每帧 2.4MB 中间张量分配），配合 CUDA Graph 降低核函数发射开销。

---

<a name="-实测遥测数据"></a>
## 📊 实测遥测数据 (Live Telemetry)

在双机局域网环境下的最新实测遥测数据（640×640 FP16 模型 + Client 144Hz 锁定）：

| 遥测指标 | 实测表现 | 技术说明 |
| :--- | :--- | :--- |
| **客户端采集节拍 (Cap Rate)** | **143.8Hz ~ 144.2Hz** | Rust DXGI DDA + Windows 高分辨率定时器锁帧 |
| **服务端推理吞吐 (Server Rate)** | **140Hz ~ 144Hz** | `RTX 3050 4G` + TensorRT FP16 + CUDA Graph |
| **服务端单帧耗时 (Infer)** | **5.6ms ~ 6.2ms** | `nvJPEG` 显存直解 + 原地归一化 + NMS（640×640） |
| **客户端编码耗时 (TurboJPEG)** | **0.66ms (均值) / 0.76ms (P95)** | `TJPF_BGRA` + `TJSAMP_420` 直编（常规包长 18~59KB） |
| **网络往返延迟 (Net RTT)** | **2.4ms ~ 3.8ms** | UDP v2 序列号协议（`SUN2` 回显防乱序） |
| **客户端 CPU 占用** | **单核 ~33% (整机 <2%)** | `BelowNormal` 优先级，无 1.5ms 忙等自旋 |

---

<a name="-快速上手-quick-start"></a>
## 🛠️ 快速部署与上手 (Quick Start)

### 硬件与系统要求
* **游戏端 (Client)**: Windows 10/11，DirectX 11+，可选 Logitech G HUB / Interception / Serial 鼠标后端（默认 `sendinput`，`config.ini.example` 示例为 `ghub`）。
* **推理端 (Server)**: NVIDIA GeForce GTX / RTX 系列显卡，CUDA + TensorRT + `torchvision`（支持 `nvJPEG`），显存 $\ge$ 4GB。

---

### 1. 服务端部署 (Inference Server)
```bash
# 1. 进入服务端目录
cd server

# 2. 准备配置文件
copy config.ini.example config.ini

# 3. 放入已编译的 TensorRT 引擎权重 (*.engine) 并核对 [AI] ai_model_name
# 4. 启动服务
python server.py
```

### 2. 客户端部署 (Game Client)
```bash
# 1. 进入客户端目录
cd client

# 2. 准备配置文件
copy config.ini.example config.ini
# 修改 config.ini 中 [Network] 的 server_ip 为副机的局域网 IP

# 3. 编译 Rust 采集引擎 (如需源码构建)
cd rust_capture
maturin develop --release
cd ..

# 4. 启动客户端
python main.py
```

---

## 📂 项目结构 (Repository Structure)

```text
├── client/                      # 游戏端代码
│   ├── rust_capture/            # Rust 原生 DXGI DDA 采集模块 (windows-rs + PyO3)
│   ├── rust_cam_adapter.py      # Rust 采集模块适配接口
│   ├── main.py                  # 客户端主循环、144Hz 节拍控制与热重载调度
│   ├── targeting.py             # 纯 P 瞄准控制器与 TargetLock 状态机
│   ├── mouse.py                 # 多后端鼠标驱动与统一亚像素残差累加器
│   ├── network.py               # TurboJPEG BGRA 直编、单调降级与 UDP 收发统计
│   ├── protocol.py              # 二进制数据包协议封装 (v1 / v2 SUN2)
│   ├── hotkey.py                # 按键轮询器 (F2/F3/F4/F5) 与压枪占位模块
│   ├── common.py                # 平台抽象、Win32 高分辨率定时器与基础常量
│   ├── config.py                # 57 项配置加载、区间校验与热更新区分
│   └── config.ini.example       # 客户端配置模版 (已脱敏)
├── server/                      # 推理端代码
│   ├── server.py                # 服务端三线程主循环、命令通道与 UDP 零解码接收
│   ├── fast_infer.py            # TensorRT + CUDA Graph + nvJPEG 全 GPU 推理内核
│   ├── postprocess.py           # 与后端无关的 YOLO 解码与按类 NMS (TorchOps / NumpyOps)
│   ├── protocol.py              # 服务端 v1 / v2 协议解析与回包封装
│   ├── roi.py                   # 两段式 ROI 边界裁剪与调度骨架 (默认关闭)
│   └── config.ini.example       # 服务端配置模版
└── README.md                    # 项目说明文档
```

---

## ⚖️ 免责声明与探讨交流 (Disclaimer & Discussion)

> **⚠️ 特别声明 / Notice:**
> 本项目**仅严格适配了作者本人的特定电脑硬件环境与使用体验**（特定的双机配置、显卡型号、驱动版本及显示器高刷参数）。
> **作者不提供针对特定个人环境的手把手答疑与兼容性技术支持，其余运行适配与调优请自行摸索。**
> 
> 欢迎对 **双机低延迟架构、Rust 高性能采集、TensorRT 推理优化** 等技术实现感兴趣的朋友通过 GitHub Issues / Discussions 交流探讨！

本项目仅用于分布式系统架构、高性能实时图像捕获技术以及前沿计算机视觉推理工程的学术研究与交流。请勿将本项目用于任何破坏电子竞技公平性的游戏环境。因使用者违规使用造成的任何后果，开发者不承担任何法律责任。
