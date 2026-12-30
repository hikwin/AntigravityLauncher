# AntigravityLauncher (Python 版)

基于 [kekeradish/AntigravityLauncher](https://github.com/kekeradish/AntigravityLauncher) 重写的 Windows 极简代理启动器，免开全局 TUN，不影响其他软件。

## 界面预览

![Antigravity 启动器界面截图](screenshot.png)

## 主要功能

- **独立代理注入**：仅对启动的 Antigravity 生效，自动识别本地代理端口与程序路径。
- **真实测速防假绿灯**：支持 HTTP / SOCKS5 代理，自动验证 Google 连通性并显示延迟。
- **一键重启应用代理**：自动检测运行中的旧实例，支持一键关闭并重启以使新代理生效。
- **会员额度与刷新**：默认按需点击「查询额度」时才检测 `agy` CLI 并查询，可在「高级设置」中勾选启动时自动查询；未安装 `agy` 时会提示安装命令（PowerShell：`irm https://antigravity.google/cli/install.ps1 | iex`）。
- **Gemini 悬浮窗与后台托盘**：勾选「Gemini 悬浮窗」可显示圆角半透明贴边悬浮窗（仅显示 Gemini 5时 / 每周余量，鼠标划过显现，默认每 10 分钟自动刷新）；可在「高级设置」自定义透明度（30%~100%）与刷新间隔（1~120 分钟）；点击右上角「后台运行」可托管至系统托盘，右键托盘图标可显示主窗口或彻底退出。
- **快捷配置入口**：「高级设置」内置「打开配置目录」和「创建桌面快捷方式」。

## 使用方法

```powershell
# 直接运行（推荐无黑框）
pythonw launcher.py

# 或带控制台运行
python launcher.py
```

配置文件保存于 `%LOCALAPPDATA%\AntigravityLauncher\config.json`。

## 打包为 `.exe`

需安装 `pyinstaller`，执行脚本即可生成精简单文件 `AntigravityLauncher.exe`：

```powershell
.\build.ps1
```
