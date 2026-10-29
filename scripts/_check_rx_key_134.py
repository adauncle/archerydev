from common.config import SysConfig

v = SysConfig().get("raccoonx_api_key")
print("SysConfig['raccoonx_api_key'] ->", ("存在, 长度=%d" % len(v)) if v else "未配置")
print("SysConfig['raccoonx_api_url'] ->", SysConfig().get("raccoonx_api_url") or "未配置")
