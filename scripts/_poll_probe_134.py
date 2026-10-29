"""验「列表页状态轮询」: 造一个 queued 任务 → 浏览器打开列表页 → 再把它翻成 success。

分两步跑 (配合浏览器):
  步骤1: python manage.py shell < /root/_poll_probe_134.py create
  步骤2: python manage.py shell < /root/_poll_probe_134.py flip
"""
import os
import sys

from django.utils import timezone

from sql.extensions.sql_inspect.models import InspectTask
from sql.models import Instance, Users

# manage.py shell 不接受额外参数 → 用环境变量传模式
MODE = os.environ.get("POLL_PROBE_MODE", "create")
TOKEN = "archery-pollprobe"

if MODE == "create":
    InspectTask.objects.filter(inspector_token=TOKEN).delete()
    su = Users.objects.filter(is_superuser=True).first()
    inst = Instance.objects.order_by("id").first()
    t = InspectTask.objects.create(
        instance=inst, db_name="poll-probe", status="queued",
        inspector_token=TOKEN, created_by=su,
    )
    print("已造 queued 任务 #%s (实例 %s)" % (t.id, inst.instance_name))
    print("现在去浏览器打开列表页, 页面会看到「排期中」并开始轮询")
    print("等页面出现轮询请求后, 跑 flip 步骤")
elif MODE == "flip":
    t = InspectTask.objects.filter(inspector_token=TOKEN).first()
    if t is None:
        print("!! 找不到探针任务")
    else:
        t.status = "success"
        t.health_score = 88
        t.risk_high = 2
        t.risk_medium = 1
        t.risk_low = 1
        t.finished_at = timezone.now()
        t.save()
        print("探针任务 #%s 已翻成 success (健康分 88)" % t.id)
elif MODE == "check":
    t = InspectTask.objects.filter(inspector_token=TOKEN).first()
    print("探针当前: status=%s health=%s" % (t.status, t.health_score))
    t.delete()
    print("已清理")
