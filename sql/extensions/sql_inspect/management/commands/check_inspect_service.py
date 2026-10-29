"""只读体检工具 —— 巡检链路自检。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.10
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

用法:
    cd /opt/archery/prod && venv/bin/python manage.py shell < scripts/check_inspect_service.py

或:
    python manage.py check_inspect_service

**全程只读**: 只发 GET 请求 + 只读 SQL, 不触发任何巡检, 不改任何数据。
"""

from django.core.management.base import BaseCommand

OK = "OK"
WARN = "WARN"
BAD = "BAD"


class Command(BaseCommand):
    help = "RaccoonX 巡检链路只读体检 (服务可达性 / 凭据 / 任务状态 / 僵尸任务)"

    def handle(self, *args, **options):
        from django.conf import settings
        from django.utils import timezone

        from sql.extensions.sql_inspect.models import InspectTask
        from sql.extensions.sql_inspect.services.credentials import (
            get_inspect_creds,
        )
        from sql.extensions.sql_inspect.services.raccoonx_client import (
            RaccoonXClient,
            RaccoonXError,
        )

        self.stdout.write("=" * 68)
        self.stdout.write("RaccoonX 数据库巡检 · 链路体检")
        self.stdout.write("=" * 68)

        # ---------- 1. 功能开关 ----------
        enabled = getattr(settings, "CUSTOM_SQL_INSPECT_ENABLED", False)
        self._line("功能开关 CUSTOM_SQL_INSPECT_ENABLED", OK if enabled else BAD,
                   "True" if enabled else "False (功能未启用)")

        # ---------- 2. 服务可达性 ----------
        base_url = getattr(settings, "RACCOONX_API_URL", "")
        client = RaccoonXClient()
        try:
            health = client.health()
            self._line("RaccoonX 服务可达", OK,
                       "%s (version=%s, active_tasks=%s)" % (
                           base_url,
                           health.get("version") if isinstance(health, dict) else "?",
                           health.get("active_tasks") if isinstance(health, dict) else "?",
                       ))
        except Exception as exc:  # noqa: BLE001
            self._line("RaccoonX 服务可达", BAD, "%s (%s)" % (base_url, exc))
            client = None

        # ---------- 3. API Key ----------
        if client is not None:
            has_key = bool(client.api_key)
            self._line("API Key", OK if has_key else WARN,
                       "已配置 (%d 字符)" % len(client.api_key) if has_key
                       else "未配置 (SysConfig raccoonx_api_key / env RACCOONX_API_KEY)")

        # ---------- 4. /api/reports 通道 ----------
        if client is not None:
            try:
                reports = client.list_reports()
                self._line("GET /api/reports 通道", OK,
                           "%d 份报告" % len(reports))
            except RaccoonXError as exc:
                self._line("GET /api/reports 通道", BAD, str(exc))
            except Exception as exc:  # noqa: BLE001
                self._line("GET /api/reports 通道", BAD, str(exc))

        # ---------- 5. 实例凭据可解密率 ----------
        from sql.models import Instance

        instances = list(Instance.objects.all()[:20])
        if not instances:
            self._line("实例凭据", WARN, "库里没有实例")
        else:
            ok_cnt = 0
            failed = []
            for inst in instances:
                try:
                    creds = get_inspect_creds(inst, detect_port=False)
                    if creds.get("user"):
                        ok_cnt += 1
                    else:
                        failed.append("%s(空用户名)" % inst.instance_name)
                except Exception as exc:  # noqa: BLE001
                    failed.append("%s(%s)" % (inst.instance_name, exc))
            level = OK if ok_cnt == len(instances) else (
                WARN if ok_cnt else BAD
            )
            self._line("实例凭据可解密", level,
                       "%d/%d 可用%s" % (
                           ok_cnt, len(instances),
                           "; 失败: " + ", ".join(failed[:5]) if failed else "",
                       ))

        # ---------- 6. 任务状态分布 ----------
        from django.db.models import Count

        counts = {}
        for row in InspectTask.objects.values("status").annotate(n=Count("id")):
            counts[row["status"]] = row["n"]
        self._line("巡检任务状态分布", OK if counts else WARN,
                   ", ".join("%s=%d" % (k, v) for k, v in sorted(counts.items()))
                   or "暂无任务")

        # ---------- 7. 僵尸任务 ----------
        zombies = InspectTask.objects.filter(
            status__in=("queued", "running"),
        ).order_by("created_at")
        if zombies.exists():
            self.stdout.write("")
            self.stdout.write("  ⚠ 卡在 queued/running 的任务 (可能是僵尸):")
            for t in zombies[:20]:
                age = (timezone.now() - t.created_at).total_seconds() / 60.0
                self.stdout.write(
                    "    #%-5s %-20s %-8s 已 %.0f 分钟  %s" % (
                        t.id, t.instance.instance_name[:20], t.status, age,
                        (t.error_message or "")[:60],
                    ),
                )
        else:
            self._line("僵尸任务", OK, "无")

        self.stdout.write("=" * 68)

    def _line(self, name, level, detail):
        mark = {OK: "✔", WARN: "!", BAD: "✘"}.get(level, "?")
        self.stdout.write("  %s %-26s %s" % (mark, name, detail))
