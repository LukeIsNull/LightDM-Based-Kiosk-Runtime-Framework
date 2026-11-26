"""Server 侧扩展目录。

把 `*.py` 放在这里，框架启动时自动扫描并调用约定的注册钩子：

    register_services(registry)        业务 API 服务
    register_database(registry)        数据库实现
    register_panel_pages(registry)     管理面板扩展页面
"""
