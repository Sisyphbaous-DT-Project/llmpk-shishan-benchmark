"""检查页面按钮和加载结果，数据通过本地桥接接口注入。"""

from browser import run_dom


async def run():
    run_dom("web")
