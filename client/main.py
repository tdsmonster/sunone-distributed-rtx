from __future__ import annotations
import os, sys, time, struct, socket, threading, gc, traceback, importlib
import importlib.util
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# 内部解耦模块导入
from common import (
    log, LOG_DEBUG, LOG_INFO, LOG_WARN, LOG_ERROR, RateLimit,
    IS_WINDOWS, APP_NAME, APP_VERSION, LOG_PATH, LOGGER,
    AIM_KEY_CYCLE, VK_RIGHT_MOUSE, CAPTURE_COLOR,
    BasePlatform, get_platform, disable_udp_conn_reset
)
from config import Config
from mouse import MouseMover, create_mouse_mover
from protocol import send_command
from targeting import (
    AimState, TargetLock, resolve_output_geometry, get_screen_size_by_monitor,
    compute_capture_region, ConfigError
)
from hotkey import KeyPoller, resolve_aim_key_on_reload
from network import LinkStats, send_frame_udp, reset_quality_memo

# 调小 GIL 切换阈值（500us），避免高帧率多线程网络/输入抢锁抖动
sys.setswitchinterval(0.0005)

_net_rebuild_rl = RateLimit(3.0)


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def precheck_dependencies(cfg: Any) -> Tuple[bool, List[str], List[str]]:
    fatal: List[str] = []
    warn: List[str] = []

    missing_core = [m for m in ('numpy', 'cv2') if not _has_module(m)]
    if missing_core:
        fatal.append('缺少必需依赖 %s —— pip install numpy opencv-python' % ', '.join(missing_core))

    backends = [m for m in ('rust_fast_capture', 'bettercam', 'dxcam') if _has_module(m)]
    if not backends:
        fatal.append('缺少采集后端 —— 需要 rust_fast_capture、bettercam 或 dxcam')
    else:
        want = str(getattr(cfg, 'capture_backend', 'rust') or 'rust').lower()
        want_mod = 'rust_fast_capture' if want == 'rust' else want
        if want_mod not in backends:
            fallback_name = 'rust' if backends[0] == 'rust_fast_capture' else backends[0]
            warn.append('capture_backend=%s 未安装，将自动改用 %s' % (want, fallback_name))

    if not _has_module('screeninfo'):
        warn.append('未安装 screeninfo —— 降级用 GetSystemMetrics 取主屏尺寸')

    if str(getattr(cfg, 'mouse_mode', '')).lower() == 'serial' and not _has_module('serial'):
        warn.append('mouse_mode=serial 但未安装 pyserial —— 将回退 SendInput')

    return (len(fatal) == 0), fatal, warn


class Client:
    def __init__(self, cfg: Config, platform: Optional[BasePlatform] = None):
        self.cfg = cfg
        self.platform = platform or get_platform()
        self.paused = False
        self.connected = False

        self.aim = AimState()
        self.lock = TargetLock(cfg.lock_max_lost_frames, cfg.lock_assoc_radius)
        self.stats = LinkStats()

        self._stop_evt = threading.Event()
        self._resume_evt = threading.Event()
        self._resume_evt.set()
        self._thread: Optional[threading.Thread] = None
        self._camera = None
        self._cam_lock = threading.Lock()
        self._cam_on = False
        self._cam_region = None
        self._cam_fps = 144
        self._sock = None
        self._sock_lock = threading.Lock()
        self._mover: Optional[MouseMover] = None
        self._seq = 0
        self._running = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._mover = create_mouse_mover(self.cfg, self.platform)
        self.cfg.mark_startup()
        self._running = True
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._run_supervisor, daemon=True, name='ClientLoop')
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._running = False
        self._stop_evt.set()
        self._resume_evt.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout)
            if t.is_alive():
                log('[Client] 采集线程 %.1fs 内未退出，强制收尾' % timeout, LOG_WARN)
        self._thread = None
        self._stop_camera()
        self._close_socket()
        if self._mover is not None:
            try:
                self._mover.close()
            except Exception as e:
                log('[Client] 关闭移动后端失败: %s' % e, LOG_WARN)
            self._mover = None
        self.connected = False

    def set_paused(self, value: bool) -> None:
        self.paused = bool(value)

    def detach_target(self) -> None:
        self.lock.reset()
        self.aim.reset()
        if self._mover is not None:
            self._mover.reset()

    def _stop_camera(self) -> None:
        with self._cam_lock:
            cam = self._camera
            self._camera = None
            self._cam_on = False
        if cam is not None:
            try:
                cam.stop()
                log('[Capture] 采集已停止')
            except Exception as e:
                log('[Capture] camera.stop() 异常: %s' % e, LOG_WARN)

    def _cam_suspend(self, camera: Any, reason: str = '') -> None:
        if not self._cam_on:
            return
        try:
            camera.stop()
            self._cam_on = False
            log('[Capture] 采集挂起（%s）' % (reason or 'idle'), LOG_DEBUG)
        except Exception as e:
            log('[Capture] 挂起采集失败: %s' % e, LOG_WARN)

    def _cam_resume(self, camera: Any) -> None:
        if self._cam_on:
            return
        try:
            camera.start(region=self._cam_region, target_fps=self._cam_fps)
            self._cam_on = True
            log('[Capture] 采集已恢复（%s @ %dHz）' % (self._cam_region, self._cam_fps), LOG_DEBUG)
        except Exception as e:
            log('[Capture] 恢复采集失败: %s' % e, LOG_ERROR)
            raise

    def _close_socket(self) -> None:
        with self._sock_lock:
            s = self._sock
            self._sock = None
        if s is not None:
            try:
                s.close()
            except OSError as e:
                log('[Net] socket 关闭异常: %s' % e, LOG_DEBUG)

    def _open_socket(self) -> Any:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            # 大帧（50~65KB）发送需要足够大的发送缓冲，Windows 默认 64KB 卡在边界上
            s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        except OSError as e:
            log('[Net] 设置 SO_RCVBUF/SO_SNDBUF 失败（可忽略）: %s' % e, LOG_DEBUG)
        s.settimeout(float(self.cfg.udp_recv_timeout))
        if IS_WINDOWS:
            _r = disable_udp_conn_reset(s)
            if _r == '':
                log('[Net] 已关闭 SIO_UDP_CONNRESET 上报（WSAIoctl）', LOG_DEBUG)
            else:
                log('[Net] 未能关闭 SIO_UDP_CONNRESET（%s）' % _r, LOG_DEBUG)
        with self._sock_lock:
            self._sock = s
        return s

    def _load_capture_module(self) -> Tuple[Any, str]:
        want = str(self.cfg.capture_backend or 'rust').lower()
        if want in ('rust', 'bettercam'):
            try:
                from rust_cam_adapter import RustCameraAdapter
                return RustCameraAdapter, 'rust'
            except Exception as e:
                log('[Capture] RustCameraAdapter 不可用: %s，回退 bettercam' % e, LOG_WARN)
        try:
            mod = importlib.import_module('bettercam')
            return mod, 'bettercam'
        except Exception as e:
            raise RuntimeError('无可用采集后端: %s' % e)

    def _open_camera(self) -> Any:
        mod, name = self._load_capture_module()
        cam = None
        try:
            if name == 'rust':
                cam = mod(output_idx=0, output_color=CAPTURE_COLOR)
            else:
                cam = mod.create(output_color=CAPTURE_COLOR)
        except Exception as e:
            raise RuntimeError('%s.create() 失败: %s' % (name, e))
        if cam is None:
            raise RuntimeError('%s.create() 返回 None' % name)

        (sw, sh), src = get_screen_size_by_monitor(0)
        region = compute_capture_region(sw, sh, self.cfg.detect_w, self.cfg.detect_h)
        log('[Capture] 后端=%s 输出几何=%dx%d(%s) → region=%s @ %dHz'
            % (name, sw, sh, src, region, self.cfg.capture_fps))
        try:
            cam.start(region=region, target_fps=max(1, int(self.cfg.capture_fps)))
        except Exception as e:
            try:
                cam.stop()
            except Exception:
                pass
            raise RuntimeError('%s.start(region=%s) 失败: %s' % (name, region, e))
        with self._cam_lock:
            self._camera = cam
        self._cam_region = region
        self._cam_fps = max(1, int(self.cfg.capture_fps))
        self._cam_on = True
        return cam

    def _run_supervisor(self) -> None:
        backoff = 0.5
        attempt = 0
        while not self._stop_evt.is_set():
            attempt += 1
            camera = None
            try:
                camera = self._open_camera()
                self._inner_loop(camera)
                backoff = 0.5
            except ConfigError as e:
                log('[Client] 配置错误，拒绝启动采集：%s' % e, LOG_ERROR)
                self.connected = False
                break
            except Exception as e:
                log('[Client] 采集/网络线程异常（第 %d 次）：%s' % (attempt, e), LOG_ERROR)
                log(traceback.format_exc().rstrip(), LOG_ERROR)
                self.connected = False
            finally:
                self._stop_camera()
                self._close_socket()

            if self._stop_evt.is_set():
                break
            log('[Client] %.2fs 后尝试重连（第 %d 次）...' % (backoff, attempt + 1), LOG_WARN)
            self._stop_evt.wait(backoff)
            backoff = min(backoff * 2.0, 2.0)
        log('[Client] 采集线程已退出')

    def _inner_loop(self, camera: Any) -> None:
        cfg = self.cfg
        self._open_socket()
        self.connected = True
        log('[Net] 连接目标 %s:%d（UDP, 超时 %.0fms）'
            % (cfg.server_ip, cfg.server_port, cfg.udp_recv_timeout * 1000))

        res = send_command(cfg, {'action': 'set_conf', 'conf': cfg.ai_conf})
        if not res.get('ok'):
            log('[Net] 启动时 set_conf 未送达: %s' % ' | '.join(res.get('errors', [])), LOG_WARN)

        cx = cfg.detect_w / 2.0
        cy = cfg.detect_h / 2.0
        cap_cnt = 0
        cap_t = time.perf_counter()
        _next_frame_t = cap_t
        srv_fps = 0.0
        net_streak = 0
        was_aiming = False

        while not self._stop_evt.is_set():
            if self.paused:
                self._cam_suspend(camera, '用户暂停 F3')
                self._resume_evt.wait(0.2)
                _next_frame_t = time.perf_counter()
                continue

            aiming_now = bool(self.platform.get_async_key_state(cfg.vk_aim)) or bool(cfg.auto_aim)
            want_cam = aiming_now or not bool(getattr(cfg, 'capture_only_while_aiming', True))
            if want_cam and not self._cam_on:
                try:
                    self._cam_resume(camera)
                except Exception as e:
                    log('[Capture] 恢复采集失败: %s' % e, LOG_ERROR)
                    raise
            elif not want_cam and self._cam_on:
                self._cam_suspend(camera, '未按瞄准键')
            if not want_cam:
                self._stop_evt.wait(0.01)
                _next_frame_t = time.perf_counter()
                continue

            # 精确锁定 capture_fps（默认 144Hz），使用平台高精度等待替代 1.5ms CPU 忙等自旋
            _target_interval = 1.0 / max(1.0, float(getattr(cfg, 'capture_fps', 144)))
            _now_t = time.perf_counter()
            _wait_s = _next_frame_t - _now_t
            if _wait_s > 0.0:
                self.platform.sleep_precise(_wait_s)
                _now_t = time.perf_counter()
            if _now_t - _next_frame_t > _target_interval:
                _next_frame_t = _now_t + _target_interval
            else:
                _next_frame_t += _target_interval

            frame = camera.get_latest_frame()
            if frame is None:
                self._stop_evt.wait(0.001)
                continue

            cap_cnt += 1
            self._seq = (self._seq + 1) & 0xFFFFFFFF
            _prev_local_drops = self.stats.oversize + self.stats.err
            parsed = send_frame_udp(self._get_sock(), frame, cfg, self._seq, self.stats)
            if parsed is None:
                if (self.stats.oversize + self.stats.err) == _prev_local_drops:
                    net_streak += 1
                    limit = int(getattr(cfg, 'net_fail_reconnect', 30))
                    if net_streak >= limit and limit > 0 and _net_rebuild_rl.ready():
                        log('[Net] 连续 %d 帧无有效回包 → 重建 UDP socket' % net_streak, LOG_WARN)
                        self._close_socket()
                        self._open_socket()
                        net_streak = 0
                continue
            if net_streak:
                log('[Net] 链路恢复（此前连续 %d 帧失败）' % net_streak, LOG_INFO)
                net_streak = 0

            dets = parsed.get('detections', [])
            srv_fps = float(parsed.get('fps', 0.0))
            now = time.perf_counter()

            is_aiming = self.platform.get_async_key_state(cfg.vk_aim) or bool(cfg.auto_aim)
            ads_active = self.platform.get_async_key_state(VK_RIGHT_MOUSE)

            if is_aiming:
                best = self.lock.update(dets, cx, cy, True, cfg.lock_target)
                if self.lock.switched:
                    self.aim.reset()
                    if self._mover is not None:
                        self._mover.reset()
                    log('[Lock] 目标切换（%s）→ AimState 已复位' % self.lock.state, LOG_DEBUG)
                finetune = (bool(cfg.finetune_enabled)
                            and self.platform.get_key_toggle_state(cfg.vk_finetune))
                if best is not None:
                    fx, fy = self.aim.compute_float(best['x'], best['y'], best.get('h', 0.0),
                                                    cx, cy, cfg, ads_active, finetune,
                                                    None, now)
                    if (fx != 0.0 or fy != 0.0) and self._mover is not None:
                        self._mover.move(fx, fy)
                was_aiming = True
            else:
                if was_aiming:
                    self.detach_target()
                    was_aiming = False
                self.lock.update(dets, cx, cy, False, cfg.lock_target)

            if now - cap_t >= 1.0:
                cap_fps = cap_cnt / (now - cap_t)
                snap = self.stats.take()
                log('[Status] Cap:%.1fHz Srv:%.1f Tgt:%d Lock:%s | %s'
                    % (cap_fps, srv_fps, len(dets),
                       'ON' if self.lock.locked is not None else 'OFF',
                       LinkStats.format(snap)))
                cap_cnt = 0
                cap_t = now

        log('[Client] 内层循环结束（sent=%d）' % self._seq, LOG_DEBUG)

    def _get_sock(self) -> Any:
        with self._sock_lock:
            return self._sock

    def on_config_reload(self) -> List[Tuple[str, Any, Any]]:
        result = self.cfg.load(hot_only=True)
        self.lock.set_params(self.cfg.lock_max_lost_frames, self.cfg.lock_assoc_radius)
        reset_quality_memo()
        return result.get('deferred', [])


def _banner(cfg: Config) -> None:
    log('=' * 60)
    log(' %s — %s (Modular Architecture)' % (APP_NAME, APP_VERSION))
    log('=' * 60)
    log(' Server     : %s:%d (%s/%s)' % (cfg.server_ip, cfg.server_port,
                                        cfg.protocol, cfg.transport))
    log(' Detect Res : %dx%d @ %dHz (JPEG q%d/%d)'
        % (cfg.detect_w, cfg.detect_h, cfg.capture_fps,
           cfg.jpeg_quality, cfg.jpeg_quality_fallback))
    log(' Capture    : %s | Mouse: %s' % (cfg.capture_backend, cfg.mouse_mode))
    log(' Target Lock: %s (max_lost=%d, radius=%.0fpx)'
        % ('ON (Sticky)' if cfg.lock_target else 'OFF',
           cfg.lock_max_lost_frames, cfg.lock_assoc_radius))
    log(' Aim Base   : Sens=%s | Deadzone=%s | MaxMove=%s | Y-offset=%s'
        % (cfg.sensitivity, cfg.deadzone, cfg.max_move, cfg.body_y_offset))
    log(' Hotkeys    : %s=退出 %s=暂停 %s=重载 %s=切瞄准键 (当前 %s)'
        % (cfg.hotkey_exit, cfg.hotkey_pause, cfg.hotkey_reload,
           cfg.hotkey_aim_switch, cfg.hotkey_aim))
    log('=' * 60)


def main(argv: Optional[Sequence[str]] = None) -> int:
    platform = get_platform()

    platform.init()
    if platform.is_windows:
        if not platform.ensure_admin():
            return 0
        platform.begin_timer(1)

    cfg = Config()
    try:
        LOGGER.set_path(LOG_PATH, max(64, int(cfg.log_max_kb)) * 1024)
    except Exception as e:
        log('[Logger] 日志文件配置失败: %s' % e, LOG_WARN)

    _banner(cfg)

    ok, fatal, warn = precheck_dependencies(cfg)
    for m in fatal:
        log('[Precheck] %s' % m, LOG_ERROR)
    for m in warn:
        log('[Precheck] %s' % m, LOG_WARN)
    if not ok:
        log('[Precheck] 依赖预检失败，退出。', LOG_ERROR)
        return 2

    gc_was_enabled = gc.isenabled()
    if cfg.gc_disable and gc_was_enabled:
        gc.collect()
        gc.freeze()
        gc.disable()
        log('[Perf] gc 已冻结并关闭（退出时恢复）')

    poller = KeyPoller(platform, [cfg.vk_exit, cfg.vk_pause, cfg.vk_reload,
                                  cfg.vk_aim_switch])
    poller.start()

    client = Client(cfg, platform)
    exit_code = 0
    try:
        client.start()
        aim_idx = (AIM_KEY_CYCLE.index(cfg.hotkey_aim)
                   if cfg.hotkey_aim in AIM_KEY_CYCLE else 0)
        ini_aim_key = cfg.hotkey_aim
        aim_override: Optional[str] = None

        while True:
            time.sleep(0.05)

            if poller.triggered(cfg.vk_exit):
                log('[Hotkey] %s 退出触发' % cfg.hotkey_exit)
                break

            if poller.triggered(cfg.vk_pause):
                client.set_paused(not client.paused)
                log('[Hotkey] %s: 程序%s'
                    % (cfg.hotkey_pause, '已暂停（采集/瞄准全部停止）' if client.paused else '已恢复'))

            if poller.triggered(cfg.vk_reload):
                log('[Hotkey] %s: 重新加载 config.ini ...' % cfg.hotkey_reload)
                deferred = client.on_config_reload()
                ini_aim_key, aim_override, effective, why = resolve_aim_key_on_reload(
                    ini_aim_key, aim_override, cfg.hotkey_aim)
                cfg.hotkey_aim = effective
                if why == 'ini_changed':
                    log('[Hotkey] ini 中 hotkey_aim 已变更 → 采用 %s' % effective)
                elif why == 'keep_override':
                    log('[Hotkey] 保留 F5 运行期切换的瞄准键 %s' % effective)
                poller.set_keys([cfg.vk_exit, cfg.vk_pause, cfg.vk_reload, cfg.vk_aim_switch])

                log('[Hotkey] 已热更新: 灵敏度=%s 死区=%s max_move=%s Y偏置=%s conf=%s'
                    ' ads=%s fine=%s lock_lost=%s lock_r=%s'
                    % (cfg.sensitivity, cfg.deadzone, cfg.max_move, cfg.body_y_offset,
                       cfg.ai_conf, cfg.ads_speed_multiplier, cfg.finetune_multiplier,
                       cfg.lock_max_lost_frames, cfg.lock_assoc_radius))
                if deferred:
                    log('[Hotkey] 以下配置无法热更新，需重启生效: '
                        + ', '.join('%s(%r→%r)' % (a, b, n) for a, b, n in deferred),
                        LOG_WARN)
                else:
                    log('[Hotkey] 无待重启项')
                res = send_command(cfg, {'action': 'set_conf', 'conf': cfg.ai_conf})
                if not res.get('ok'):
                    log('[Hotkey] set_conf 下发失败', LOG_WARN)

            if poller.triggered(cfg.vk_aim_switch):
                aim_idx = (aim_idx + 1) % len(AIM_KEY_CYCLE)
                cfg.hotkey_aim = AIM_KEY_CYCLE[aim_idx]
                aim_override = cfg.hotkey_aim
                client.detach_target()
                log('[Hotkey] %s: 瞄准键切换为 -> %s' % (cfg.hotkey_aim_switch, cfg.hotkey_aim))

    except KeyboardInterrupt:
        log('[Main] 收到 Ctrl-C，准备退出')
    except Exception as e:
        log('[Main] 未捕获异常: %s' % e, LOG_ERROR)
        log(traceback.format_exc().rstrip(), LOG_ERROR)
        exit_code = 1
    finally:
        poller.stop()
        client.stop()
        if cfg.gc_disable and gc_was_enabled:
            gc.unfreeze()
            gc.enable()
            log('[Perf] gc 已恢复')
        platform.shutdown()
        log('[Main] Client Exited.')
        LOGGER.close()
    return exit_code


if __name__ == '__main__':
    sys.exit(main())
