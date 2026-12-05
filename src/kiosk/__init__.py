"""LightDM-Based Kiosk Runtime Framework（包名 kiosk-suite）。

由 Client 显示终端 + 可选 Kiosk Server 组成。

模块划分（与代码目录一一对应）：
    kiosk.client       显示终端运行时（窗口、Bridge、命令、API、SSE、心跳、日志上传）
    kiosk.server       后端服务（API、数据库、更新、文件、SSE、心跳、日志、管理面板）
    kiosk.shared       Client / Server 共享组件（配置、安全、插槽、协议、日志）
    kiosk.services     框架级服务（调度、屏保、更新、下载、启动检查）
    kiosk.peripherals  外设抽象（无内置实现，仅 Provider 插槽与聚合）
    kiosk.frontend     框架默认前端（可由业务方替换）
"""

__version__ = "2.0.0"
__all__ = ["__version__"]
