<div align="center">

# ⚡ Sunone Distributed RTX
### 双机分布式超低延迟目标视觉系统 (Rust DDA 165Hz+ & NVIDIA TensorRT)

<p align="center">
  <img src="https://img.shields.io/badge/Language-Rust%20%7C%20Python-orange.svg" alt="Languages">
  <img src="https://img.shields.io/badge/Capture-Rust%20DXGI%20DDA-blue.svg" alt="Capture">
  <img src="https://img.shields.io/badge/Inference-NVIDIA%20TensorRT-76B900.svg?logo=nvidia" alt="Inference">
  <img src="https://img.shields.io/badge/Throughput-165Hz~210Hz-brightgreen.svg" alt="Throughput">
  <img src="https://img.shields.io/badge/Network_RTT-2.8ms~4.2ms-success.svg" alt="Network">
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
│  [2K 165Hz 屏幕]                                       │
│         │                                              │
│         ▼ (DDA 零等待抓屏 3.3µs)                         │
│  [Rust fast_capture] ── 3级环形显存缓冲区 (Ring Buffer) │
│         │                                              │
│         ▼ (TurboJPEG 极速硬件切片)                      │
│  [UDP 传输流] ── (局域网二进制封包)                      │
└─────────┬──────────────────────────────────────────────┘
          │
          │ 📡 UDP RTT 2.8ms ~ 4.2ms (Zero-Copy)
          │
┌─────────▼──────────────────────────────────────────────┐
│                  推理副机 (Server - RTX)                │
│                                                        │
│  [UDP 接收栈]                                          │
│         │                                              │
│         ▼ (GPU 显存内直接解码, 0 CPU 往返)               │
│  [nvJPEG 全硬件解码] ──> [TensorRT FP16 引擎 (1.8ms)]   │
│                                       │                │
│                                       ▼                │
│                              [硬件级 NMS 目标提取]      │
└───────────────────────────────────────┬────────────────┘
                                        │
                                        │ 🎯 目标坐标与置信度
                                        ▼
┌────────────────────────────────────────────────────────┐
│                 游戏端执行 (Client Mouse)               │
│                                                        │
│  [全链路浮点亚像素直通] ──> [罗技 G-HUB 硬件驱动注入]     │
│  (消除离散整数跳阶，中远距离丝滑跟枪)                     │
└────────────────────────────────────────────────────────┘
```

---

<a name="-english-overview"></a>
## 🌐 English Overview

**Sunone Distributed RTX** is an ultra-high throughput, distributed real-time computer vision inference and targeting framework built specifically for Dual-PC setups. 

By offloading computationally intensive neural network inference to a secondary machine with an **NVIDIA GeForce RTX GPU**, the gaming machine retains 100% of its native CPU and GPU capacity, ensuring rock-solid frame rates in competitive games.

### 🌟 Key Highlights

> **⚠️ Note on Compatibility & Discussions:** This codebase is strictly tailored to and tuned for the **author's personal hardware environment and specific dual-PC setup**. No individual technical support or compatibility guarantees are provided for custom setups. Users are expected to explore and adapt independently. Technical discussions on **low-latency streaming, Rust DDA capture, and TensorRT pipelines** via GitHub Issues / Discussions are warmly welcomed!

- **Rust High-Performance Desktop Duplication (`rust_capture`)**
  - Native Rust implementation via `windows-rs` interacting with the DirectX 11 DXGI Desktop Duplication API.
  - Multi-stage Staging Ring Buffer using `DXGI_MAP_FLAG_DO_NOT_WAIT`, driving frame acquisition down to **3.3µs**.
  - Solid **165Hz ~ 210Hz** persistent throughput.
- **Full-Chain Sub-Pixel Float Precision**
  - Bypasses discrete integer rounding (`int(round(fx))`).
  - Fractional pixel values feed directly into the driver's remainder accumulator, eliminating stuttering and discrete stepping artifacts at long ranges.
- **TensorRT + nvJPEG Pure GPU Pipeline**
  - Incoming JPEG streams are decoded directly inside GPU VRAM, cutting host memory copies.
  - Single-frame forward inference latency of **1.2ms ~ 2.5ms**.
- **Dynamic Hot Reload via [F4]**
  - Adjust sensitivities, FOV, deadzones, and lead parameters in real-time without quitting the game.

---

<a name="-中文技术文档"></a>
## 🚀 中文核心技术特性

### 1. Rust 原生显存环形缓冲采集（165Hz+）
* 传统 Python 截屏库在 2K 165Hz 屏幕下常常因 GIL 和内存复用问题产生阻塞。
* 本项目采用 **Rust** 原生编写 `rust_capture` 动态链接库，利用 Windows DXGI DDA 接口配合 3 级显存 Staging 缓冲区，在显存内部完成中心 640×640 裁切，单帧捕获耗时仅 **0.0033 毫秒（3.3 微秒）**。

### 2. 全链路浮点亚像素直通（消除台阶感）
* 传统方案将位移像素取整导致远距离微调出现“拉一下、停一下”的离散台阶感。
* 本版本实现全链路浮点运算透传，微小偏移（如 `0.23px`）直接存入高精度累加器，使微调与拉枪如同原生手感般平滑。

### 3. TensorRT + nvJPEG 全 GPU 流水线
* 服务端摒弃传统 CPU 解码模式，采用 `torchvision/nvJPEG` 硬件加速，网络收到 JPEG 数据后直接写入显卡显存解码，实现真正意义上的显存零拷贝流式推理。

### 4. 游戏内快捷键无感热重载
* **【F4】键**：修改 `config.ini` 后在游戏中随手一按，灵敏度、视场半径、死区等参数立刻热加载生效，告别繁琐重启。

---

<a name="-实测遥测数据"></a>
## 📊 实测遥测数据 (Live Telemetry)

在实际竞技游戏环境中的实测遥测数据（双机千兆局域网）：

| 遥测指标 | 实测表现 | 技术说明 |
| :--- | :--- | :--- |
| **采集帧率 (Cap Rate)** | **160.9Hz ~ 210.5Hz** | Rust DDA 三级环形缓冲区常驻输出 |
| **推理端吞吐 (Server Rate)** | **145.2Hz ~ 166.1Hz** | TensorRT FP16 Batch-1 推理与解码 |
| **单向网络耗时 (Net RTT)** | **2.8ms ~ 4.2ms** | UDP 紧凑二进制协议，0 丢包 |
| **画面采集耗时 (Map Time)** | **0.0033ms (3.3µs)** | `DO_NOT_WAIT` 零等待显存映射 |

---

<a name="-快速上手-quick-start"></a>
## 🛠️ 快速部署与上手 (Quick Start)

### 硬件与系统要求
* **游戏端 (Client)**: Windows 10/11，DirectX 11+，Logitech G HUB 运行环境。
* **推理端 (Server)**: NVIDIA GeForce RTX 系列显卡（GTX 1060+，推荐 RTX 系列），显存 $\ge$ 4GB。

---

### 1. 服务端部署 (Inference Server)
```bash
# 1. 进入服务端目录
cd server

# 2. 准备配置文件
copy config.ini.example config.ini

# 3. 放入已编译的 TensorRT 引擎权重 (*.engine)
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
│   ├── main.py                  # 客户端主循环与浮点直通控制
│   ├── targeting.py             # 瞄准几何与平滑控制器 (支持 F4 热载)
│   ├── mouse.py                 # 罗技驱动接口与亚像素累加器
│   ├── network.py               # UDP 异步收发栈
│   ├── protocol.py              # 二进制数据包协议封装
│   ├── common.py                # 视场、坐标几何转换
│   ├── config.py                # 配置加载与热更新监听器
│   └── config.ini.example       # 客户端配置模版 (已脱敏)
├── server/                      # 推理端代码
│   ├── server.py                # 服务端主循环与网络调度
│   ├── fast_infer.py            # TensorRT + nvJPEG 全 GPU 推理内核
│   ├── postprocess.py           # 硬件级 NMS 与目标解码
│   ├── protocol.py              # 服务端协议解析
│   ├── roi.py                   # ROI 两段式动态裁剪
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
