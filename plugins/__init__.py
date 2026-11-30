"""内置插件。每个插件是这里的一个子包（<名字>/__init__.py 里 MANIFEST + 函数），由 pluginhost.py 动态扫描加载；
自己的插件放 ~/.config/hpcjobs/plugins/ 或 config.yaml 的 plugin_dirs。写法见 README.md。"""
