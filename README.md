# Sunone Distributed RTX (双机分布式实时视觉推理框架)

[English](#english) | [中文说明](#chinese)

---

<a name="english"></a>
## Overview (English)

**Sunone Distributed RTX** is an ultra-low latency, high-throughput distributed computer vision targeting and assistance system designed for dual-PC setups. 

By offloading heavy AI neural network inference (TensorRT) to a secondary PC equipped with an NVIDIA RTX GPU, the gaming machine retains 100% of its CPU and GPU headroom, maintaining stable 144Hz~240Hz frame rates in competitive games.

### Key Architectural Highlights

- **Rust High-Performance Capture Engine (`rust_capture`)**:
  - Implemented in Rust via `windows-rs` using the DirectX 11 Desktop Duplication API (DXGI DDA).
  - Utilizes a 3-stage staging ring buffer (`DXGI_MAP_FLAG_DO_NOT_WAIT`), cutting frame acquisition latency to **< 0.01ms (3.3µs)**.
  - Constant zero-copy pipeline delivering **165Hz ~ 210Hz** steady capture rates.
- **End-to-End Sub-Pixel Float Precision**:
  - Elimination of discrete pixel integer truncation (`int(round(fx))`).
  - Fractional pixel displacements are passed through directly to the driver accumulator, preventing micro-stuttering and stepping artifacts at medium/long ranges.
- **NVIDIA TensorRT + nvJPEG Accelerated Server**:
  - Server pipeline decodes incoming network JPEG streams directly into GPU VRAM.
  - TensorRT FP16 inference engine achieves **1.2ms ~ 2.5ms** batch-1 forward pass latency.
- **Microsecond Network Transport Protocol**:
  - Custom compact binary UDP framing protocol with connection reset suppression.
  - End-to-end network RTT measured at **2.8ms ~ 4.2ms** on standard Gigabit LAN.
- **In-Game F4 Dynamic Hot Reload**:
  - Modify parameters (sensitivity, deadzones, PID lead gains) on the fly without restarting the game or client.

---

<a name="chinese"></a>
## 项目架构与特性 (中文)

**Sunone Distributed RTX** 是一套专为双电脑（双机）环境设计的高性能分布式实时目标检测与辅助系统。通过将繁重的深度学习推理完全卸载到第二台配备 NVIDIA RTX 显卡的副机上，主游戏机可以保持零性能损耗、满帧流畅竞技。

### 核心特性与技术指标

1. **Rust 原生高性能桌面采集（`rust_capture`）**：
   - 基于 Rust 原生封装 Windows DXGI Desktop Duplication API (DDA)。
   - 采用 3 级环形 Staging 缓冲区与 `DO_NOT_WAIT` 无锁抓屏机制，抓屏延迟降低至 **微秒级（3.3µs）**，全时稳定输出 **165Hz ~ 210Hz**。
2. **全链路浮点亚像素直通（消除卡顿与台阶感）**：
   - 彻底摒弃传统瞄准算法中的整数截断（`round/int`），将微小的浮点位移直接注入罗技驱动余数累积器，中远距离拉枪平滑细腻。
3. **TensorRT + nvJPEG 全 GPU 流水线服务端**：
   - 局域网传输的 JPEG 帧直接在 RTX 显卡显存内硬件解码，省去主机 CPU/内存拷贝，单帧推理耗时仅 **1.2ms ~ 2.5ms**。
4. **轻量二进制 UDP 协议**：
   - 紧凑包头，局域网往返延迟（RTT）稳定在 **2.8ms ~ 4.5ms**，零丢包。
5. **游戏内按【F4】免重启无感热重载**：
   - 支持在游戏过程中随时调整灵敏度、视场半径（FOV）、平滑死区、锁胸/锁头偏移，按 `F4` 瞬间生效。

---

## 硬件与系统要求 (Hardware Requirements)

- **游戏主机 (Client)**:
  - 操作系统: Windows 10 / 11 (64-bit)
  - 硬件: Intel 或 AMD 现代处理器，支持 DirectX 11/12
  - 驱动: Logitech G HUB 运行环境
- **推理主机 (Server)**:
  - 操作系统: Windows 10 / 11 或 Linux
  - 硬件: **NVIDIA GeForce RTX 系列独立显卡**（显存 $\ge$ 4GB）
  - 环境: CUDA 11.8+ / 12.x, TensorRT 8.6 / 10.x, Python 3.9 ~ 3.12

---

## 快速上手 (Quick Start)

### 1. 服务端配置 (Server)
```bash
cd server
copy config.ini.example config.ini
# 将你的 TensorRT 权重文件 (*.engine) 放入 server 目录并在 config.ini 中指定
python server.py
```

### 2. 客户端配置 (Client)
1. 安装 Rust 编译环境（如需重新编译 `rust_capture`）：
   ```bash
   cd client/rust_capture
   maturin develop --release
   ```
2. 复制并修改配置文件：
   ```bash
   copy config.ini.example config.ini
   # 在 config.ini 的 [Network] 中填写副机推理端的局域网 IP
   ```
3. 启动客户端：
   ```bash
   python main.py
   ```

---

## 免责声明 (Disclaimer)

本项目仅用于分布式系统架构、计算机视觉流媒体传输以及高性能图形采集的学术与技术研究。请勿将本项目用于任何破坏公平竞技秩序的游戏环境。开发者不对任何违规使用承担连带责任。
