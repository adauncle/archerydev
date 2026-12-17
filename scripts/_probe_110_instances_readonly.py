# -*- coding: utf-8 -*-
"""110 prod 只读探查: 列出实例清单 (给发布前的功能验证挑落点用)。

只读: 不建账号、不写库、不触发任何工单。
"""
from sql.models import Instance

print("instance 清单 (只读):")
for i in Instance.objects.order_by("id"):
    print("  id=%s name=%s host=%s:%s type=%s"
          % (i.id, i.instance_name, i.host, i.port, i.type))
print("PROBE_OK")
