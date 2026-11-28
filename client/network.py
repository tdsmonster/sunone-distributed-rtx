from __future__ import annotations
import os, sys, time, struct, socket
from typing import Any, Callable, Dict, List, Optional, Tuple
from common import (
    log, LOG_DEBUG, LOG_INFO, LOG_WARN, LOG_ERROR,
    RateLimit, MAX_PAYLOAD, JPEG_QUALITY, JPEG_QUALITY_FALLBACK,
    MAX_DIRTY_SKIP
)
from protocol import pack_header, parse_response

_net_err_rl = RateLimit(1.0)
_net_rebuild_rl = RateLimit(3.0)
_oversize_rl = RateLimit(2.0)
_last_good_q = [0]

# 全局初始化 TurboJPEG 实例（单例）
_turbo_jpeg = None
def get_turbo_jpeg():
    global _turbo_jpeg
    if _turbo_jpeg is None:
        try:
            from turbojpeg import TurboJPEG, TJSAMP_420
            _turbo_jpeg = TurboJPEG()
        except Exception:
            _turbo_jpeg = False
    return _turbo_jpeg if _turbo_jpeg is not False else None


class LinkStats:
    """每秒成功/超时/脏包/错误计数。"""
    __slots__ = ('sent', 'ok', 'timeout', 'dirty', 'oversize', 'err', 'legacy',
                 'rtt_sum', 'rtt_max', 'rtt_n', 'last_q', 'q_downgrades')

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.sent = 0
        self.ok = 0
        self.timeout = 0
        self.dirty = 0
        self.oversize = 0
        self.err = 0
        self.legacy = 0
        self.rtt_sum = 0.0
        self.rtt_max = 0.0
        self.rtt_n = 0
        self.last_q = JPEG_QUALITY
        self.q_downgrades = 0

    def take(self) -> Dict[str, Any]:
        snap = {
            'sent': self.sent, 'ok': self.ok, 'timeout': self.timeout,
            'dirty': self.dirty, 'oversize': self.oversize, 'err': self.err,
            'legacy': self.legacy,
            'rtt_avg': (self.rtt_sum / self.rtt_n) if self.rtt_n else 0.0,
            'rtt_max': self.rtt_max,
            'last_q': self.last_q, 'q_downgrades': self.q_downgrades
        }
        self.reset()
        return snap

    @staticmethod
    def format(snap: Dict[str, Any]) -> str:
        sent = max(1, snap.get('sent', 0))
        loss = 100.0 * (sent - snap.get('ok', 0)) / sent
        return ('Net sent:%d ok:%d(%.0f%%) timeout:%d dirty:%d err:%d oversize:%d legacy:%d'
                ' rtt:%.2f/%.2fms q:%d down:%d'
                % (snap.get('sent', 0), snap.get('ok', 0), 100.0 - loss,
                   snap.get('timeout', 0), snap.get('dirty', 0),
                   snap.get('err', 0), snap.get('oversize', 0), snap.get('legacy', 0),
                   snap.get('rtt_avg', 0.0), snap.get('rtt_max', 0.0),
                   snap.get('last_q', 0), snap.get('q_downgrades', 0)))


def ensure_bgr(frame: Any) -> Any:
    if getattr(frame, 'ndim', 0) != 3 or getattr(frame, 'shape', (0, 0, 0))[2] != 4:
        return frame
    try:
        import cv2
        return cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
    except ImportError:
        return frame


def encode_jpeg_fast(frame: Any, quality: int) -> Optional[bytes]:
    """极速 JPEG 编码：优先 TurboJPEG + YUV420 子采样；若不可用则降级 cv2。"""
    tj = get_turbo_jpeg()
    if tj is not None:
        try:
            from turbojpeg import TJSAMP_420, TJPF_BGR
            # YUV420 针对高熵画面压降 30%~40%，且在 0.5ms 内完成
            return tj.encode(frame, quality=quality, subsampling=TJSAMP_420, pixel_format=TJPF_BGR)
        except Exception:
            pass

    # 降级走 OpenCV
    try:
        import cv2
        ok, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        if ok:
            return buf.tobytes()
    except Exception as e:
        log('[Encode] JPEG 编码异常: %s' % e, LOG_ERROR)
    return None


def _send_packet(sock: Any, header: bytes, data: bytes, addr: Tuple[str, int]) -> bool:
    sendmsg = getattr(sock, 'sendmsg', None)
    if sendmsg is not None:
        try:
            sendmsg([header, memoryview(data)], [], 0, addr)
            return True
        except TypeError:
            pass
    sock.sendto(header + data, addr)
    return True


def send_frame_udp(sock: Any, frame: Any, cfg: Any, seq: int,
                   stats: Optional[LinkStats] = None,
                   encode: Optional[Callable[[Any, int], Optional[bytes]]] = None,
                   addr: Optional[Tuple[str, int]] = None) -> Optional[Dict[str, Any]]:
    """Hot Path：发送一帧并接收最新响应。"""
    encoder = encode or encode_jpeg_fast
    target = addr or (cfg.server_ip, int(cfg.server_port))
    max_payload = int(getattr(cfg, 'max_payload', MAX_PAYLOAD))

    if stats is not None:
        stats.sent += 1

    base_q = int(getattr(cfg, 'jpeg_quality', JPEG_QUALITY))
    memo_q = _last_good_q[0] or base_q
    ladder = []
    for _q in (memo_q, base_q,
               int(getattr(cfg, 'jpeg_quality_fallback', JPEG_QUALITY_FALLBACK)),
               35, 25, 20):
        if 10 <= _q <= 100 and _q not in ladder:
            ladder.append(_q)

    data = None
    chosen_q = ladder[0]
    _first_len = 0
    _encoded_any = False
    for _q in ladder:
        data = encoder(frame, _q)
        if not data:
            continue
        _encoded_any = True
        if not _first_len:
            _first_len = len(data)
        chosen_q = _q
        if len(data) <= max_payload:
            break
    else:
        data = None

    if not _encoded_any:
        if stats is not None:
            stats.err += 1
        if _oversize_rl.ready():
            log('[Net] JPEG 编码全部失败（%d 档全部返回空）' % len(ladder), LOG_WARN)
        return None

    if not data or len(data) > max_payload:
        if stats is not None:
            stats.oversize += 1
        if _oversize_rl.ready():
            log('[Net] 帧被丢弃：最低档 q%d 仍超限（首档 %d 字节，上限 %d）'
                % (ladder[-1], _first_len, max_payload), LOG_WARN)
        return None

    _last_good_q[0] = chosen_q
    if chosen_q < base_q and len(data) < int(max_payload * 0.6):
        _last_good_q[0] = min(base_q, chosen_q + 5)

    if stats is not None:
        stats.last_q = chosen_q
        if chosen_q < ladder[0]:
            stats.q_downgrades += 1

    header = pack_header(seq, len(data))
    t_send = time.perf_counter()
    try:
        _send_packet(sock, header, data, target)
    except OSError as e:
        if stats is not None:
            stats.err += 1
        log('[Net] sendto 失败: %s' % e, LOG_WARN)
        return None

    for _ in range(MAX_DIRTY_SKIP + 1):
        try:
            resp = sock.recvfrom(65536)[0]
        except socket.timeout:
            if stats is not None:
                stats.timeout += 1
            return None
        except OSError as e:
            if stats is not None:
                stats.err += 1
            if _net_err_rl.ready():
                log('[Net] recvfrom 异常: %s' % e, LOG_DEBUG)
            return None

        parsed = parse_response(seq, resp)
        if parsed is None:
            if stats is not None:
                stats.dirty += 1
            continue
        if stats is not None:
            stats.ok += 1
            _rtt = (time.perf_counter() - t_send) * 1000.0
            stats.rtt_sum += _rtt
            stats.rtt_n += 1
            if _rtt > stats.rtt_max:
                stats.rtt_max = _rtt
            if parsed.get('legacy'):
                stats.legacy += 1
        return parsed

    if stats is not None:
        stats.dirty += 1
    return None
