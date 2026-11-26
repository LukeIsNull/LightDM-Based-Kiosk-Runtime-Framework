"""Client 侧扩展目录。

把 `*.py` 放在这里，框架启动时自动扫描并调用约定的注册钩子：

    register_client_commands(registry)      本地命令
    register_endpoints(registry)            业务接口端点
    register_providers(registry)            本机外设 Provider
    register_system_probes(registry)        系统信息采集器
    register_screensaver_provider(registry) 屏保内容来源
    register_update_provider(registry)      更新来源
"""
