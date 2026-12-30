"""AntigravityLauncher (Python / tkinter version)

零第三方依赖的 Windows 极简代理启动器：
- 仅向拉起的 Antigravity.exe 子进程注入 HTTP_PROXY / HTTPS_PROXY / NO_PROXY
- 自动读取系统代理或探测常见本地代理端口
- 自动检索安装路径与卸载注册表
- 集成官方 agy CLI 额度查询，展示剩余比例与预计刷新倒计时
- 配置与 C# 版本共用 %LOCALAPPDATA%\\AntigravityLauncher\\config.json
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk
from typing import Dict, List, Mapping, Optional, Set, Tuple
import winreg

CONFIG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AntigravityLauncher"
CONFIG_FILE = CONFIG_DIR / "config.json"
COMMON_PORTS = (7890, 7897, 10809, 10808, 7891, 1080)
VALID_PROTOCOLS = ("http", "socks5")
CONNECTIVITY_TEST_HOST = "www.gstatic.com"
CONNECTIVITY_TEST_PORT = 80
CONNECTIVITY_TEST_PATH = "/generate_204"
AGY_INSTALL_CMD = "irm https://antigravity.google/cli/install.ps1 | iex"
AGY_DOCS_URL = "https://antigravity.google/docs/getting-started"
DEFAULT_FLOAT_OPACITY = 90
MIN_FLOAT_OPACITY = 30
MAX_FLOAT_OPACITY = 100
DEFAULT_FLOAT_REFRESH_MIN = 10
MIN_FLOAT_REFRESH_MIN = 1
MAX_FLOAT_REFRESH_MIN = 120
FLOAT_REFRESH_INTERVAL_MS = DEFAULT_FLOAT_REFRESH_MIN * 60 * 1000  # 默认每 10 分钟自动刷新一次
_VALID_FLOAT_DOCKS = ("", "left", "right", "top")
_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
)


@dataclass
class LauncherConfig:
    Enabled: bool = True
    Protocol: str = "http"
    Host: str = "127.0.0.1"
    Port: str = "7890"
    NoProxy: str = "localhost,127.0.0.1"
    ExePath: str = ""
    AutoQueryUsage: bool = False
    ShowFloatWindow: bool = False
    FloatX: Optional[int] = None
    FloatY: Optional[int] = None
    FloatDock: str = "right"
    FloatOpacity: int = DEFAULT_FLOAT_OPACITY
    FloatRefreshMinutes: int = DEFAULT_FLOAT_REFRESH_MIN


@dataclass
class QuotaBucket:
    group: str
    bucket_id: str
    window: str
    remaining_pct: Optional[float]
    reset_dt: Optional[datetime]
    raw_note: str = ""


@dataclass
class UsageSnapshot:
    buckets: List[QuotaBucket] = field(default_factory=list)
    plan_name: str = ""
    credits_text: str = ""
    fetched_at: Optional[datetime] = None
    source_cmd: str = ""


@dataclass
class ConnectivityResult:
    ok: bool
    latency_ms: Optional[int] = None
    status_code: Optional[int] = None
    error: str = ""


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def load_config() -> LauncherConfig:
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_proto = str(data.get("Protocol", "http") or "http").strip().lower()
                proto = raw_proto if raw_proto in VALID_PROTOCOLS else "http"
                raw_dock = str(data.get("FloatDock", "right") if data.get("FloatDock") is not None else "right").strip().lower()
                float_dock = raw_dock if raw_dock in _VALID_FLOAT_DOCKS else "right"
                raw_fx = data.get("FloatX")
                raw_fy = data.get("FloatY")
                float_x = int(raw_fx) if isinstance(raw_fx, int) and not isinstance(raw_fx, bool) else None
                float_y = int(raw_fy) if isinstance(raw_fy, int) and not isinstance(raw_fy, bool) else None
                raw_opacity = data.get("FloatOpacity", DEFAULT_FLOAT_OPACITY)
                if isinstance(raw_opacity, (int, float)) and not isinstance(raw_opacity, bool):
                    float_opacity = max(MIN_FLOAT_OPACITY, min(MAX_FLOAT_OPACITY, int(raw_opacity)))
                else:
                    float_opacity = DEFAULT_FLOAT_OPACITY
                raw_ref_min = data.get("FloatRefreshMinutes", DEFAULT_FLOAT_REFRESH_MIN)
                if isinstance(raw_ref_min, (int, float)) and not isinstance(raw_ref_min, bool):
                    float_ref_min = max(MIN_FLOAT_REFRESH_MIN, min(MAX_FLOAT_REFRESH_MIN, int(raw_ref_min)))
                else:
                    float_ref_min = DEFAULT_FLOAT_REFRESH_MIN
                return LauncherConfig(
                    Enabled=bool(data.get("Enabled", True)),
                    Protocol=proto,
                    Host=str(data.get("Host", "127.0.0.1") or "127.0.0.1"),
                    Port=str(data.get("Port", "7890") or "7890"),
                    NoProxy=str(data.get("NoProxy", "localhost,127.0.0.1") or "localhost,127.0.0.1"),
                    ExePath=str(data.get("ExePath", "") or ""),
                    AutoQueryUsage=bool(data.get("AutoQueryUsage", False)),
                    ShowFloatWindow=bool(data.get("ShowFloatWindow", False)),
                    FloatX=float_x,
                    FloatY=float_y,
                    FloatDock=float_dock,
                    FloatOpacity=float_opacity,
                    FloatRefreshMinutes=float_ref_min,
                )
    except Exception:
        pass
    return LauncherConfig()


def save_config(cfg: LauncherConfig) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "Enabled": cfg.Enabled,
            "Protocol": cfg.Protocol,
            "Host": cfg.Host,
            "Port": cfg.Port,
            "NoProxy": cfg.NoProxy,
            "ExePath": cfg.ExePath,
            "AutoQueryUsage": cfg.AutoQueryUsage,
            "ShowFloatWindow": cfg.ShowFloatWindow,
            "FloatX": cfg.FloatX,
            "FloatY": cfg.FloatY,
            "FloatDock": cfg.FloatDock,
            "FloatOpacity": cfg.FloatOpacity,
            "FloatRefreshMinutes": cfg.FloatRefreshMinutes,
        }
        CONFIG_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def test_tcp_port(host: str, port: int, timeout: float = 0.25) -> bool:
    if not host or not (1 <= port <= 65535):
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def parse_proxy_server(server_str: str) -> Optional[Tuple[str, int]]:
    server = (server_str or "").strip()
    if not server:
        return None
    if "=" in server:
        for part in server.split(";"):
            part = part.strip()
            low = part.lower()
            if low.startswith("http=") or low.startswith("https="):
                server = part.split("=", 1)[1].strip()
                break
    if "://" in server:
        server = server.split("://", 1)[1].strip()
    parts = server.split(":")
    if len(parts) != 2:
        return None
    host = parts[0].strip()
    try:
        port = int(parts[1].strip())
    except ValueError:
        return None
    if host and 1 <= port <= 65535:
        return (host, port)
    return None


def auto_detect_proxy() -> Optional[Tuple[str, int]]:
    # 1. 优先读取 Windows 系统代理
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled) == 1 and server:
                parsed = parse_proxy_server(str(server))
                if parsed and test_tcp_port(parsed[0], parsed[1], timeout=0.25):
                    return parsed
    except OSError:
        pass
    except (ValueError, TypeError):
        pass

    # 2. 探测常见本地代理端口
    for port in COMMON_PORTS:
        if test_tcp_port("127.0.0.1", port, timeout=0.18):
            return ("127.0.0.1", port)
    return None


def find_antigravity_exe() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", "")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", "")

    candidates = [
        os.path.join(local_app_data, r"Programs\antigravity\Antigravity.exe") if local_app_data else "",
        os.path.join(program_files, r"Antigravity\Antigravity.exe") if program_files else "",
        os.path.join(program_files_x86, r"Antigravity\Antigravity.exe") if program_files_x86 else "",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path

    # 从卸载注册表检索
    reg_roots = (
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    )
    hives = (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)

    for hive in hives:
        for root in reg_roots:
            try:
                with winreg.OpenKey(hive, root) as rk:
                    sub_count, _, _ = winreg.QueryInfoKey(rk)
                    for idx in range(sub_count):
                        try:
                            sub_name = winreg.EnumKey(rk, idx)
                            with winreg.OpenKey(rk, sub_name) as sk:
                                try:
                                    display_name, _ = winreg.QueryValueEx(sk, "DisplayName")
                                except OSError:
                                    continue
                                if "antigravity" not in str(display_name).lower():
                                    continue

                                try:
                                    icon, _ = winreg.QueryValueEx(sk, "DisplayIcon")
                                    icon_path = str(icon).strip().strip('"').split(",", 1)[0].strip()
                                    if icon_path.lower().endswith(".exe") and os.path.isfile(icon_path):
                                        return icon_path
                                except OSError:
                                    pass

                                try:
                                    loc, _ = winreg.QueryValueEx(sk, "InstallLocation")
                                    loc_path = str(loc).strip().strip('"')
                                    if loc_path:
                                        exe = os.path.join(loc_path, "Antigravity.exe")
                                        if os.path.isfile(exe):
                                            return exe
                                except OSError:
                                    pass
                        except OSError:
                            continue
            except OSError:
                continue

    return ""


def _is_valid_host(host: str) -> bool:
    if not host or len(host) > 255:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in host):
        return False
    if any(ch in host for ch in ("@", "/", "?", "#")):
        return False
    # 去掉 IPv6 字面量可能带有的方括号后再校验
    candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        ipaddress.ip_address(candidate)
        return True
    except ValueError:
        pass
    return bool(_HOSTNAME_RE.match(host))


def validate_proxy_settings(
    protocol: str,
    host: str,
    port_str: str,
    no_proxy: str,
) -> Optional[str]:
    if protocol not in VALID_PROTOCOLS:
        return f"不支持的代理协议：{protocol}（仅允许 http 或 socks5）。"
    if not host:
        return "代理主机地址不能为空。"
    if not _is_valid_host(host):
        return "代理主机地址格式无效，请输入合法的 IP 或主机名。"
    try:
        port_num = int(port_str)
    except ValueError:
        port_num = -1
    if not (1 <= port_num <= 65535):
        return "请输入有效的端口号（1-65535）。"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in no_proxy):
        return "排除地址 (NO_PROXY) 不能包含换行或控制字符。"
    return None


def build_child_env(
    base_env: Mapping[str, str],
    enabled: bool,
    protocol: str,
    host: str,
    port: str,
    no_proxy: str,
) -> Dict[str, str]:
    env = dict(base_env)
    if enabled:
        err = validate_proxy_settings(protocol, host, port, no_proxy)
        if err:
            raise ValueError(err)
        proxy_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        proxy_url = f"{protocol}://{proxy_host}:{port}"
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        env["http_proxy"] = proxy_url
        env["https_proxy"] = proxy_url
        env["NO_PROXY"] = no_proxy
        env["no_proxy"] = no_proxy
    else:
        for key in PROXY_ENV_KEYS:
            env.pop(key, None)
    return env


def find_running_pids(exe_path: str) -> List[int]:
    """使用纯 Win32 Toolhelp32 API 查找同名正在运行进程（不含自身）。"""
    target = os.path.basename(exe_path or "").strip().lower()
    if not target:
        return []

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = ctypes.c_bool
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        return []

    self_pid = os.getpid()
    pids: List[int] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            if pid != self_pid and entry.szExeFile.lower() == target:
                pids.append(pid)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    except Exception:
        return []
    finally:
        kernel32.CloseHandle(snapshot)

    return pids


def _send_wm_close_to_pids(pids: Set[int]) -> None:
    if not pids:
        return
    WM_CLOSE = 0x0010
    user32 = ctypes.windll.user32
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.EnumWindows.argtypes = [EnumWindowsProc, ctypes.c_void_p]
    user32.EnumWindows.restype = ctypes.c_bool
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.PostMessageW.restype = ctypes.c_bool

    def callback(hwnd, _lparam) -> bool:
        proc_id = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if int(proc_id.value) in pids:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(callback), 0)
    except Exception:
        pass


def stop_running_processes(
    exe_path: str,
    graceful_timeout: float = 2.5,
    force_timeout: float = 3.0,
) -> Tuple[bool, List[int]]:
    """先通过 WM_CLOSE 请求优雅退出，超时后再调用 TerminateProcess 强制结束。"""
    pids = find_running_pids(exe_path)
    if not pids:
        return True, []

    _send_wm_close_to_pids(set(pids))
    deadline = time.monotonic() + graceful_timeout
    while time.monotonic() < deadline:
        remaining = find_running_pids(exe_path)
        if not remaining:
            return True, []
        time.sleep(0.15)

    remaining = find_running_pids(exe_path)
    if not remaining:
        return True, []

    PROCESS_TERMINATE = 0x0001
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.TerminateProcess.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    for pid in remaining:
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if handle:
            try:
                kernel32.TerminateProcess(handle, 1)
            finally:
                kernel32.CloseHandle(handle)

    deadline = time.monotonic() + force_timeout
    while time.monotonic() < deadline:
        remaining = find_running_pids(exe_path)
        if not remaining:
            return True, []
        time.sleep(0.15)

    final_remaining = find_running_pids(exe_path)
    return len(final_remaining) == 0, final_remaining


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("连接被对端提前关闭")
        buf.extend(chunk)
    return bytes(buf)


def _recv_http_status_code(sock: socket.socket) -> Tuple[Optional[int], str]:
    buf = bytearray()
    while b"\r\n" not in buf and len(buf) < 4096:
        chunk = sock.recv(1024)
        if not chunk:
            break
        buf.extend(chunk)
    if not buf:
        return None, "未收到上游 HTTP 响应"
    first_line = bytes(buf).split(b"\r\n", 1)[0].decode("latin-1", errors="replace").strip()
    m = re.match(r"^HTTP/\d+\.\d+\s+(\d{3})", first_line)
    if not m:
        return None, "响应格式异常"
    return int(m.group(1)), first_line


def test_proxy_connectivity(
    enabled: bool,
    protocol: str,
    host: str,
    port: int,
    timeout: float = 4.0,
    target_host: str = CONNECTIVITY_TEST_HOST,
    target_port: int = CONNECTIVITY_TEST_PORT,
    target_path: str = CONNECTIVITY_TEST_PATH,
) -> ConnectivityResult:
    """零 SSL 依赖的真实代理连通性与延迟探测（支持 HTTP 代理 / SOCKS5 / 直连）。"""
    t0 = time.perf_counter()
    proto = (protocol or "http").strip().lower()
    if enabled and proto not in VALID_PROTOCOLS:
        return ConnectivityResult(ok=False, error=f"不支持的协议: {proto}")

    try:
        if not enabled:
            with socket.create_connection((target_host, target_port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                req = (
                    f"HEAD {target_path} HTTP/1.1\r\n"
                    f"Host: {target_host}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req)
                code, err = _recv_http_status_code(sock)
        elif proto == "http":
            with socket.create_connection((host, port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                req = (
                    f"HEAD http://{target_host}:{target_port}{target_path} HTTP/1.1\r\n"
                    f"Host: {target_host}\r\n"
                    "Proxy-Connection: close\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req)
                code, err = _recv_http_status_code(sock)
        else:
            domain_bytes = target_host.encode("ascii")
            if len(domain_bytes) > 255:
                return ConnectivityResult(ok=False, error="测试域名过长")
            with socket.create_connection((host, port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                # SOCKS5 握手：仅声明无认证方法 0x00
                sock.sendall(b"\x05\x01\x00")
                greeting = _recv_exact(sock, 2)
                if greeting[0] != 0x05:
                    return ConnectivityResult(ok=False, error="非 SOCKS5 代理协议")
                if greeting[1] == 0x02:
                    return ConnectivityResult(ok=False, error="SOCKS5 需要认证")
                if greeting[1] != 0x00:
                    return ConnectivityResult(ok=False, error="SOCKS5 认证方式不兼容")

                # SOCKS5 CONNECT（域名模式 ATYP=0x03）
                connect_req = (
                    b"\x05\x01\x00\x03"
                    + bytes([len(domain_bytes)])
                    + domain_bytes
                    + int(target_port).to_bytes(2, "big")
                )
                sock.sendall(connect_req)
                head = _recv_exact(sock, 4)
                if head[0] != 0x05 or head[1] != 0x00:
                    return ConnectivityResult(ok=False, error=f"SOCKS5 节点连接失败 (code {head[1]})")
                atyp = head[3]
                if atyp == 0x01:
                    _recv_exact(sock, 6)
                elif atyp == 0x03:
                    addr_len = _recv_exact(sock, 1)[0]
                    _recv_exact(sock, addr_len + 2)
                elif atyp == 0x04:
                    _recv_exact(sock, 18)
                else:
                    return ConnectivityResult(ok=False, error="SOCKS5 返回地址类型异常")

                req = (
                    f"HEAD {target_path} HTTP/1.1\r\n"
                    f"Host: {target_host}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req)
                code, err = _recv_http_status_code(sock)

        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        if code is None:
            return ConnectivityResult(ok=False, latency_ms=latency_ms, error=err)
        if 200 <= code < 400:
            return ConnectivityResult(ok=True, latency_ms=latency_ms, status_code=code)
        if code == 407:
            return ConnectivityResult(
                ok=False,
                latency_ms=latency_ms,
                status_code=code,
                error="代理需要认证 (HTTP 407)",
            )
        return ConnectivityResult(
            ok=False,
            latency_ms=latency_ms,
            status_code=code,
            error=f"节点上游异常 (HTTP {code})",
        )
    except socket.timeout:
        return ConnectivityResult(ok=False, error="请求超时（节点可能不可用）")
    except OSError as exc:
        msg = str(exc).strip() or "连接失败"
        if len(msg) > 40:
            msg = msg[:40] + "..."
        return ConnectivityResult(ok=False, error=msg)


def launch_antigravity(
    exe_path: str,
    enabled: bool,
    protocol: str,
    host: str,
    port: str,
    no_proxy: str,
) -> None:
    env = build_child_env(os.environ, enabled, protocol, host, port, no_proxy)
    subprocess.Popen(
        [exe_path],
        cwd=os.path.dirname(exe_path) or None,
        env=env,
        close_fds=True,
    )


def find_agy_cli() -> str:
    which_agy = shutil.which("agy")
    if which_agy and os.path.isfile(which_agy):
        return which_agy

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    user_profile = os.environ.get("USERPROFILE", "")
    program_files = os.environ.get("ProgramFiles", "")

    candidates = [
        os.path.join(local_app_data, r"agy\bin\agy.exe") if local_app_data else "",
        os.path.join(user_profile, r".local\bin\agy.exe") if user_profile else "",
        os.path.join(program_files, r"agy\bin\agy.exe") if program_files else "",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return ""


def _parse_iso_datetime(val: str) -> Optional[datetime]:
    s = (val or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # 兼容超过 6 位的小数秒（如纳秒时间戳）
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def format_window_label(window: str, bucket_id: str) -> str:
    w = (window or "").strip().lower()
    b = (bucket_id or "").strip().lower()
    if any(tok in w for tok in ("5h", "5-hour", "five_hour", "five-hour")) or any(
        tok in b for tok in ("-5h", "_5h", "5-hour", "five_hour")
    ):
        return "5小时"
    if any(tok in w for tok in ("weekly", "7d", "week")) or any(
        tok in b for tok in ("weekly", "-7d", "_7d", "week")
    ):
        return "每周"
    if any(tok in w for tok in ("daily", "24h", "day")) or any(
        tok in b for tok in ("daily", "-24h", "_24h")
    ):
        return "每日"
    return (window or bucket_id or "配额").strip()


def _bucket_sort_key(bucket: QuotaBucket) -> Tuple[int, str]:
    label = format_window_label(bucket.window, bucket.bucket_id)
    if label == "5小时":
        return (0, label)
    if label == "每日":
        return (1, label)
    if label == "每周":
        return (2, label)
    return (3, label)


def format_reset_countdown(
    reset_dt: Optional[datetime],
    now: Optional[datetime] = None,
    remaining_pct: Optional[float] = None,
) -> str:
    if reset_dt is None:
        if remaining_pct is not None and remaining_pct >= 99.9:
            return "满额 · 对话后计时"
        return "刷新时间未知"

    now_local = (now or datetime.now().astimezone()).astimezone()
    reset_local = reset_dt.astimezone()
    delta_sec = int((reset_local - now_local).total_seconds())
    if delta_sec <= 0:
        return "即将刷新"

    if delta_sec < 3600:
        mins = max(1, (delta_sec + 59) // 60)
        rel = f"{mins}分后"
    elif delta_sec < 86400:
        hours = delta_sec // 3600
        mins = (delta_sec % 3600) // 60
        rel = f"{hours}时{mins}分后" if mins > 0 else f"{hours}时后"
    else:
        days = delta_sec // 86400
        hours = (delta_sec % 86400) // 3600
        rel = f"{days}天{hours}时后" if hours > 0 else f"{days}天后"

    if reset_local.date() == now_local.date():
        wall = f"{reset_local:%H:%M}"
    elif reset_local.date() == (now_local.date() + timedelta(days=1)):
        wall = f"明天 {reset_local:%H:%M}"
    else:
        wall = f"{reset_local:%m-%d %H:%M}"
    return f"{rel} ({wall})"


def _to_float(value: object) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_bucket(group_name: str, raw: Mapping[str, object], now_local: datetime) -> Optional[QuotaBucket]:
    bucket_id = str(raw.get("id") or raw.get("bucket_id") or raw.get("name") or "").strip()
    window = str(raw.get("window") or raw.get("period") or raw.get("interval") or "").strip()
    display_group = group_name or str(raw.get("group") or raw.get("model_group") or "模型配额").strip()

    remaining_pct: Optional[float] = None
    rem_frac = _to_float(raw.get("remaining_fraction"))
    if rem_frac is not None:
        remaining_pct = rem_frac * 100.0
    else:
        rem_percent = _to_float(raw.get("remaining_percent"))
        if rem_percent is None:
            rem_percent = _to_float(raw.get("remaining_percentage"))
        if rem_percent is not None:
            remaining_pct = rem_percent
        else:
            used_frac = _to_float(raw.get("used_fraction"))
            if used_frac is not None:
                remaining_pct = (1.0 - used_frac) * 100.0
            else:
                used_pct = _to_float(raw.get("used_percent"))
                if used_pct is not None:
                    remaining_pct = 100.0 - used_pct

    if remaining_pct is not None:
        remaining_pct = max(0.0, min(100.0, remaining_pct))

    reset_dt: Optional[datetime] = None
    for key in ("reset_time", "reset_at", "next_reset_time", "resets_at"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            reset_dt = _parse_iso_datetime(val)
            if reset_dt is not None:
                break
    if reset_dt is None:
        reset_secs = _to_float(raw.get("reset_in_seconds"))
        if reset_secs is not None and reset_secs >= 0:
            reset_dt = now_local + timedelta(seconds=reset_secs)

    raw_note = str(raw.get("description") or raw.get("status") or "").strip()
    if remaining_pct is None and reset_dt is None and not bucket_id and not window:
        return None
    return QuotaBucket(
        group=display_group,
        bucket_id=bucket_id,
        window=window,
        remaining_pct=remaining_pct,
        reset_dt=reset_dt,
        raw_note=raw_note,
    )


def parse_usage_payload(payload: object, now: Optional[datetime] = None) -> UsageSnapshot:
    now_local = (now or datetime.now().astimezone()).astimezone()
    snap = UsageSnapshot(fetched_at=now_local)
    if not isinstance(payload, dict):
        return snap

    data: object = payload
    cmd_obj = payload.get("command")
    if isinstance(cmd_obj, dict) and isinstance(cmd_obj.get("data"), dict):
        data = cmd_obj["data"]
    elif isinstance(payload.get("data"), dict):
        data = payload["data"]

    if not isinstance(data, dict):
        return snap

    for key in ("plan_name", "plan", "tier", "subscription"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            snap.plan_name = val.strip()
            break
        if isinstance(val, dict):
            sub_name = val.get("name") or val.get("display_name") or val.get("tier")
            if isinstance(sub_name, str) and sub_name.strip():
                snap.plan_name = sub_name.strip()
                break

    for key in ("credits", "ai_credits", "remaining_credits"):
        val = data.get(key)
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            snap.credits_text = f"AI 积分余额：{val:g}"
            break
        if isinstance(val, dict):
            bal = val.get("remaining") or val.get("balance") or val.get("available")
            if bal is not None and not isinstance(bal, bool):
                snap.credits_text = f"AI 积分余额：{bal}"
                break
        if isinstance(val, str) and val.strip():
            snap.credits_text = f"AI 积分余额：{val.strip()}"
            break

    groups = data.get("groups")
    if isinstance(groups, list):
        for g in groups:
            if not isinstance(g, dict):
                continue
            g_name = str(g.get("name") or g.get("label") or g.get("id") or "模型配额").strip()
            g_buckets = g.get("buckets")
            if isinstance(g_buckets, list):
                for b in g_buckets:
                    if isinstance(b, dict):
                        parsed = _parse_bucket(g_name, b, now_local)
                        if parsed is not None:
                            snap.buckets.append(parsed)
            else:
                parsed = _parse_bucket(g_name, g, now_local)
                if parsed is not None:
                    snap.buckets.append(parsed)

    if not snap.buckets:
        for list_key in ("buckets", "quotas", "limits"):
            items = data.get(list_key)
            if isinstance(items, list):
                for b in items:
                    if isinstance(b, dict):
                        parsed = _parse_bucket("", b, now_local)
                        if parsed is not None:
                            snap.buckets.append(parsed)
                if snap.buckets:
                    break
            elif isinstance(items, dict):
                for b_key, b_val in items.items():
                    if isinstance(b_val, dict):
                        merged = dict(b_val)
                        merged.setdefault("id", str(b_key))
                        parsed = _parse_bucket("", merged, now_local)
                        if parsed is not None:
                            snap.buckets.append(parsed)
                if snap.buckets:
                    break

    return snap


def _extract_json_from_output(stdout: str) -> Optional[object]:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                continue

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    return None


def _summarize_cli_error(raw_err: str) -> str:
    msg = (raw_err or "").strip()
    low = msg.lower()
    if not msg:
        return "未能从官方 agy CLI 获取到额度数据"
    if any(k in low for k in ("sign in", "login", "unauthenticated", "not authenticated", "auth")):
        return "请先在 agy CLI 中登录账号后再查询额度"
    if any(k in low for k in ("api key", "byok", "gemini_api_key")):
        return "当前为 API Key 模式，官方额度查询仅支持账号登录"
    if any(k in low for k in ("timeout", "timed out", "connection", "proxy", "network", "unreachable")):
        return "网络或代理连接失败，请确认代理已开启后重试"
    first_line = msg.splitlines()[0].strip()
    return first_line[:90] + ("..." if len(first_line) > 90 else "")


def fetch_antigravity_usage(
    enabled: bool,
    protocol: str,
    host: str,
    port: str,
    no_proxy: str,
    agy_path: str = "",
    timeout: float = 18.0,
) -> UsageSnapshot:
    cli = agy_path or find_agy_cli()
    if not cli:
        raise FileNotFoundError("未找到官方 agy CLI，请确认已安装 Antigravity CLI")

    env = build_child_env(os.environ, enabled, protocol, host, port, no_proxy)
    commands = (
        ([cli, "usage", "--json"], "agy usage --json"),
        ([cli, "usage", "--output-format", "json"], "agy usage --output-format json"),
        ([cli, "-p", "/usage", "--output-format", "json"], 'agy -p "/usage" --output-format json'),
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    last_err = ""

    for argv, label in commands:
        try:
            proc = subprocess.run(
                argv,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            last_err = "查询超时，请确认代理连接正常后重试"
            continue
        except OSError as exc:
            raise RuntimeError(f"无法执行 agy CLI：{exc}") from exc

        payload = _extract_json_from_output(proc.stdout)
        if proc.returncode == 0 and payload is not None:
            snap = parse_usage_payload(payload)
            snap.source_cmd = label
            if snap.buckets or snap.plan_name or snap.credits_text:
                return snap
            last_err = "返回数据中未包含配额明细（可能是企业/按量账户）"
            continue

        err_text = (proc.stderr or proc.stdout or "").strip()
        if err_text:
            last_err = _summarize_cli_error(err_text)

    raise RuntimeError(last_err or "未能从官方 agy CLI 获取到额度数据")


def _get_desktop_dir() -> str:
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            raw, _ = winreg.QueryValueEx(key, "Desktop")
            expanded = os.path.expandvars(str(raw))
            if expanded and os.path.isdir(expanded):
                return expanded
    except OSError:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def create_desktop_shortcut(exe_path: str) -> str:
    desktop = _get_desktop_dir()
    lnk_path = os.path.join(desktop, "Antigravity (代理启动).lnk")

    if getattr(sys, "frozen", False):
        target_exe = sys.executable
        target_args = ""
        work_dir = os.path.dirname(sys.executable)
        fallback_icon = sys.executable
    else:
        exe_dir = os.path.dirname(sys.executable)
        pythonw = os.path.join(exe_dir, "pythonw.exe")
        target_exe = pythonw if os.path.isfile(pythonw) else sys.executable
        script_path = os.path.abspath(__file__)
        target_args = f'"{script_path}"'
        work_dir = os.path.dirname(script_path)
        local_ico = os.path.join(work_dir, "app.ico")
        fallback_icon = local_ico if os.path.isfile(local_ico) else sys.executable

    icon_path = exe_path if exe_path and os.path.isfile(exe_path) else fallback_icon

    ps_env = dict(os.environ)
    ps_env["LNK_PATH"] = lnk_path
    ps_env["TARGET_EXE"] = target_exe
    ps_env["TARGET_ARGS"] = target_args
    ps_env["WORK_DIR"] = work_dir
    ps_env["ICON_PATH"] = icon_path

    ps_cmd = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:LNK_PATH); "
        "$sc.TargetPath = $env:TARGET_EXE; "
        "if ($env:TARGET_ARGS) { $sc.Arguments = $env:TARGET_ARGS }; "
        "$sc.WorkingDirectory = $env:WORK_DIR; "
        "$sc.IconLocation = $env:ICON_PATH + ',0'; "
        "$sc.Save()"
    )

    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
        env=ps_env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(err or f"PowerShell 退出码: {result.returncode}")
    return lnk_path


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def extract_gemini_buckets(
    snap: Optional[UsageSnapshot],
) -> Tuple[Optional[QuotaBucket], Optional[QuotaBucket]]:
    """仅提取 Gemini Models 分组下的 (5小时, 每周) 两个余量桶。"""
    if snap is None or not snap.buckets:
        return (None, None)
    b_5h: Optional[QuotaBucket] = None
    b_weekly: Optional[QuotaBucket] = None
    for bucket in snap.buckets:
        haystack = f"{bucket.group} {bucket.bucket_id}".lower()
        if "gemini" not in haystack:
            continue
        win = format_window_label(bucket.window, bucket.bucket_id)
        if win == "5小时" and b_5h is None:
            b_5h = bucket
        elif win == "每周" and b_weekly is None:
            b_weekly = bucket
    return (b_5h, b_weekly)


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint32),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", _POINT),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_size_t,
    ctypes.c_ssize_t,
)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("style", ctypes.c_uint32),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
        ("hIconSm", ctypes.c_void_p),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("hWnd", ctypes.c_void_p),
        ("uID", ctypes.c_uint32),
        ("uFlags", ctypes.c_uint32),
        ("uCallbackMessage", ctypes.c_uint32),
        ("hIcon", ctypes.c_void_p),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", ctypes.c_uint32),
        ("dwStateMask", ctypes.c_uint32),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", ctypes.c_uint32),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", ctypes.c_uint32),
    ]


class Win32TrayIcon:
    """纯 Win32 ctypes 系统托盘图标（零第三方依赖）。"""

    WM_NULL = 0x0000
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_CONTEXTMENU = 0x007B
    WM_USER = 0x0400
    WM_TRAYICON = WM_USER + 20
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205

    NIM_ADD = 0x00000000
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    TPM_RIGHTBUTTON = 0x0002
    TPM_NONOTIFY = 0x0080
    TPM_RETURNCMD = 0x0100

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x00000010
    IDI_APPLICATION = 32512

    ID_SHOW = 1001
    ID_TOGGLE_FLOAT = 1002
    ID_REFRESH = 1003
    ID_EXIT = 1004

    def __init__(
        self,
        tooltip: str,
        on_show,
        on_toggle_float,
        on_refresh,
        on_exit,
        is_float_visible,
    ) -> None:
        self._tooltip = (tooltip or "Antigravity 启动器")[:127]
        self._on_show = on_show
        self._on_toggle_float = on_toggle_float
        self._on_refresh = on_refresh
        self._on_exit = on_exit
        self._is_float_visible = is_float_visible
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._hwnd: Optional[int] = None
        self._running = False
        self._started_ok = False
        self._class_name = f"AntigravityLauncherTray_{os.getpid()}_{id(self)}"
        self._wndproc_ref = None
        self._nid: Optional[_NOTIFYICONDATAW] = None
        self._owned_hicon: Optional[int] = None

    @property
    def active(self) -> bool:
        return bool(self._running and self._started_ok and self._hwnd)

    def start(self, timeout: float = 2.0) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._started_ok
        self._ready.clear()
        self._started_ok = False
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=timeout)
        return self._started_ok

    def stop(self) -> None:
        self._running = False
        hwnd = self._hwnd
        if hwnd:
            try:
                ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), self.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        self._thread = None
        self._hwnd = None

    def _load_icon(self, user32, shell32) -> Tuple[Optional[int], bool]:
        # 返回 (hicon, 是否需要 DestroyIcon)
        if getattr(sys, "frozen", False):
            h_small = ctypes.c_void_p()
            count = shell32.ExtractIconExW(sys.executable, 0, None, ctypes.byref(h_small), 1)
            if count > 0 and h_small.value:
                return (int(h_small.value), True)
        else:
            ico_path = Path(__file__).resolve().parent / "app.ico"
            if ico_path.is_file():
                h = user32.LoadImageW(
                    None,
                    str(ico_path),
                    self.IMAGE_ICON,
                    16,
                    16,
                    self.LR_LOADFROMFILE,
                )
                if h:
                    return (int(h), True)
        h_default = user32.LoadIconW(None, ctypes.c_void_p(self.IDI_APPLICATION))
        return (int(h_default) if h_default else None, False)

    def _run(self) -> None:
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32

        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p

        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = ctypes.c_uint16
        user32.UnregisterClassW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p]
        user32.UnregisterClassW.restype = ctypes.c_bool
        user32.CreateWindowExW.argtypes = [
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        user32.CreateWindowExW.restype = ctypes.c_void_p
        user32.DefWindowProcW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.DestroyWindow.argtypes = [ctypes.c_void_p]
        user32.DestroyWindow.restype = ctypes.c_bool
        user32.PostMessageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        user32.PostMessageW.restype = ctypes.c_bool
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(_MSG),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
        user32.TranslateMessage.restype = ctypes.c_bool
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_bool
        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = ctypes.c_void_p
        user32.AppendMenuW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_size_t,
            ctypes.c_wchar_p,
        ]
        user32.AppendMenuW.restype = ctypes.c_bool
        user32.SetMenuDefaultItem.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
        user32.SetMenuDefaultItem.restype = ctypes.c_bool
        user32.TrackPopupMenu.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = ctypes.c_uint32
        user32.DestroyMenu.argtypes = [ctypes.c_void_p]
        user32.DestroyMenu.restype = ctypes.c_bool
        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = ctypes.c_bool
        user32.LoadImageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.LoadIconW.restype = ctypes.c_void_p
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        user32.DestroyIcon.restype = ctypes.c_bool

        shell32.ExtractIconExW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_uint32,
        ]
        shell32.ExtractIconExW.restype = ctypes.c_uint32
        shell32.Shell_NotifyIconW.argtypes = [ctypes.c_uint32, ctypes.POINTER(_NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = ctypes.c_bool

        def show_context_menu(hwnd_val: int) -> None:
            menu = user32.CreatePopupMenu()
            if not menu:
                return
            try:
                user32.AppendMenuW(menu, self.MF_STRING, self.ID_SHOW, "显示主窗口")
                float_label = "隐藏 Gemini 悬浮窗" if self._is_float_visible() else "显示 Gemini 悬浮窗"
                user32.AppendMenuW(menu, self.MF_STRING, self.ID_TOGGLE_FLOAT, float_label)
                user32.AppendMenuW(menu, self.MF_STRING, self.ID_REFRESH, "立即刷新 Gemini 额度")
                user32.AppendMenuW(menu, self.MF_SEPARATOR, 0, None)
                user32.AppendMenuW(menu, self.MF_STRING, self.ID_EXIT, "彻底退出")
                user32.SetMenuDefaultItem(menu, self.ID_SHOW, 0)

                pt = _POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(ctypes.c_void_p(hwnd_val))
                cmd = user32.TrackPopupMenu(
                    menu,
                    self.TPM_RIGHTBUTTON | self.TPM_NONOTIFY | self.TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    ctypes.c_void_p(hwnd_val),
                    None,
                )
                user32.PostMessageW(ctypes.c_void_p(hwnd_val), self.WM_NULL, 0, 0)
            finally:
                user32.DestroyMenu(menu)

            if cmd == self.ID_SHOW:
                self._on_show()
            elif cmd == self.ID_TOGGLE_FLOAT:
                self._on_toggle_float()
            elif cmd == self.ID_REFRESH:
                self._on_refresh()
            elif cmd == self.ID_EXIT:
                self._on_exit()

        def wndproc(hwnd_ptr, msg: int, wparam: int, lparam: int) -> int:
            if msg == self.WM_TRAYICON:
                event = lparam & 0xFFFF
                if event in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                    self._on_show()
                    return 0
                if event in (self.WM_RBUTTONUP, self.WM_CONTEXTMENU):
                    show_context_menu(hwnd_ptr)
                    return 0
            elif msg == self.WM_CLOSE:
                user32.DestroyWindow(ctypes.c_void_p(hwnd_ptr))
                return 0
            elif msg == self.WM_DESTROY:
                if self._nid is not None:
                    shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(self._nid))
                    self._nid = None
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(ctypes.c_void_p(hwnd_ptr), msg, wparam, lparam))

        hinst = kernel32.GetModuleHandleW(None)
        self._wndproc_ref = _WNDPROC(wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name

        registered = False
        try:
            atom = user32.RegisterClassExW(ctypes.byref(wc))
            if not atom:
                self._ready.set()
                return
            registered = True

            hwnd = user32.CreateWindowExW(
                0,
                self._class_name,
                "AntigravityLauncherTray",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                self._ready.set()
                return
            self._hwnd = int(hwnd)

            hicon, owned = self._load_icon(user32, shell32)
            self._owned_hicon = hicon if owned else None

            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = ctypes.c_void_p(self._hwnd)
            nid.uID = 1
            nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
            nid.uCallbackMessage = self.WM_TRAYICON
            nid.hIcon = ctypes.c_void_p(hicon) if hicon else None
            nid.szTip = self._tooltip
            self._nid = nid

            self._started_ok = bool(shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid)))
            self._ready.set()
            if not self._started_ok:
                user32.DestroyWindow(ctypes.c_void_p(self._hwnd))
                return

            msg_buf = _MSG()
            while user32.GetMessageW(ctypes.byref(msg_buf), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg_buf))
                user32.DispatchMessageW(ctypes.byref(msg_buf))
        except Exception:
            self._started_ok = False
            self._ready.set()
        finally:
            if self._nid is not None:
                try:
                    shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(self._nid))
                except Exception:
                    pass
                self._nid = None
            if self._owned_hicon:
                try:
                    user32.DestroyIcon(ctypes.c_void_p(self._owned_hicon))
                except Exception:
                    pass
                self._owned_hicon = None
            if registered:
                try:
                    user32.UnregisterClassW(self._class_name, hinst)
                except Exception:
                    pass
            self._hwnd = None
            self._running = False


class GeminiFloatWindow:
    """仿流量悬浮窗的圆角半透明 Gemini 余量悬浮窗（无圆点、拖动、贴边自动隐藏、悬停显现）。"""

    SNAP_THRESHOLD = 20
    PEEK_PX = 8
    HOVER_PAD_PX = 4
    POLL_INTERVAL_MS = 120
    CORNER_RADIUS = 8
    TRANS_COLOR = "#FF00FE"
    BG_COLOR = "#F8FAFC"
    BORDER_COLOR = "#CBD5E1"
    FONT_FAMILY = "Microsoft YaHei UI"

    def __init__(
        self,
        master: tk.Tk,
        x: Optional[int],
        y: Optional[int],
        dock: str,
        opacity_pct: int = DEFAULT_FLOAT_OPACITY,
        on_pos_changed=None,
        on_refresh=None,
        on_show_main=None,
        on_hide_float=None,
        on_exit=None,
    ) -> None:
        self._master = master
        self._on_pos_changed = on_pos_changed
        self._on_refresh = on_refresh
        self._on_show_main = on_show_main
        self._on_hide_float = on_hide_float
        self._on_exit = on_exit

        self._dock = dock if dock in _VALID_FLOAT_DOCKS else "right"
        self._tucked = False
        self._dragging = False
        self._drag_off_x = 0
        self._drag_off_y = 0
        self._hide_timer_id: Optional[str] = None
        self._poll_timer_id: Optional[str] = None
        self._menu_open = False
        self._initial_grace_until = time.monotonic() + 2.5
        self._alive = True
        self._text_5h = "--"
        self._color_5h = "#64748B"
        self._text_wk = "--"
        self._color_wk = "#64748B"

        clamped_pct = max(MIN_FLOAT_OPACITY, min(MAX_FLOAT_OPACITY, int(opacity_pct)))
        self._opacity_pct = clamped_pct
        self._alpha_active = clamped_pct / 100.0
        self._alpha_tucked = max(0.25, self._alpha_active * 0.65)

        win = tk.Toplevel(master)
        self.win = win
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", self._alpha_active)
        win.configure(bg=self.TRANS_COLOR)
        try:
            win.attributes("-transparentcolor", self.TRANS_COLOR)
        except tk.TclError:
            pass

        self._font_label = tkfont.Font(root=win, family=self.FONT_FAMILY, size=8)
        self._font_val = tkfont.Font(root=win, family=self.FONT_FAMILY, size=8, weight="bold")
        self._pad_x = 9
        self._pad_y = 5
        self._col_gap = 8
        self._row_gap = 2
        self._label_w = max(self._font_label.measure("5时"), self._font_label.measure("每周"))
        self._val_w = max(self._font_val.measure("100%"), self._font_val.measure("--"))
        self._row_h = max(self._font_label.metrics("linespace"), self._font_val.metrics("linespace"))
        self._cw = self._pad_x * 2 + self._label_w + self._col_gap + self._val_w
        self._ch = self._pad_y * 2 + self._row_h * 2 + self._row_gap

        self._canvas = tk.Canvas(
            win,
            width=self._cw,
            height=self._ch,
            bg=self.TRANS_COLOR,
            highlightthickness=0,
            bd=0,
            cursor="fleur",
        )
        self._canvas.pack()
        self._redraw()

        # 右键菜单
        self._menu = tk.Menu(win, tearoff=0)
        self._menu.add_command(label="立即刷新额度", command=self._on_refresh)
        self._menu.add_command(label="显示主窗口", command=self._on_show_main)
        self._menu.add_command(label="关闭悬浮窗", command=self._on_hide_float)
        self._menu.add_separator()
        self._menu.add_command(label="彻底退出", command=self._on_exit)

        for w in (win, self._canvas):
            w.bind("<ButtonPress-1>", self._on_drag_start)
            w.bind("<B1-Motion>", self._on_drag_move)
            w.bind("<ButtonRelease-1>", self._on_drag_end)
            w.bind("<Double-Button-1>", lambda _e: self._on_show_main())
            w.bind("<Button-3>", self._on_right_click)
            w.bind("<Enter>", self._on_enter)
            w.bind("<Motion>", self._on_enter)
            w.bind("<Leave>", self._on_leave)

        # 定位并显示
        win.update_idletasks()
        fw = self._cw
        fh = self._ch
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        if x is None or y is None:
            x = sw - fw
            y = max(40, int(sh * 0.62))
            self._dock = "right"
        else:
            x = max(0, min(int(x), max(0, sw - fw)))
            y = max(0, min(int(y), max(0, sh - fh - 40)))
        self._anchor_x = x
        self._anchor_y = y
        self._move_window(x, y)
        win.deiconify()
        self._move_window(x, y)

        if self._dock and "--smoke-test" not in sys.argv:
            self._schedule_tuck(delay_ms=2500)
        if "--smoke-test" not in sys.argv:
            self._start_edge_poll()

    def _draw_rounded_card(self, c: tk.Canvas, w: int, h: int, r: int) -> None:
        x1, y1, x2, y2 = 0, 0, w - 1, h - 1
        d = r * 2
        bg = self.BG_COLOR
        bd = self.BORDER_COLOR
        # 填充圆角矩形内部
        c.create_rectangle(x1 + r, y1, x2 - r, y2, fill=bg, outline="")
        c.create_rectangle(x1, y1 + r, x2, y2 - r, fill=bg, outline="")
        c.create_oval(x1, y1, x1 + d, y1 + d, fill=bg, outline="")
        c.create_oval(x2 - d, y1, x2, y1 + d, fill=bg, outline="")
        c.create_oval(x1, y2 - d, x1 + d, y2, fill=bg, outline="")
        c.create_oval(x2 - d, y2 - d, x2, y2, fill=bg, outline="")
        # 1px 圆角边框
        c.create_arc(x1, y1, x1 + d, y1 + d, start=90, extent=90, style="arc", outline=bd, width=1)
        c.create_arc(x2 - d, y1, x2, y1 + d, start=0, extent=90, style="arc", outline=bd, width=1)
        c.create_arc(x2 - d, y2 - d, x2, y2, start=270, extent=90, style="arc", outline=bd, width=1)
        c.create_arc(x1, y2 - d, x1 + d, y2, start=180, extent=90, style="arc", outline=bd, width=1)
        c.create_line(x1 + r, y1, x2 - r, y1, fill=bd, width=1)
        c.create_line(x1 + r, y2, x2 - r, y2, fill=bd, width=1)
        c.create_line(x1, y1 + r, x1, y2 - r, fill=bd, width=1)
        c.create_line(x2, y1 + r, x2, y2 - r, fill=bd, width=1)

    def _redraw(self) -> None:
        if not self._alive:
            return
        try:
            c = self._canvas
            c.delete("all")

            # 贴边收起时绘制实心把手（无透明圆角空洞，确保鼠标划过必能命中并显现）
            if self._tucked and self._dock:
                if self._dock == "right":
                    c.create_rectangle(0, 0, self.PEEK_PX + 2, self._ch, fill=self.BG_COLOR, outline="")
                    c.create_rectangle(0, 0, 4, self._ch, fill="#2563EB", outline="")
                elif self._dock == "left":
                    sx = max(0, self._cw - self.PEEK_PX - 2)
                    c.create_rectangle(sx, 0, self._cw, self._ch, fill=self.BG_COLOR, outline="")
                    c.create_rectangle(self._cw - 4, 0, self._cw, self._ch, fill="#2563EB", outline="")
                elif self._dock == "top":
                    sy = max(0, self._ch - self.PEEK_PX - 2)
                    c.create_rectangle(0, sy, self._cw, self._ch, fill=self.BG_COLOR, outline="")
                    c.create_rectangle(0, self._ch - 4, self._cw, self._ch, fill="#2563EB", outline="")
                return

            self._draw_rounded_card(c, self._cw, self._ch, self.CORNER_RADIUS)

            y1_mid = self._pad_y + self._row_h / 2
            y2_mid = self._pad_y + self._row_h + self._row_gap + self._row_h / 2
            x_left = self._pad_x
            x_right = self._cw - self._pad_x

            c.create_text(
                x_left, y1_mid, text="5时", anchor="w", fill="#475569", font=self._font_label
            )
            c.create_text(
                x_right, y1_mid, text=self._text_5h, anchor="e", fill=self._color_5h, font=self._font_val
            )
            c.create_text(
                x_left, y2_mid, text="每周", anchor="w", fill="#475569", font=self._font_label
            )
            c.create_text(
                x_right, y2_mid, text=self._text_wk, anchor="e", fill=self._color_wk, font=self._font_val
            )
        except tk.TclError:
            pass

    @staticmethod
    def _color_for_pct(pct: Optional[float]) -> str:
        if pct is None:
            return "#64748B"
        if pct >= 50.0:
            return "#16A34A"
        if pct >= 20.0:
            return "#D97706"
        return "#DC2626"

    def set_opacity(self, opacity_pct: int) -> None:
        if not self._alive:
            return
        clamped = max(MIN_FLOAT_OPACITY, min(MAX_FLOAT_OPACITY, int(opacity_pct)))
        self._opacity_pct = clamped
        self._alpha_active = clamped / 100.0
        self._alpha_tucked = max(0.25, self._alpha_active * 0.65)
        try:
            self.win.attributes("-alpha", self._alpha_tucked if self._tucked else self._alpha_active)
        except tk.TclError:
            pass

    def update_quota(
        self,
        b_5h: Optional[QuotaBucket],
        b_weekly: Optional[QuotaBucket],
    ) -> None:
        if not self._alive:
            return
        pct_5h = b_5h.remaining_pct if b_5h is not None else None
        pct_wk = b_weekly.remaining_pct if b_weekly is not None else None
        self._color_5h = self._color_for_pct(pct_5h)
        self._text_5h = "--" if pct_5h is None else f"{pct_5h:.0f}%"
        self._color_wk = self._color_for_pct(pct_wk)
        self._text_wk = "--" if pct_wk is None else f"{pct_wk:.0f}%"
        self._redraw()

    def _move_window(self, x: int, y: int) -> None:
        if not self._alive:
            return
        try:
            # Tk geometry 同步内部状态（兼容负数偏移）
            x_str = f"+{x}" if x >= 0 else str(x)
            y_str = f"+{y}" if y >= 0 else str(y)
            self.win.geometry(f"{self._cw}x{self._ch}{x_str}{y_str}")
        except tk.TclError:
            pass
        try:
            # Win32 SetWindowPos 确保负坐标和置顶 Z 序始终生效且不抢焦点
            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            user32.GetAncestor.restype = ctypes.c_void_p
            user32.SetWindowPos.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint32,
            ]
            user32.SetWindowPos.restype = ctypes.c_bool
            HWND_TOPMOST = ctypes.c_void_p(-1)
            SWP_NOSIZE = 0x0001
            SWP_NOACTIVATE = 0x0010
            GA_ROOT = 2
            raw_id = self.win.winfo_id()
            top_hwnd = user32.GetAncestor(ctypes.c_void_p(raw_id), GA_ROOT) or raw_id
            user32.SetWindowPos(
                ctypes.c_void_p(top_hwnd),
                HWND_TOPMOST,
                int(x),
                int(y),
                int(self._cw),
                int(self._ch),
                SWP_NOSIZE | SWP_NOACTIVATE,
            )
        except Exception:
            pass

    def _cancel_hide_timer(self) -> None:
        if self._hide_timer_id is not None:
            try:
                self.win.after_cancel(self._hide_timer_id)
            except tk.TclError:
                pass
            self._hide_timer_id = None

    def _cancel_poll_timer(self) -> None:
        if self._poll_timer_id is not None:
            try:
                self.win.after_cancel(self._poll_timer_id)
            except tk.TclError:
                pass
            self._poll_timer_id = None

    def _start_edge_poll(self) -> None:
        self._cancel_poll_timer()
        if not self._alive or "--smoke-test" in sys.argv:
            return
        try:
            self._poll_timer_id = self.win.after(self.POLL_INTERVAL_MS, self._poll_edge_hover)
        except tk.TclError:
            self._poll_timer_id = None

    def _is_pointer_in_tucked_zone(self, px: int, py: int) -> bool:
        if not self._dock:
            return False
        pad = self.HOVER_PAD_PX
        try:
            sw = self.win.winfo_screenwidth()
        except tk.TclError:
            return False
        if self._dock == "right":
            return (
                px >= sw - self.PEEK_PX - pad
                and (self._anchor_y - pad) <= py <= (self._anchor_y + self._ch + pad)
            )
        if self._dock == "left":
            return (
                px <= self.PEEK_PX + pad
                and (self._anchor_y - pad) <= py <= (self._anchor_y + self._ch + pad)
            )
        if self._dock == "top":
            return (
                py <= self.PEEK_PX + pad
                and (self._anchor_x - pad) <= px <= (self._anchor_x + self._cw + pad)
            )
        return False

    def _is_pointer_in_revealed_zone(self, px: int, py: int) -> bool:
        pad = 2
        return (
            (self._anchor_x - pad) <= px <= (self._anchor_x + self._cw + pad)
            and (self._anchor_y - pad) <= py <= (self._anchor_y + self._ch + pad)
        )

    def _poll_edge_hover(self) -> None:
        self._poll_timer_id = None
        if not self._alive:
            return
        try:
            if self._dock and not self._dragging and not self._menu_open:
                px, py = self.win.winfo_pointerxy()
                if self._tucked:
                    if self._is_pointer_in_tucked_zone(px, py):
                        self._cancel_hide_timer()
                        self._reveal()
                else:
                    if self._is_pointer_in_revealed_zone(px, py):
                        self._cancel_hide_timer()
                    elif (
                        time.monotonic() >= self._initial_grace_until
                        and self._hide_timer_id is None
                    ):
                        self._schedule_tuck(delay_ms=400)
        except tk.TclError:
            return
        self._start_edge_poll()

    def _schedule_tuck(self, delay_ms: int = 400) -> None:
        self._cancel_hide_timer()
        if not self._alive or not self._dock or self._dragging or self._menu_open:
            return
        try:
            self._hide_timer_id = self.win.after(delay_ms, self._maybe_tuck)
        except tk.TclError:
            self._hide_timer_id = None

    def _pointer_inside(self) -> bool:
        try:
            px, py = self.win.winfo_pointerxy()
            if self._tucked:
                return self._is_pointer_in_tucked_zone(px, py)
            return self._is_pointer_in_revealed_zone(px, py)
        except tk.TclError:
            return False

    def _maybe_tuck(self) -> None:
        self._hide_timer_id = None
        if not self._alive or not self._dock or self._dragging or self._menu_open:
            return
        if self._pointer_inside():
            return
        self._tuck()

    def _tuck(self) -> None:
        if not self._alive or not self._dock:
            return
        try:
            self.win.update_idletasks()
            fw = max(1, self._cw)
            fh = max(1, self._ch)
            sw = self.win.winfo_screenwidth()
            tx = self._anchor_x
            ty = self._anchor_y
            if self._dock == "left":
                tx = -(fw - self.PEEK_PX)
            elif self._dock == "right":
                tx = sw - self.PEEK_PX
            elif self._dock == "top":
                ty = -(fh - self.PEEK_PX)
            self._tucked = True
            self._redraw()
            self._move_window(tx, ty)
            self.win.attributes("-alpha", self._alpha_tucked)
        except tk.TclError:
            pass

    def _reveal(self) -> None:
        if not self._alive:
            return
        try:
            self._tucked = False
            self._redraw()
            self._move_window(self._anchor_x, self._anchor_y)
            self.win.attributes("-alpha", self._alpha_active)
            self.win.lift()
        except tk.TclError:
            pass

    def _on_enter(self, _event=None) -> None:
        self._cancel_hide_timer()
        if self._tucked:
            self._reveal()

    def _on_leave(self, _event=None) -> None:
        if self._dock and not self._dragging and not self._menu_open:
            if time.monotonic() >= self._initial_grace_until:
                self._schedule_tuck(delay_ms=400)

    def _on_drag_start(self, event) -> None:
        self._cancel_hide_timer()
        if self._tucked:
            self._reveal()
        self._dragging = True
        self._drag_off_x = event.x_root - self.win.winfo_x()
        self._drag_off_y = event.y_root - self.win.winfo_y()

    def _on_drag_move(self, event) -> None:
        if not self._dragging or not self._alive:
            return
        nx = event.x_root - self._drag_off_x
        ny = event.y_root - self._drag_off_y
        self._move_window(nx, ny)

    def _on_drag_end(self, _event=None) -> None:
        if not self._dragging or not self._alive:
            return
        self._dragging = False
        try:
            self.win.update_idletasks()
            x = self.win.winfo_x()
            y = self.win.winfo_y()
            fw = self._cw
            fh = self._ch
            sw = self.win.winfo_screenwidth()
            sh = self.win.winfo_screenheight()

            dock = ""
            if x <= self.SNAP_THRESHOLD:
                x = 0
                dock = "left"
            elif x + fw >= sw - self.SNAP_THRESHOLD:
                x = sw - fw
                dock = "right"
            elif y <= self.SNAP_THRESHOLD:
                y = 0
                dock = "top"

            y = max(0, min(y, max(0, sh - fh - 40)))
            x = max(0, min(x, max(0, sw - fw)))
            self._dock = dock
            self._anchor_x = x
            self._anchor_y = y
            self._tucked = False
            self._initial_grace_until = time.monotonic() + 1.0
            self._redraw()
            self._move_window(x, y)
            self.win.attributes("-alpha", self._alpha_active)
            if self._on_pos_changed:
                self._on_pos_changed(x, y, dock)
        except tk.TclError:
            pass

    def _on_right_click(self, event) -> None:
        self._cancel_hide_timer()
        self._menu_open = True
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu_open = False
            try:
                self._menu.grab_release()
            except tk.TclError:
                pass

    def destroy(self) -> None:
        self._alive = False
        self._cancel_hide_timer()
        self._cancel_poll_timer()
        try:
            self.win.destroy()
        except tk.TclError:
            pass


class ToggleSwitch(tk.Canvas):
    """自定义圆角胶囊开关控件。"""

    def __init__(
        self,
        master: tk.Misc,
        variable: tk.BooleanVar,
        command=None,
        bg: str = "#F8FAFC",
    ) -> None:
        super().__init__(
            master,
            width=44,
            height=24,
            bg=bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._var = variable
        self._command = command
        self.bind("<Button-1>", self._on_click)
        self._var.trace_add("write", lambda *_: self._draw())
        self._draw()

    def _on_click(self, _event=None) -> None:
        self._var.set(not self._var.get())
        if self._command:
            self._command()

    def _draw(self) -> None:
        self.delete("all")
        on = bool(self._var.get())
        track_color = "#2563EB" if on else "#CBD5E1"
        # 圆角胶囊背景
        self.create_oval(1, 1, 23, 23, fill=track_color, outline=track_color)
        self.create_oval(21, 1, 43, 23, fill=track_color, outline=track_color)
        self.create_rectangle(12, 1, 32, 23, fill=track_color, outline=track_color)
        # 圆形滑块
        if on:
            self.create_oval(23, 3, 41, 21, fill="#FFFFFF", outline="#E2E8F0")
        else:
            self.create_oval(3, 3, 21, 21, fill="#FFFFFF", outline="#CBD5E1")


class LauncherApp:
    FONT_FAMILY = "Microsoft YaHei UI"

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Antigravity 启动器")
        self.root.configure(bg="#FFFFFF")
        self.root.resizable(False, False)

        # 设置图标（打包后直接复用 exe 内嵌图标，源码运行时复用同目录 app.ico）
        if getattr(sys, "frozen", False):
            try:
                self.root.iconbitmap(sys.executable)
            except Exception:
                pass
        else:
            ico_path = Path(__file__).resolve().parent / "app.ico"
            if ico_path.is_file():
                try:
                    self.root.iconbitmap(str(ico_path))
                except Exception:
                    pass

        self._check_seq = 0
        self._usage_seq = 0
        self._startup_usage_triggered = False
        self._restarting = False
        self._usage_countdown_items: List[Tuple[tk.Label, QuotaBucket]] = []
        self._usage_timer_id: Optional[str] = None
        self._float_refresh_timer_id: Optional[str] = None
        self._last_snapshot: Optional[UsageSnapshot] = None
        self._float_win: Optional[GeminiFloatWindow] = None
        self._tray: Optional[Win32TrayIcon] = None
        self._suppress_port_trace = False
        self._advanced_open = False
        self._running_bar_visible = False
        self._alive = True
        self._agy_path = ""
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close_btn)

        # 读取配置并自动定位程序路径
        cfg = load_config()
        if not cfg.ExePath or not os.path.isfile(cfg.ExePath):
            found = find_antigravity_exe()
            if found:
                cfg.ExePath = found

        self._float_x: Optional[int] = cfg.FloatX
        self._float_y: Optional[int] = cfg.FloatY
        self._float_dock: str = cfg.FloatDock

        self.var_enabled = tk.BooleanVar(value=cfg.Enabled)
        self.var_proto = tk.StringVar(value="socks5" if cfg.Protocol == "socks5" else "http")
        self.var_host = tk.StringVar(value=cfg.Host or "127.0.0.1")
        self.var_port = tk.StringVar(value=cfg.Port or "7890")
        self.var_no_proxy = tk.StringVar(value=cfg.NoProxy or "localhost,127.0.0.1")
        self.var_exe = tk.StringVar(value=cfg.ExePath or "")
        self.var_auto_query_usage = tk.BooleanVar(value=cfg.AutoQueryUsage)
        self.var_float_window = tk.BooleanVar(value=cfg.ShowFloatWindow)
        self.var_float_opacity = tk.StringVar(value=str(cfg.FloatOpacity))
        self.var_float_refresh_min = tk.StringVar(value=str(cfg.FloatRefreshMinutes))

        self._configure_styles()
        self._build_ui()

        self.var_port.trace_add("write", self._on_port_changed)
        self.var_proto.trace_add("write", self._on_proto_changed)
        self.var_exe.trace_add("write", lambda *_: self._refresh_running_banner())
        self.var_float_opacity.trace_add("write", self._on_opacity_trace)
        self.root.bind("<Return>", lambda _e: self._on_launch())

        self._update_enabled_state()
        self._refresh_running_banner()
        self._center_window()
        if self.var_float_window.get() and "--smoke-test" not in sys.argv:
            self._open_float_window()
        self._trigger_check(auto_fallback=True)

    def _get_float_opacity(self) -> int:
        try:
            val = int(self.var_float_opacity.get().strip())
        except ValueError:
            return DEFAULT_FLOAT_OPACITY
        return max(MIN_FLOAT_OPACITY, min(MAX_FLOAT_OPACITY, val))

    def _get_float_refresh_minutes(self) -> int:
        try:
            val = int(self.var_float_refresh_min.get().strip())
        except ValueError:
            return DEFAULT_FLOAT_REFRESH_MIN
        return max(MIN_FLOAT_REFRESH_MIN, min(MAX_FLOAT_REFRESH_MIN, val))

    def _on_opacity_trace(self, *_args) -> None:
        if not self._alive or self._float_win is None:
            return
        try:
            val = int(self.var_float_opacity.get().strip())
        except ValueError:
            return
        if MIN_FLOAT_OPACITY <= val <= MAX_FLOAT_OPACITY:
            self._float_win.set_opacity(val)

    def _on_float_settings_changed(self, _event=None) -> None:
        opacity = self._get_float_opacity()
        ref_min = self._get_float_refresh_minutes()
        self.var_float_opacity.set(str(opacity))
        self.var_float_refresh_min.set(str(ref_min))
        if self._float_win is not None:
            self._float_win.set_opacity(opacity)
            self._schedule_float_refresh()
        save_config(self._current_config())

    def _current_config(self) -> LauncherConfig:
        return LauncherConfig(
            Enabled=bool(self.var_enabled.get()),
            Protocol=(self.var_proto.get().strip() or "http").lower(),
            Host=self.var_host.get().strip(),
            Port=self.var_port.get().strip(),
            NoProxy=self.var_no_proxy.get().strip(),
            ExePath=self.var_exe.get().strip(),
            AutoQueryUsage=bool(self.var_auto_query_usage.get()),
            ShowFloatWindow=bool(self.var_float_window.get()),
            FloatX=self._float_x,
            FloatY=self._float_y,
            FloatDock=self._float_dock,
            FloatOpacity=self._get_float_opacity(),
            FloatRefreshMinutes=self._get_float_refresh_minutes(),
        )

    def _ensure_tray_icon(self) -> bool:
        if "--smoke-test" in sys.argv:
            return False
        if self._tray is not None and self._tray.active:
            return True
        if self._tray is None:
            self._tray = Win32TrayIcon(
                tooltip="Antigravity 启动器（点击显示 / 右键菜单）",
                on_show=lambda: self._dispatch_ui(self._show_from_tray),
                on_toggle_float=lambda: self._dispatch_ui(self._toggle_float_from_tray),
                on_refresh=lambda: self._dispatch_ui(self._refresh_usage_async),
                on_exit=lambda: self._dispatch_ui(self._exit_app),
                is_float_visible=lambda: self._float_win is not None,
            )
        return self._tray.start()

    def _dispatch_ui(self, fn) -> None:
        if not self._alive:
            return
        try:
            self.root.after(0, lambda: fn() if self._alive else None)
        except tk.TclError:
            pass

    def _hide_to_tray(self) -> None:
        if not self._alive:
            return
        if self._ensure_tray_icon():
            try:
                self.root.withdraw()
            except tk.TclError:
                pass
        else:
            # 托盘不可用时退回最小化到任务栏，确保用户仍能找回窗口
            try:
                self.root.iconify()
            except tk.TclError:
                pass

    def _show_from_tray(self) -> None:
        if not self._alive:
            return
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.focus_force()
            self._refresh_running_banner()
        except tk.TclError:
            pass

    def _on_window_close_btn(self) -> None:
        self._exit_app()

    def _exit_app(self) -> None:
        self._alive = False
        if self._usage_timer_id is not None:
            try:
                self.root.after_cancel(self._usage_timer_id)
            except tk.TclError:
                pass
            self._usage_timer_id = None
        if self._float_refresh_timer_id is not None:
            try:
                self.root.after_cancel(self._float_refresh_timer_id)
            except tk.TclError:
                pass
            self._float_refresh_timer_id = None
        if self._float_win is not None:
            self._float_win.destroy()
            self._float_win = None
        if self._tray is not None:
            self._tray.stop()
            self._tray = None
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _on_close(self) -> None:
        self._exit_app()

    def _on_float_pos_changed(self, x: int, y: int, dock: str) -> None:
        self._float_x = x
        self._float_y = y
        self._float_dock = dock
        save_config(self._current_config())

    def _open_float_window(self) -> None:
        if not self._alive:
            return
        if self._float_win is None:
            self._float_win = GeminiFloatWindow(
                self.root,
                x=self._float_x,
                y=self._float_y,
                dock=self._float_dock,
                opacity_pct=self._get_float_opacity(),
                on_pos_changed=self._on_float_pos_changed,
                on_refresh=self._refresh_usage_async,
                on_show_main=self._show_from_tray,
                on_hide_float=self._close_float_from_menu,
                on_exit=self._exit_app,
            )
            b_5h, b_wk = extract_gemini_buckets(self._last_snapshot)
            self._float_win.update_quota(b_5h, b_wk)
        self._schedule_float_refresh()
        if "--smoke-test" not in sys.argv:
            stale = (
                self._last_snapshot is None
                or self._last_snapshot.fetched_at is None
                or (datetime.now().astimezone() - self._last_snapshot.fetched_at).total_seconds() > 120
            )
            if stale:
                self._refresh_usage_async()

    def _close_float_window(self) -> None:
        if self._float_refresh_timer_id is not None:
            try:
                self.root.after_cancel(self._float_refresh_timer_id)
            except tk.TclError:
                pass
            self._float_refresh_timer_id = None
        if self._float_win is not None:
            self._float_win.destroy()
            self._float_win = None

    def _close_float_from_menu(self) -> None:
        self.var_float_window.set(False)
        self._on_float_toggle()

    def _toggle_float_from_tray(self) -> None:
        self.var_float_window.set(not self.var_float_window.get())
        self._on_float_toggle()

    def _on_float_toggle(self) -> None:
        show = bool(self.var_float_window.get())
        save_config(self._current_config())
        if show:
            self._open_float_window()
        else:
            self._close_float_window()

    def _schedule_float_refresh(self) -> None:
        if self._float_refresh_timer_id is not None:
            try:
                self.root.after_cancel(self._float_refresh_timer_id)
            except tk.TclError:
                pass
            self._float_refresh_timer_id = None
        if not self._alive or self._float_win is None or "--smoke-test" in sys.argv:
            return
        try:
            interval_ms = self._get_float_refresh_minutes() * 60 * 1000
            self._float_refresh_timer_id = self.root.after(
                interval_ms, self._on_float_periodic_refresh
            )
        except tk.TclError:
            self._float_refresh_timer_id = None

    def _on_float_periodic_refresh(self) -> None:
        self._float_refresh_timer_id = None
        if not self._alive or self._float_win is None:
            return
        self._refresh_usage_async()
        self._schedule_float_refresh()

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(
            "Proto.TCombobox",
            fieldbackground="#FFFFFF",
            background="#F1F5F9",
            foreground="#1E293B",
            bordercolor="#CBD5E1",
            arrowcolor="#475569",
            padding=4,
        )

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg="#FFFFFF", padx=16, pady=10)
        container.pack(fill="both", expand=True)

        # 顶部标题区
        header = tk.Frame(container, bg="#FFFFFF")
        header.pack(fill="x", pady=(0, 8))

        title_box = tk.Frame(header, bg="#FFFFFF")
        title_box.pack(side="left")
        tk.Label(
            title_box,
            text="Antigravity 启动器",
            bg="#FFFFFF",
            fg="#0F172A",
            font=(self.FONT_FAMILY, 11, "bold"),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            title_box,
            text="独立代理注入 · 免开全局 TUN",
            bg="#FFFFFF",
            fg="#64748B",
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        ).pack(side="left", padx=(8, 0), pady=(2, 0))

        tk.Button(
            header,
            text="后台运行",
            command=self._hide_to_tray,
            bg="#F1F5F9",
            fg="#475569",
            activebackground="#E2E8F0",
            activeforeground="#0F172A",
            relief="flat",
            bd=0,
            padx=9,
            pady=3,
            font=(self.FONT_FAMILY, 8),
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            cursor="hand2",
        ).pack(side="right")

        # 状态提示条
        self.status_frame = tk.Frame(
            container,
            bg="#F0FDF4",
            highlightbackground="#BBF7D0",
            highlightthickness=1,
            padx=10,
            pady=5,
        )
        self.status_frame.pack(fill="x", pady=(0, 8))

        self.status_dot_canvas = tk.Canvas(
            self.status_frame, width=10, height=10, bg="#F0FDF4", highlightthickness=0
        )
        self.status_dot_canvas.pack(side="left", padx=(0, 8))
        self.status_dot_id = self.status_dot_canvas.create_oval(
            1, 1, 9, 9, fill="#16A34A", outline="#16A34A"
        )

        self.status_label = tk.Label(
            self.status_frame,
            text="正在检测本地代理端口...",
            bg="#F0FDF4",
            fg="#166534",
            font=(self.FONT_FAMILY, 9),
            anchor="w",
        )
        self.status_label.pack(side="left", fill="x", expand=True)

        # 主设置卡片
        card = tk.Frame(
            container,
            bg="#F8FAFC",
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            padx=12,
            pady=8,
        )
        card.pack(fill="x")

        # 开关行
        toggle_row = tk.Frame(card, bg="#F8FAFC")
        toggle_row.pack(fill="x", pady=(0, 6))

        toggle_labels = tk.Frame(toggle_row, bg="#F8FAFC")
        toggle_labels.pack(side="left", fill="x", expand=True)
        tk.Label(
            toggle_labels,
            text="启用独立代理启动",
            bg="#F8FAFC",
            fg="#1E293B",
            font=(self.FONT_FAMILY, 9, "bold"),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            toggle_labels,
            text="仅对 Antigravity 生效",
            bg="#F8FAFC",
            fg="#64748B",
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        ).pack(side="left", padx=(8, 0), pady=(1, 0))

        self.toggle_switch = ToggleSwitch(
            toggle_row,
            variable=self.var_enabled,
            command=self._on_toggle_changed,
            bg="#F8FAFC",
        )
        self.toggle_switch.pack(side="right", padx=(10, 0))

        # 代理地址行
        proxy_row = tk.Frame(card, bg="#F8FAFC")
        proxy_row.pack(fill="x")

        self.cmb_proto = ttk.Combobox(
            proxy_row,
            textvariable=self.var_proto,
            values=("http", "socks5"),
            state="readonly",
            width=7,
            style="Proto.TCombobox",
            font=(self.FONT_FAMILY, 9),
        )
        self.cmb_proto.pack(side="left", padx=(0, 8))

        self.txt_host = tk.Entry(
            proxy_row,
            textvariable=self.var_host,
            width=15,
            font=(self.FONT_FAMILY, 9),
            bg="#FFFFFF",
            fg="#1E293B",
            relief="flat",
            highlightbackground="#CBD5E1",
            highlightcolor="#3B82F6",
            highlightthickness=1,
            disabledbackground="#F1F5F9",
            disabledforeground="#94A3B8",
        )
        self.txt_host.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 8))

        self.txt_port = tk.Entry(
            proxy_row,
            textvariable=self.var_port,
            width=7,
            font=(self.FONT_FAMILY, 9),
            bg="#FFFFFF",
            fg="#1E293B",
            relief="flat",
            highlightbackground="#CBD5E1",
            highlightcolor="#3B82F6",
            highlightthickness=1,
            disabledbackground="#F1F5F9",
            disabledforeground="#94A3B8",
        )
        self.txt_port.pack(side="left", ipady=5, padx=(0, 8))

        self.btn_detect = tk.Button(
            proxy_row,
            text="自动探测",
            command=self._on_auto_detect_click,
            bg="#F1F5F9",
            fg="#334155",
            activebackground="#E2E8F0",
            activeforeground="#0F172A",
            relief="flat",
            bd=0,
            padx=10,
            pady=6,
            font=(self.FONT_FAMILY, 9),
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            cursor="hand2",
        )
        self.btn_detect.pack(side="left", padx=(0, 6))

        self.btn_test_conn = tk.Button(
            proxy_row,
            text="测速",
            command=self._on_test_conn_click,
            bg="#F1F5F9",
            fg="#334155",
            activebackground="#E2E8F0",
            activeforeground="#0F172A",
            relief="flat",
            bd=0,
            padx=10,
            pady=6,
            font=(self.FONT_FAMILY, 9),
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            cursor="hand2",
        )
        self.btn_test_conn.pack(side="left")

        # 会员额度与刷新卡片
        usage_card = tk.Frame(
            container,
            bg="#F8FAFC",
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            padx=12,
            pady=7,
        )
        usage_card.pack(fill="x", pady=(8, 0))

        usage_header = tk.Frame(usage_card, bg="#F8FAFC")
        usage_header.pack(fill="x")

        usage_title_box = tk.Frame(usage_header, bg="#F8FAFC")
        usage_title_box.pack(side="left", fill="x", expand=True)
        tk.Label(
            usage_title_box,
            text="会员额度与刷新",
            bg="#F8FAFC",
            fg="#1E293B",
            font=(self.FONT_FAMILY, 9, "bold"),
            anchor="w",
        ).pack(side="left")
        self.usage_meta_label = tk.Label(
            usage_title_box,
            text="基于官方 agy CLI",
            bg="#F8FAFC",
            fg="#64748B",
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        )
        self.usage_meta_label.pack(side="left", padx=(8, 0), pady=(1, 0))

        self.btn_refresh_usage = tk.Button(
            usage_header,
            text="查询额度",
            command=self._refresh_usage_async,
            bg="#F1F5F9",
            fg="#334155",
            activebackground="#E2E8F0",
            activeforeground="#0F172A",
            relief="flat",
            bd=0,
            padx=10,
            pady=2,
            font=(self.FONT_FAMILY, 8),
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            cursor="hand2",
        )
        self.btn_refresh_usage.pack(side="right")

        self.chk_float_window = tk.Checkbutton(
            usage_header,
            text="Gemini 悬浮窗",
            variable=self.var_float_window,
            command=self._on_float_toggle,
            bg="#F8FAFC",
            fg="#475569",
            activebackground="#F8FAFC",
            activeforeground="#0F172A",
            selectcolor="#FFFFFF",
            font=(self.FONT_FAMILY, 8),
            cursor="hand2",
        )
        self.chk_float_window.pack(side="right", padx=(0, 8))

        self.usage_body = tk.Frame(usage_card, bg="#F8FAFC")
        self.usage_body.pack(fill="x", pady=(4, 0))

        if self.var_auto_query_usage.get():
            self._set_usage_message("等待代理检测后自动查询额度...", "#64748B")
        else:
            self._set_usage_message(
                "默认不自动查询，点击右上角「查询额度」查看剩余与刷新时间", "#64748B"
            )

        # 高级设置折叠区
        self.btn_adv_toggle = tk.Button(
            container,
            text="▸ 高级设置（程序路径 / 排除地址）",
            command=self._toggle_advanced,
            bg="#FFFFFF",
            fg="#64748B",
            activebackground="#FFFFFF",
            activeforeground="#1E293B",
            relief="flat",
            bd=0,
            anchor="w",
            font=(self.FONT_FAMILY, 8),
            cursor="hand2",
        )
        self.btn_adv_toggle.pack(fill="x", pady=(6, 0))

        self.adv_panel = tk.Frame(
            container,
            bg="#F8FAFC",
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            padx=12,
            pady=7,
        )

        exe_row = tk.Frame(self.adv_panel, bg="#F8FAFC")
        exe_row.pack(fill="x", pady=(0, 5))
        tk.Label(
            exe_row,
            text="程序路径",
            width=8,
            bg="#F8FAFC",
            fg="#475569",
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        ).pack(side="left")

        self.txt_exe = tk.Entry(
            exe_row,
            textvariable=self.var_exe,
            font=(self.FONT_FAMILY, 8),
            bg="#FFFFFF",
            fg="#1E293B",
            relief="flat",
            highlightbackground="#CBD5E1",
            highlightcolor="#3B82F6",
            highlightthickness=1,
        )
        self.txt_exe.pack(side="left", fill="x", expand=True, ipady=2, padx=(4, 6))

        tk.Button(
            exe_row,
            text="浏览...",
            command=self._on_browse_exe,
            bg="#F1F5F9",
            fg="#334155",
            activebackground="#E2E8F0",
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=(self.FONT_FAMILY, 8),
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            cursor="hand2",
        ).pack(side="left")

        noproxy_row = tk.Frame(self.adv_panel, bg="#F8FAFC")
        noproxy_row.pack(fill="x", pady=(0, 5))
        tk.Label(
            noproxy_row,
            text="排除地址",
            width=8,
            bg="#F8FAFC",
            fg="#475569",
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        ).pack(side="left")

        self.txt_no_proxy = tk.Entry(
            noproxy_row,
            textvariable=self.var_no_proxy,
            font=(self.FONT_FAMILY, 8),
            bg="#FFFFFF",
            fg="#1E293B",
            relief="flat",
            highlightbackground="#CBD5E1",
            highlightcolor="#3B82F6",
            highlightthickness=1,
            disabledbackground="#F1F5F9",
            disabledforeground="#94A3B8",
        )
        self.txt_no_proxy.pack(side="left", fill="x", expand=True, ipady=2, padx=(4, 0))

        float_cfg_row = tk.Frame(self.adv_panel, bg="#F8FAFC")
        float_cfg_row.pack(fill="x", pady=(0, 5))
        tk.Label(
            float_cfg_row,
            text="悬浮窗",
            width=8,
            bg="#F8FAFC",
            fg="#475569",
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        ).pack(side="left")

        tk.Label(
            float_cfg_row,
            text="透明度",
            bg="#F8FAFC",
            fg="#475569",
            font=(self.FONT_FAMILY, 8),
        ).pack(side="left", padx=(4, 4))

        self.spn_float_opacity = tk.Spinbox(
            float_cfg_row,
            from_=MIN_FLOAT_OPACITY,
            to=MAX_FLOAT_OPACITY,
            increment=5,
            textvariable=self.var_float_opacity,
            command=self._on_float_settings_changed,
            width=4,
            font=(self.FONT_FAMILY, 8),
            bg="#FFFFFF",
            fg="#1E293B",
            relief="flat",
            highlightbackground="#CBD5E1",
            highlightcolor="#3B82F6",
            highlightthickness=1,
        )
        self.spn_float_opacity.pack(side="left", ipady=1)
        self.spn_float_opacity.bind("<FocusOut>", self._on_float_settings_changed)
        self.spn_float_opacity.bind("<Return>", self._on_float_settings_changed)

        tk.Label(
            float_cfg_row,
            text="%",
            bg="#F8FAFC",
            fg="#64748B",
            font=(self.FONT_FAMILY, 8),
        ).pack(side="left", padx=(3, 14))

        tk.Label(
            float_cfg_row,
            text="刷新间隔",
            bg="#F8FAFC",
            fg="#475569",
            font=(self.FONT_FAMILY, 8),
        ).pack(side="left", padx=(0, 4))

        self.spn_float_refresh = tk.Spinbox(
            float_cfg_row,
            from_=MIN_FLOAT_REFRESH_MIN,
            to=MAX_FLOAT_REFRESH_MIN,
            increment=1,
            textvariable=self.var_float_refresh_min,
            command=self._on_float_settings_changed,
            width=4,
            font=(self.FONT_FAMILY, 8),
            bg="#FFFFFF",
            fg="#1E293B",
            relief="flat",
            highlightbackground="#CBD5E1",
            highlightcolor="#3B82F6",
            highlightthickness=1,
        )
        self.spn_float_refresh.pack(side="left", ipady=1)
        self.spn_float_refresh.bind("<FocusOut>", self._on_float_settings_changed)
        self.spn_float_refresh.bind("<Return>", self._on_float_settings_changed)

        tk.Label(
            float_cfg_row,
            text="分钟",
            bg="#F8FAFC",
            fg="#64748B",
            font=(self.FONT_FAMILY, 8),
        ).pack(side="left", padx=(3, 0))

        adv_bottom_row = tk.Frame(self.adv_panel, bg="#F8FAFC")
        adv_bottom_row.pack(fill="x")

        self.chk_auto_query = tk.Checkbutton(
            adv_bottom_row,
            text="启动时自动查询会员额度",
            variable=self.var_auto_query_usage,
            command=self._on_auto_query_toggled,
            bg="#F8FAFC",
            fg="#334155",
            activebackground="#F8FAFC",
            activeforeground="#0F172A",
            selectcolor="#FFFFFF",
            font=(self.FONT_FAMILY, 8),
            cursor="hand2",
        )
        self.chk_auto_query.pack(side="left")

        tk.Button(
            adv_bottom_row,
            text="创建桌面快捷方式",
            command=self._on_create_shortcut,
            bg="#F1F5F9",
            fg="#334155",
            activebackground="#E2E8F0",
            relief="flat",
            bd=0,
            padx=10,
            pady=2,
            font=(self.FONT_FAMILY, 8),
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            cursor="hand2",
        ).pack(side="right")

        tk.Button(
            adv_bottom_row,
            text="打开配置目录",
            command=self._on_open_config_dir,
            bg="#F1F5F9",
            fg="#334155",
            activebackground="#E2E8F0",
            relief="flat",
            bd=0,
            padx=10,
            pady=2,
            font=(self.FONT_FAMILY, 8),
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            cursor="hand2",
        ).pack(side="right", padx=(0, 6))

        # 运行中实例提示条（检测到同名进程时显示）
        self.running_bar = tk.Frame(
            container,
            bg="#FFFBEB",
            highlightbackground="#FDE68A",
            highlightthickness=1,
            padx=12,
            pady=8,
        )

        running_text_box = tk.Frame(self.running_bar, bg="#FFFBEB")
        running_text_box.pack(side="left", fill="x", expand=True)
        self.running_title_label = tk.Label(
            running_text_box,
            text="检测到 Antigravity.exe 正在运行",
            bg="#FFFBEB",
            fg="#92400E",
            font=(self.FONT_FAMILY, 9, "bold"),
            anchor="w",
        )
        self.running_title_label.pack(anchor="w")
        tk.Label(
            running_text_box,
            text="直接启动可能沿用旧代理，建议一键重启",
            bg="#FFFBEB",
            fg="#B45309",
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        ).pack(anchor="w")

        self.btn_restart = tk.Button(
            self.running_bar,
            text="一键重启",
            command=self._on_restart_with_proxy,
            bg="#FEF3C7",
            fg="#92400E",
            activebackground="#FDE68A",
            activeforeground="#78350F",
            relief="flat",
            bd=0,
            padx=10,
            pady=5,
            font=(self.FONT_FAMILY, 9, "bold"),
            highlightbackground="#F59E0B",
            highlightthickness=1,
            cursor="hand2",
        )
        self.btn_restart.pack(side="right", padx=(10, 0))

        # 主启动按钮
        self.btn_start = tk.Button(
            container,
            text="立即启动 Antigravity",
            command=self._on_launch,
            bg="#2563EB",
            fg="#FFFFFF",
            activebackground="#1D4ED8",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            pady=7,
            font=(self.FONT_FAMILY, 10, "bold"),
            cursor="hand2",
        )
        self.btn_start.pack(fill="x", pady=(8, 0))

        # 固定窗口最小宽度为 480（适配双列额度卡片）
        self.root.minsize(480, 0)

    def _center_window(self) -> None:
        self.root.update_idletasks()
        w = max(self.root.winfo_reqwidth(), 480)
        h = self.root.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max((sw - w) // 2, 0)
        y = max((sh - 60 - h) // 2, 12)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _set_status(self, msg: str, bg: str, border: str, fg: str) -> None:
        if not self._alive:
            return
        try:
            self.status_frame.configure(bg=bg, highlightbackground=border)
            self.status_dot_canvas.configure(bg=bg)
            self.status_dot_canvas.itemconfigure(self.status_dot_id, fill=fg, outline=fg)
            self.status_label.configure(text=msg, bg=bg, fg=fg)
        except tk.TclError:
            pass

    def _update_enabled_state(self) -> None:
        on = bool(self.var_enabled.get())
        self.cmb_proto.configure(state="readonly" if on else "disabled")
        entry_state = "normal" if on else "disabled"
        self.txt_host.configure(state=entry_state)
        self.txt_port.configure(state=entry_state)
        self.txt_no_proxy.configure(state=entry_state)
        self.btn_detect.configure(state="normal" if on else "disabled")

    def _resize_to_fit(self) -> None:
        if not self._alive:
            return
        try:
            self.root.update_idletasks()
            w = max(self.root.winfo_reqwidth(), 480)
            h = self.root.winfo_reqheight()
            if self.root.winfo_ismapped():
                x = max(0, self.root.winfo_x())
                y = self.root.winfo_y()
                sh = self.root.winfo_screenheight()
                max_bottom = sh - 60
                if y + h > max_bottom:
                    y = max(12, max_bottom - h)
                self.root.geometry(f"{w}x{h}+{x}+{y}")
            else:
                self.root.geometry(f"{w}x{h}")
        except tk.TclError:
            pass

    def _clear_usage_body(self) -> None:
        self._usage_countdown_items.clear()
        if self._usage_timer_id is not None:
            try:
                self.root.after_cancel(self._usage_timer_id)
            except tk.TclError:
                pass
            self._usage_timer_id = None
        for child in self.usage_body.winfo_children():
            child.destroy()

    def _set_usage_message(self, text: str, fg: str = "#64748B") -> None:
        if not self._alive:
            return
        try:
            self._clear_usage_body()
            tk.Label(
                self.usage_body,
                text=text,
                bg="#F8FAFC",
                fg=fg,
                font=(self.FONT_FAMILY, 9),
                anchor="w",
                justify="left",
                wraplength=370,
            ).pack(fill="x")
            self._resize_to_fit()
        except tk.TclError:
            pass

    def _copy_agy_install_cmd(self, btn: Optional[tk.Button] = None) -> None:
        if not self._alive:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(AGY_INSTALL_CMD)
            self.root.update_idletasks()
            if btn is not None and btn.winfo_exists():
                btn.configure(text="已复制 ✓")

                def restore() -> None:
                    if self._alive:
                        try:
                            if btn.winfo_exists():
                                btn.configure(text="复制安装命令")
                        except tk.TclError:
                            pass

                self.root.after(1500, restore)
        except tk.TclError:
            pass

    def _open_agy_docs(self) -> None:
        try:
            os.startfile(AGY_DOCS_URL)
        except Exception as exc:
            messagebox.showerror("打开失败", f"无法打开官方教程：{exc}", parent=self.root)

    def _show_agy_install_guide(self) -> None:
        if not self._alive:
            return
        try:
            self._clear_usage_body()
            tk.Label(
                self.usage_body,
                text="未检测到官方 agy CLI，安装并登录后可查看剩余额度：",
                bg="#F8FAFC",
                fg="#B45309",
                font=(self.FONT_FAMILY, 9),
                anchor="w",
                justify="left",
                wraplength=370,
            ).pack(fill="x", pady=(0, 6))

            cmd_var = tk.StringVar(value=AGY_INSTALL_CMD)
            cmd_entry = tk.Entry(
                self.usage_body,
                textvariable=cmd_var,
                state="readonly",
                readonlybackground="#FFFFFF",
                fg="#0F172A",
                font=("Consolas", 9),
                relief="flat",
                highlightbackground="#CBD5E1",
                highlightthickness=1,
            )
            cmd_entry.pack(fill="x", ipady=4, pady=(0, 6))

            btn_row = tk.Frame(self.usage_body, bg="#F8FAFC")
            btn_row.pack(fill="x", pady=(0, 6))

            copy_btn = tk.Button(
                btn_row,
                text="复制安装命令",
                bg="#2563EB",
                fg="#FFFFFF",
                activebackground="#1D4ED8",
                activeforeground="#FFFFFF",
                relief="flat",
                bd=0,
                padx=10,
                pady=4,
                font=(self.FONT_FAMILY, 8),
                cursor="hand2",
            )
            copy_btn.configure(command=lambda: self._copy_agy_install_cmd(copy_btn))
            copy_btn.pack(side="left", padx=(0, 8))

            tk.Button(
                btn_row,
                text="打开官方教程",
                command=self._open_agy_docs,
                bg="#F1F5F9",
                fg="#334155",
                activebackground="#E2E8F0",
                activeforeground="#0F172A",
                relief="flat",
                bd=0,
                padx=10,
                pady=4,
                font=(self.FONT_FAMILY, 8),
                highlightbackground="#E2E8F0",
                highlightthickness=1,
                cursor="hand2",
            ).pack(side="left")

            tk.Label(
                self.usage_body,
                text="在 PowerShell 运行上述命令安装，完成后执行 agy 登录账号，再点「查询额度」。",
                bg="#F8FAFC",
                fg="#64748B",
                font=(self.FONT_FAMILY, 8),
                anchor="w",
                justify="left",
                wraplength=370,
            ).pack(fill="x")
            self._resize_to_fit()
        except tk.TclError:
            pass

    def _render_usage_snapshot(self, snap: UsageSnapshot) -> None:
        if not self._alive:
            return
        self._last_snapshot = snap
        if self._float_win is not None:
            b_5h, b_wk = extract_gemini_buckets(snap)
            self._float_win.update_quota(b_5h, b_wk)
        try:
            meta_parts: List[str] = []
            if snap.plan_name:
                meta_parts.append(snap.plan_name)
            if snap.fetched_at is not None:
                meta_parts.append(f"更新于 {snap.fetched_at.astimezone():%H:%M}")
            else:
                meta_parts.append("基于官方 agy CLI")
            self.usage_meta_label.configure(text=" · ".join(meta_parts))

            self._clear_usage_body()
            now_local = datetime.now().astimezone()

            if not snap.buckets:
                msg = snap.credits_text or "已连接，但当前账户没有可展示的配额窗口"
                tk.Label(
                    self.usage_body,
                    text=msg,
                    bg="#F8FAFC",
                    fg="#475569",
                    font=(self.FONT_FAMILY, 9),
                    anchor="w",
                ).pack(fill="x")
                self._resize_to_fit()
                return

            # 按模型分组，每组内双列展示（5小时 / 每周）
            grouped: Dict[str, List[QuotaBucket]] = {}
            for bucket in snap.buckets:
                g_name = bucket.group.strip() or "模型配额"
                grouped.setdefault(g_name, []).append(bucket)

            for g_idx, (g_name, g_buckets) in enumerate(grouped.items()):
                g_buckets_sorted = sorted(g_buckets, key=_bucket_sort_key)
                if len(grouped) > 1 or g_name:
                    tk.Label(
                        self.usage_body,
                        text=g_name,
                        bg="#F8FAFC",
                        fg="#475569",
                        font=(self.FONT_FAMILY, 8, "bold"),
                        anchor="w",
                    ).pack(fill="x", pady=(0 if g_idx == 0 else 4, 2))

                grid_frame = tk.Frame(self.usage_body, bg="#F8FAFC")
                grid_frame.pack(fill="x")
                grid_frame.columnconfigure(0, weight=1, uniform="qcol")
                grid_frame.columnconfigure(1, weight=1, uniform="qcol")

                for b_idx, bucket in enumerate(g_buckets_sorted):
                    grid_row = b_idx // 2
                    grid_col = b_idx % 2
                    padx = (0, 3) if grid_col == 0 else (3, 0)
                    pady = (0, 0) if grid_row == 0 else (4, 0)

                    cell = tk.Frame(
                        grid_frame,
                        bg="#FFFFFF",
                        highlightbackground="#E2E8F0",
                        highlightthickness=1,
                        padx=7,
                        pady=4,
                    )
                    cell.grid(row=grid_row, column=grid_col, sticky="ew", padx=padx, pady=pady)

                    top = tk.Frame(cell, bg="#FFFFFF")
                    top.pack(fill="x")
                    win_label = format_window_label(bucket.window, bucket.bucket_id)
                    tk.Label(
                        top,
                        text=win_label,
                        bg="#FFFFFF",
                        fg="#334155",
                        font=(self.FONT_FAMILY, 8),
                        anchor="w",
                    ).pack(side="left")

                    pct = bucket.remaining_pct
                    if pct is None:
                        pct_text = "--"
                        bar_color = "#94A3B8"
                    else:
                        pct_text = f"{pct:.0f}%"
                        if pct >= 50.0:
                            bar_color = "#16A34A"
                        elif pct >= 20.0:
                            bar_color = "#D97706"
                        else:
                            bar_color = "#DC2626"

                    tk.Label(
                        top,
                        text=pct_text,
                        bg="#FFFFFF",
                        fg=bar_color,
                        font=(self.FONT_FAMILY, 8, "bold"),
                        anchor="e",
                    ).pack(side="right")

                    bar_h = 5
                    canvas = tk.Canvas(
                        cell,
                        width=186,
                        height=bar_h,
                        bg="#FFFFFF",
                        highlightthickness=0,
                        bd=0,
                    )
                    canvas.pack(fill="x", pady=(2, 1))

                    def _draw_bar(event, c=canvas, p=pct, color=bar_color, h=bar_h) -> None:
                        cw = max(10, event.width)
                        c.delete("all")
                        c.create_rectangle(0, 0, cw, h, fill="#E2E8F0", outline="")
                        if p is not None and p >= 0.5:
                            fill_w = max(2, int(cw * (p / 100.0)))
                            c.create_rectangle(0, 0, fill_w, h, fill=color, outline="")

                    canvas.create_rectangle(0, 0, 186, bar_h, fill="#E2E8F0", outline="")
                    if pct is not None and pct >= 0.5:
                        fill_w = max(2, int(186 * (pct / 100.0)))
                        canvas.create_rectangle(0, 0, fill_w, bar_h, fill=bar_color, outline="")
                    canvas.bind("<Configure>", _draw_bar)

                    countdown_text = format_reset_countdown(
                        bucket.reset_dt, now=now_local, remaining_pct=bucket.remaining_pct
                    )
                    cd_label = tk.Label(
                        cell,
                        text=countdown_text,
                        bg="#FFFFFF",
                        fg="#64748B",
                        font=(self.FONT_FAMILY, 8),
                        anchor="w",
                    )
                    cd_label.pack(anchor="w")
                    self._usage_countdown_items.append((cd_label, bucket))

            if snap.credits_text:
                tk.Label(
                    self.usage_body,
                    text=snap.credits_text,
                    bg="#F8FAFC",
                    fg="#475569",
                    font=(self.FONT_FAMILY, 8),
                    anchor="w",
                ).pack(anchor="w", pady=(6, 0))

            self._resize_to_fit()
            self._schedule_usage_tick()
        except tk.TclError:
            pass

    def _schedule_usage_tick(self) -> None:
        if not self._alive or not self._usage_countdown_items:
            return
        if self._usage_timer_id is not None:
            try:
                self.root.after_cancel(self._usage_timer_id)
            except tk.TclError:
                pass
        try:
            self._usage_timer_id = self.root.after(30_000, self._tick_usage_countdowns)
        except tk.TclError:
            self._usage_timer_id = None

    def _tick_usage_countdowns(self) -> None:
        self._usage_timer_id = None
        if not self._alive:
            return
        now_local = datetime.now().astimezone()
        try:
            for lbl, bucket in self._usage_countdown_items:
                if lbl.winfo_exists():
                    lbl.configure(
                        text=format_reset_countdown(
                            bucket.reset_dt, now=now_local, remaining_pct=bucket.remaining_pct
                        )
                    )
        except tk.TclError:
            return
        self._schedule_usage_tick()

    def _refresh_usage_async(self) -> None:
        if not self._alive:
            return
        self._agy_path = find_agy_cli()
        if not self._agy_path:
            self._show_agy_install_guide()
            return

        enabled = bool(self.var_enabled.get())
        proto = (self.var_proto.get().strip() or "http").lower()
        host = self.var_host.get().strip()
        port_str = self.var_port.get().strip()
        no_proxy = self.var_no_proxy.get().strip()
        if enabled:
            err = validate_proxy_settings(proto, host, port_str, no_proxy)
            if err:
                self._set_usage_message(f"无法查询额度：{err}", "#B45309")
                return

        self._usage_seq += 1
        seq = self._usage_seq
        self.btn_refresh_usage.configure(state="disabled", text="查询中...")
        if not self._usage_countdown_items:
            self._set_usage_message("正在通过官方 agy CLI 查询剩余额度...", "#475569")

        agy_path = self._agy_path

        def worker() -> None:
            try:
                snap = fetch_antigravity_usage(
                    enabled, proto, host, port_str, no_proxy, agy_path=agy_path
                )
            except Exception as exc:
                err_msg = str(exc)

                def on_err() -> None:
                    idle_text = "刷新额度" if self._usage_countdown_items else "查询额度"
                    self.btn_refresh_usage.configure(state="normal", text=idle_text)
                    self._set_usage_message(f"额度查询失败：{err_msg}", "#B45309")

                self._dispatch_usage_if_current(seq, on_err)
                return

            def on_ok() -> None:
                self.btn_refresh_usage.configure(state="normal", text="刷新额度")
                self._render_usage_snapshot(snap)

            self._dispatch_usage_if_current(seq, on_ok)

        threading.Thread(target=worker, daemon=True).start()

    def _dispatch_usage_if_current(self, seq: int, fn) -> None:
        if not self._alive:
            return
        try:
            self.root.after(0, lambda: fn() if (self._alive and seq == self._usage_seq) else None)
        except tk.TclError:
            pass

    def _toggle_advanced(self, force_open: Optional[bool] = None) -> None:
        target = (not self._advanced_open) if force_open is None else force_open
        if target == self._advanced_open:
            return
        self._advanced_open = target
        if self._advanced_open:
            self.btn_adv_toggle.configure(text="▾ 高级设置（程序路径 / 排除地址）")
            self.adv_panel.pack(fill="x", pady=(6, 0), before=self.btn_start)
        else:
            self.btn_adv_toggle.configure(text="▸ 高级设置（程序路径 / 排除地址）")
            self.adv_panel.pack_forget()
        self._resize_to_fit()

    def _refresh_running_banner(self) -> None:
        if not self._alive:
            return
        exe = self.var_exe.get().strip()
        pids = find_running_pids(exe) if exe else []
        self._update_running_banner(pids)

    def _update_running_banner(self, pids: List[int]) -> None:
        if not self._alive:
            return
        try:
            exe_name = os.path.basename(self.var_exe.get().strip()) or "Antigravity.exe"
            if pids:
                self.running_title_label.configure(
                    text=f"检测到 {exe_name} 正在运行（{len(pids)} 个进程）"
                )
                if not self._running_bar_visible:
                    self.running_bar.pack(fill="x", pady=(12, 0), before=self.btn_start)
                    self._running_bar_visible = True
            else:
                if self._running_bar_visible:
                    self.running_bar.pack_forget()
                    self._running_bar_visible = False
            self._resize_to_fit()
        except tk.TclError:
            pass

    def _on_auto_detect_click(self) -> None:
        self._refresh_running_banner()
        self._trigger_check(auto_fallback=True)

    def _on_test_conn_click(self) -> None:
        self._refresh_running_banner()
        self._trigger_check(auto_fallback=False, test_direct=True)

    def _on_auto_query_toggled(self) -> None:
        save_config(self._current_config())

    def _on_toggle_changed(self) -> None:
        self._update_enabled_state()
        self._trigger_check(auto_fallback=False)

    def _on_port_changed(self, *_args) -> None:
        if self._suppress_port_trace:
            return
        self._trigger_check(auto_fallback=False)

    def _on_proto_changed(self, *_args) -> None:
        if self._suppress_port_trace:
            return
        self._trigger_check(auto_fallback=False)

    def _format_conn_result_badge(
        self,
        res: ConnectivityResult,
        host: str,
        port_num: int,
        direct: bool = False,
    ) -> Tuple[str, str, str, str]:
        if direct:
            if res.ok and res.latency_ms is not None:
                if res.latency_ms <= 800:
                    return (
                        f"直连可用 · Google {res.latency_ms} ms",
                        "#F0FDF4",
                        "#BBF7D0",
                        "#166534",
                    )
                return (
                    f"直连可用 · 延迟偏高 ({res.latency_ms} ms)",
                    "#F0FDF4",
                    "#BBF7D0",
                    "#166534",
                )
            return (
                "直连无法访问 Google（建议开启代理）",
                "#FFFBEB",
                "#FDE68A",
                "#B45309",
            )

        if res.ok and res.latency_ms is not None:
            if res.latency_ms <= 800:
                return (
                    f"代理可用 ({host}:{port_num} · Google {res.latency_ms} ms)",
                    "#F0FDF4",
                    "#BBF7D0",
                    "#166534",
                )
            return (
                f"代理可用 · 延迟偏高 ({host}:{port_num} · {res.latency_ms} ms)",
                "#F0FDF4",
                "#BBF7D0",
                "#166534",
            )
        return (
            f"端口已监听但节点不通 ({host}:{port_num} · {res.error})",
            "#FFFBEB",
            "#FDE68A",
            "#B45309",
        )

    def _trigger_check(self, auto_fallback: bool, test_direct: bool = False) -> None:
        self._check_seq += 1
        seq = self._check_seq

        def maybe_fetch_startup_usage() -> None:
            if (
                auto_fallback
                and not self._startup_usage_triggered
                and "--smoke-test" not in sys.argv
                and self.var_auto_query_usage.get()
            ):
                self._startup_usage_triggered = True
                self._refresh_usage_async()

        if not self.var_enabled.get():
            if test_direct and "--smoke-test" not in sys.argv:
                self._set_status("正在测试直连 Google 连通性...", "#EFF6FF", "#BFDBFE", "#1D4ED8")

                def direct_worker() -> None:
                    res = test_proxy_connectivity(False, "http", "", 0, timeout=4.0)
                    msg, bg, border, fg = self._format_conn_result_badge(res, "", 0, direct=True)
                    self._dispatch_if_current(
                        seq,
                        lambda: self._set_status(msg, bg, border, fg),
                    )

                threading.Thread(target=direct_worker, daemon=True).start()
                return

            self._set_status("当前为直连模式，不使用代理", "#F1F5F9", "#E2E8F0", "#475569")
            maybe_fetch_startup_usage()
            return

        proto = (self.var_proto.get().strip() or "http").lower()
        host = self.var_host.get().strip()
        port_text = self.var_port.get().strip()

        def verify_node(v_host: str, v_port: int) -> None:
            if "--smoke-test" in sys.argv:
                self._dispatch_if_current(
                    seq,
                    lambda: self._set_status(
                        f"端口已监听 ({v_host}:{v_port})", "#EFF6FF", "#BFDBFE", "#1D4ED8"
                    ),
                )
                return

            self._dispatch_if_current(
                seq,
                lambda: self._set_status(
                    f"端口已监听 ({v_host}:{v_port})，正在验证 Google 连通性...",
                    "#EFF6FF",
                    "#BFDBFE",
                    "#1D4ED8",
                ),
            )
            res = test_proxy_connectivity(True, proto, v_host, v_port, timeout=4.0)
            msg, bg, border, fg = self._format_conn_result_badge(
                res, v_host, v_port, direct=False
            )

            def apply_result() -> None:
                self._set_status(msg, bg, border, fg)
                if res.ok:
                    maybe_fetch_startup_usage()

            self._dispatch_if_current(seq, apply_result)

        def worker() -> None:
            try:
                port_num = int(port_text)
            except ValueError:
                port_num = -1

            if host and 1 <= port_num <= 65535 and test_tcp_port(host, port_num, timeout=0.25):
                verify_node(host, port_num)
                return

            if auto_fallback:
                detected = auto_detect_proxy()
                if detected is not None:
                    d_host, d_port = detected

                    def apply_detected() -> None:
                        self._suppress_port_trace = True
                        try:
                            self.var_host.set(d_host)
                            self.var_port.set(str(d_port))
                        finally:
                            self._suppress_port_trace = False

                    self._dispatch_if_current(seq, apply_detected)
                    verify_node(d_host, d_port)
                    return

            self._dispatch_if_current(
                seq,
                lambda: self._set_status(
                    "未检测到代理端口，请确认代理软件已开启",
                    "#FFFBEB",
                    "#FDE68A",
                    "#B45309",
                ),
            )

        threading.Thread(target=worker, daemon=True).start()

    def _dispatch_if_current(self, seq: int, fn) -> None:
        if not self._alive:
            return
        try:
            self.root.after(0, lambda: fn() if (self._alive and seq == self._check_seq) else None)
        except tk.TclError:
            pass

    def _on_browse_exe(self) -> None:
        current = self.var_exe.get().strip()
        initial_dir = os.path.dirname(current) if current and os.path.isfile(current) else None
        selected = filedialog.askopenfilename(
            title="选择 Antigravity.exe",
            initialdir=initial_dir,
            filetypes=[("Antigravity.exe", "*.exe"), ("所有文件", "*.*")],
        )
        if selected:
            self.var_exe.set(selected)

    def _on_open_config_dir(self) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(CONFIG_DIR))
        except Exception as exc:
            messagebox.showerror("打开失败", f"无法打开配置目录：{exc}", parent=self.root)

    def _on_create_shortcut(self) -> None:
        try:
            create_desktop_shortcut(self.var_exe.get().strip())
            messagebox.showinfo("成功", "已在桌面创建快捷方式！", parent=self.root)
        except Exception as exc:
            messagebox.showerror("错误", f"创建失败：{exc}", parent=self.root)

    def _validate_and_save_before_launch(
        self,
    ) -> Optional[Tuple[str, bool, str, str, str, str]]:
        exe = self.var_exe.get().strip()
        if not exe or not os.path.isfile(exe):
            self._toggle_advanced(force_open=True)
            messagebox.showwarning(
                "提示",
                "未找到 Antigravity.exe，请在高级设置中手动选择程序路径。",
                parent=self.root,
            )
            return None

        if os.path.basename(exe).lower() != "antigravity.exe":
            confirmed = messagebox.askyesno(
                "安全确认",
                f"当前配置的程序不是 Antigravity.exe：\n{exe}\n\n确认要继续启动该程序吗？",
                parent=self.root,
            )
            if not confirmed:
                return None

        enabled = bool(self.var_enabled.get())
        proto = (self.var_proto.get().strip() or "http").lower()
        host = self.var_host.get().strip()
        port_str = self.var_port.get().strip()
        no_proxy = self.var_no_proxy.get().strip()

        if enabled:
            err = validate_proxy_settings(proto, host, port_str, no_proxy)
            if err:
                messagebox.showwarning("配置错误", err, parent=self.root)
                return None

        save_config(
            LauncherConfig(
                Enabled=enabled,
                Protocol=proto,
                Host=host,
                Port=port_str,
                NoProxy=no_proxy,
                ExePath=exe,
                AutoQueryUsage=bool(self.var_auto_query_usage.get()),
                ShowFloatWindow=bool(self.var_float_window.get()),
                FloatX=self._float_x,
                FloatY=self._float_y,
                FloatDock=self._float_dock,
                FloatOpacity=self._get_float_opacity(),
                FloatRefreshMinutes=self._get_float_refresh_minutes(),
            )
        )
        return (exe, enabled, proto, host, port_str, no_proxy)

    def _set_launch_controls_busy(self, busy: bool) -> None:
        self._restarting = busy
        try:
            if busy:
                self.btn_start.configure(state="disabled", text="正在重启...")
                self.btn_restart.configure(state="disabled", text="重启中...")
            else:
                self.btn_start.configure(state="normal", text="立即启动 Antigravity")
                self.btn_restart.configure(state="normal", text="一键重启")
        except tk.TclError:
            pass

    def _do_launch_and_close(
        self,
        exe: str,
        enabled: bool,
        proto: str,
        host: str,
        port_str: str,
        no_proxy: str,
    ) -> None:
        try:
            launch_antigravity(exe, enabled, proto, host, port_str, no_proxy)
        except Exception as exc:
            messagebox.showerror("启动失败", f"无法启动程序：{exc}", parent=self.root)
            return
        if self.var_float_window.get() and "--smoke-test" not in sys.argv:
            self._hide_to_tray()
        else:
            self._exit_app()

    def _restart_and_launch_async(
        self,
        exe: str,
        enabled: bool,
        proto: str,
        host: str,
        port_str: str,
        no_proxy: str,
    ) -> None:
        if self._restarting:
            return
        self._set_launch_controls_busy(True)

        def worker() -> None:
            stopped, remaining = stop_running_processes(exe)

            def finish() -> None:
                if not self._alive:
                    return
                if not stopped:
                    self._set_launch_controls_busy(False)
                    self._update_running_banner(remaining)
                    pid_text = ", ".join(str(p) for p in remaining[:5])
                    messagebox.showerror(
                        "重启失败",
                        f"无法结束部分旧进程（PID: {pid_text}），可能以管理员权限运行。\n"
                        "请手动退出后再重新启动。",
                        parent=self.root,
                    )
                    return
                self._do_launch_and_close(exe, enabled, proto, host, port_str, no_proxy)

            try:
                self.root.after(0, finish)
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _on_restart_with_proxy(self) -> None:
        if self._restarting:
            return
        params = self._validate_and_save_before_launch()
        if params is None:
            return
        exe = params[0]
        pids = find_running_pids(exe)
        if pids:
            confirmed = messagebox.askyesno(
                "确认一键重启",
                f"将关闭运行中的 {os.path.basename(exe)}（{len(pids)} 个进程），"
                "并以当前代理配置重新启动。\n\n请确认已保存重要工作，继续吗？",
                parent=self.root,
            )
            if not confirmed:
                return
            self._restart_and_launch_async(*params)
            return
        self._do_launch_and_close(*params)

    def _on_launch(self) -> None:
        if self._restarting:
            return
        params = self._validate_and_save_before_launch()
        if params is None:
            return
        exe = params[0]
        pids = find_running_pids(exe)
        if pids:
            choice = messagebox.askyesnocancel(
                "检测到运行中的实例",
                f"当前检测到 {os.path.basename(exe)} 正在运行（{len(pids)} 个进程）。\n\n"
                "直接启动可能会复用旧实例而导致新代理不生效。\n\n"
                "• 是：关闭旧进程并以当前代理重启（推荐）\n"
                "• 否：保留旧进程，直接启动\n"
                "• 取消：暂不启动",
                parent=self.root,
            )
            if choice is None:
                return
            if choice is True:
                self._restart_and_launch_async(*params)
                return
        self._do_launch_and_close(*params)


def main() -> None:
    _enable_dpi_awareness()
    root = tk.Tk()
    app = LauncherApp(root)
    if "--smoke-test" in sys.argv:
        root.after(200, app._on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
