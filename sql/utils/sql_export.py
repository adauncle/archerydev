# -*- coding: utf-8 -*-
"""v0 数据导出工单 (DBA-bug 17) 异步任务: 跑 SQL -> 导出 CSV/XLSX -> 通知.

10/9 v0 拍板: 阿达叔叔按我建议决策
- 导出格式: CSV + XLSX
- 数据量上限: 1 万行 (max_export_rows)
- 文件交付: 邮件附件 (后续 v1 改 OSS 链接)
- 审批流: 复用 SQL 上线 (current_audit 走审批, auto_pass 走 callback)
- 范围: MVP (不含数据脱敏/定时/增量)

CUSTOM-MODIFIED: @ 2026-10-09 @ mavis
关联: docs/changelogs/2026-10-09_v0-sql-export-workflow.md
"""
import os
import csv
import time
import logging
import zipfile
import datetime
import hashlib
import traceback
import tempfile
import shutil

from decimal import Decimal

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger("default")


# ===========================================================================
# 数据导出工单的资源组 / 审批组候选
# ===========================================================================
#
## CUSTOM-MODIFIED: 审批组选组逻辑根治 @ 2026-11-02 @ mavis
## 关联: docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md
##
## 背景 (110 prod 实战):
##   之前 `sql/views.py` 里**有两份拷贝**的「选资源组」逻辑 (提交页 view + 提交端点):
##       for g in instance.resource_group.filter(...).order_by("group_id"):
##           if 配了 SQL_EXPORT 审批流: selected_rg = g; break
##   —— 按 group_id 升序取【第一个】命中的。
##
##   实例「ETC-本地查询」(110 prod id=29) 关联 4 个资源组, 其中 3 个都配了导出审批流
##   (13 prod 业务部 / 20 prod bigdata 查询 / 21 prod core for etc 本地查询)
##   → 永远选中 group_id 最小的 13 → 审批流走成「大数据组」, 而该组只有 1 个人。
##   这是**审批权限绕过风险**, 不只是页面显示错。
##
## 根治:
##   1. 候选列表只有这一个来源 (本模块), 消除两份拷贝
##   2. 候选 > 1 时**必须显式指定**, 且必须在候选集合内 (防越权)
##   3. 提交页把候选列出来让人选, 默认选名字最匹配的那个

class ExportGroupError(Exception):
    """选不出 / 选错资源组。message 直接给业务方看。"""


def _export_group_match_score(instance_name, group_name):
    """实例名与资源组名的匹配得分（命中词越多分越高）。

    实例名按分隔符切词，每个词在资源组名里做子写串匹配。

    例: 实例名「ETC-本地查询」→ 切词 ["ETC", "本地查询"]
        资源组名「prod core for etc 本地查询」→ 两个都命中 → 得分 2（最高，排第一）
        资源组名「prod bigdata 查询」→ 一个都不命中 → 得分 0
    """
    import re

    words = [
        w for w in re.split(r"[^0-9A-Za-z一-鿿]+", instance_name or "")
        if w
    ]
    if not words:
        return 0
    haystack = (group_name or "").lower()
    return sum(1 for w in words if w.lower() in haystack)


def list_export_group_candidates(instance):
    """列出数据导出工单可用的资源组候选（配了 SQL_EXPORT 审批流的那些）。

    ## CUSTOM-MODIFIED: @ 2026-11-02 @ mavis
    ## 关联 changelog: 2026-11-02_sql-export-audit-group-pick-fix.md §5.2

    Returns:
        list[dict] —— 每个候选含:
            group_id          资源组 id
            group_name        资源组名
            audit_auth_groups 原始的审批组 id 串（逗号分隔）
            audit_flow        审批组中文名（"->" 拼接）
            score             与实例名的匹配得分（越大越像）
        按 score 降序、group_id 升序排列。
    """
    from django.contrib.auth.models import Group

    from common.utils.const import WorkflowType
    from sql.models import WorkflowAuditSetting

    candidates = []
    groups = instance.resource_group.filter(is_deleted=0).order_by("group_id")
    for g in groups:
        setting = WorkflowAuditSetting.objects.filter(
            workflow_type=WorkflowType.SQL_EXPORT, group_id=g.group_id,
        ).first()
        if not setting:
            continue
        names = []
        for aid in [x for x in (setting.audit_auth_groups or "").split(",") if x.strip()]:
            try:
                names.append(Group.objects.get(id=int(aid)).name)
            except Exception:  # noqa: BLE001 —— 组被删了也要能显示出来
                names.append("id=%s" % aid)
        candidates.append({
            "group_id": g.group_id,
            "group_name": g.group_name,
            "audit_auth_groups": setting.audit_auth_groups,
            "audit_flow": "->".join(names) or "未配置审批流",
            "score": _export_group_match_score(instance.instance_name, g.group_name),
        })
    candidates.sort(key=lambda c: (-c["score"], c["group_id"]))
    return candidates


def resolve_export_group(instance, requested_group_id=None):
    """定数据导出工单落在哪个资源组。

    ## CUSTOM-MODIFIED: @ 2026-11-02 @ mavis
    ## 关联 changelog: 2026-11-02_sql-export-audit-group-pick-fix.md §5.2

    规则:
      - 候选 0 个  → 抛 ExportGroupError（该实例所属资源组都没配导出审批流）
      - 候选 1 个  → 自动用（忽略传入值）
      - 候选 >1 个 → **必须显式指定**; 传入值不在候选集合里 → 抛 ExportGroupError

    ⚠️ 不再「静默按 group_id 升序取第一个」—— 那是 110 prod 选错审批组的根因。

    Args:
        instance: Instance 对象
        requested_group_id: 前端传来的资源组 id（可空）

    Returns:
        tuple[dict, list[dict]] —— (选中的候选, 全部候选)

    Raises:
        ExportGroupError
    """
    candidates = list_export_group_candidates(instance)
    if not candidates:
        raise ExportGroupError(
            "实例 %s 关联的资源组都没有配置「数据导出」审批流, 请联系 DBA 配置" % (
                instance.instance_name,
            )
        )

    if len(candidates) == 1:
        return candidates[0], candidates

    if requested_group_id in (None, "", "0"):
        raise ExportGroupError(
            "实例 %s 关联了多个资源组(%s), 请在提交页选择用哪个资源组" % (
                instance.instance_name,
                "、".join("%s" % c["group_name"] for c in candidates),
            )
        )

    try:
        wanted = int(requested_group_id)
    except (TypeError, ValueError):
        raise ExportGroupError("资源组 ID 不合法: %r" % (requested_group_id,))

    for c in candidates:
        if c["group_id"] == wanted:
            return c, candidates

    raise ExportGroupError(
        "选择的资源组不在本实例的可选范围内(可选: %s)" % (
            "、".join("%s(id=%s)" % (c["group_name"], c["group_id"]) for c in candidates),
        )
    )



def _export_root() -> str:
    """导出文件存储根目录. 跟 offlinedownload.py DynamicStorage 分离, 简化 v0.

    默认值: 跟 BASE_DIR 拼 (134 dev = /opt/archery/prod/exports, 110 prod = /dbdata/archery_v114_c9236a0/exports)
    覆盖: settings.CUSTOM_SQL_EXPORT_ROOT (业务方想放 /data/sqlexport 也行)
    """
    custom = getattr(settings, "CUSTOM_SQL_EXPORT_ROOT", None)
    if custom:
        root = custom
    else:
        base_dir = getattr(settings, "BASE_DIR", "/opt/archery/prod")
        root = os.path.join(base_dir, "exports")
    os.makedirs(root, exist_ok=True)
    return root


def _save_csv(file_path: str, result, columns) -> int:
    """写 CSV (utf-8 + BOM, Excel 友好). 复用 offlinedownload.py save_csv 风格."""
    with open(file_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)
        if columns:
            w.writerow(columns)
        for row in result:
            w.writerow(["null" if v is None else v for v in row])
    return os.path.getsize(file_path)


# ===========================================================================
# XLSX 单元格取值 —— 防大整数精度丢失
# ===========================================================================
#
## CUSTOM-MODIFIED: 2026-12-11 @ mavis
## 关联: docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md
##
## 根因 (生产数据导出工单 #63):
##   openpyxl 写数值时用 "%.16g" % value (openpyxl.compat.safe_string),
##   超过 16 位有效数字的整数会被**截断**:
##       380418490495991810 -> '3.804184904959918e+17'
##   Excel 读回来就是 380418490495991800 —— 末几位变成 0。
##   CSV 走 csv.writer -> str(v), 所以 CSV 一直是准的 (用户对比 CSV 发现没问题)。
##
## 修法:
##   超出 Excel 数值精度的整数/Decimal 一律以**文本**写入 (文本 Excel 一个字符都不改);
##   其余值维持数值 —— 单价/次数/日期仍然可以求和。
##
## 阈值取 10**15 的理由:
##   Excel 单元格 General 格式只显示 **15 位十进制有效数字**,
##   10**15 以下存成数值既能精确表示也能精确显示;
##   再往上必须用文本 —— 否则光 Excel 的显示就会把末位舍成 0。
##
## Decimal 另按「有效数字位数」判定 (不能只看量级):
##   DECIMAL(20,4) 的 12345678901234.5678 量级只有 1.2e13 (小于 10**15),
##   但有效数字有 18 位 —— 存成数值照样会被 %.16g 截成 12345678901234.57,
##   4 位小数直接丢 2 位。⇒ Decimal 一律按有效数字位数判。

_EXCEL_EXACT_INT_LIMIT = 10 ** 15
_EXCEL_MAX_SIGNIFICANT_DIGITS = 15


def _decimal_significant_digits(value: Decimal) -> int:
    """Decimal 的有效数字位数 (去掉末尾无意义的 0)。

    ## CUSTOM-MODIFIED: 2026-12-11 @ mavis
    ## 关联: docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md
    """
    try:
        # normalize() 去掉末尾无意义的 0: 15.50 -> 15.5 (3 位), 100 -> 1E+2 (1 位)
        return len(value.normalize().as_tuple().digits)
    except Exception:
        return len(value.as_tuple().digits)


def _xlsx_cell_value(value):
    """把要写进 XLSX 单元格的值转成「Excel 读回来不会改写」的形态。

    ## CUSTOM-MODIFIED: 2026-12-11 @ mavis
    ## 关联: docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        # bool 是 int 的子类, 必须先判, 否则 True/False 会被当整数处理
        return value
    if isinstance(value, int):
        return str(value) if abs(value) >= _EXCEL_EXACT_INT_LIMIT else value
    if isinstance(value, Decimal):
        # Decimal 本身是精确的, 但 openpyxl 写数值时同样会 %.16g 截断
        # 判据是「有效数字位数」而不是量级 —— 小金额 + 多位小数一样存不下
        if _decimal_significant_digits(value) > _EXCEL_MAX_SIGNIFICANT_DIGITS:
            return str(value)
        return value
    if isinstance(value, float):
        # float 在读库时就可能已经丢精度; 超限的转文本, 至少不再被 openpyxl 二次截断
        if abs(value) >= _EXCEL_EXACT_INT_LIMIT:
            if value.is_integer():
                # 用 str(int()) 避免科学计数法 (1e16 -> '10000000000000000')
                return str(int(value))
            return repr(value)
        return value
    return value


def _save_xlsx(file_path: str, result, columns) -> int:
    """写 XLSX (用 openpyxl). 复用 offlinedownload.py save_xlsx 风格.

    ## CUSTOM-MODIFIED: 2026-12-11 超限整数写文本, 防精度丢失 @ mavis
    ## 关联: docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md
    """
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    if columns:
        ws.append(columns)
    for row in result:
        ws.append([_xlsx_cell_value(v) for v in row])
    wb.save(file_path)
    return os.path.getsize(file_path)


def _save_format_file(export, result, columns, temp_dir: str) -> str:
    """按 export.export_format (csv/xlsx) 写文件, 返回文件名."""
    timestamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    hash_value = hashlib.sha256(os.urandom(32)).hexdigest()[:8]
    base = f"{export.db_name}_{timestamp}_{hash_value}"
    ext = export.export_format
    file_name = f"{base}.{ext}"
    file_path = os.path.join(temp_dir, file_name)
    if ext == "csv":
        _save_csv(file_path, result, columns)
    elif ext == "xlsx":
        _save_xlsx(file_path, result, columns)
    else:
        raise ValueError(f"Unsupported export_format: {ext}")
    # 压缩成 zip (跟 offlinedownload.py 一致)
    zip_name = f"{base}.zip"
    zip_path = os.path.join(temp_dir, zip_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(file_path, os.path.basename(file_path))
    return zip_name


def do_sql_export(export_id: int) -> dict:
    """异步任务: 跑 SqlExportWorkflow 工单的 SQL, 导出 CSV/XLSX, 写 file_path.

    入参: export_id (SqlExportWorkflow.id)
    返回: dict {status, file_path, file_size, row_count, error_msg}
    """
    import re
    from sql.models import SqlExportWorkflow
    from sql.engines import get_engine

    export = SqlExportWorkflow.objects.get(id=export_id)
    logger.info(f"[do_sql_export] start export_id={export_id} title={export.title}")

    # 1. 改 status=4 (导出中), 记录开始
    export.status = 4
    export.save(update_fields=["status", "sys_time"])

    ## CUSTOM-MODIFIED: v0.1 (DBA-bug 18) 用工单 max_rows 字段 @ 2026-10-09 @ mavis
    ## 关联: docs/changelogs/2026-10-09_v0-sql-export-v0.1-query-export-button.md
    ## 业务: 10/9 18:25 阿达叔叔拍板按用户查询权限申请返回行数
    ##       v0-beta 走 SysConfig.max_export_rows 全局 1万, v0.1 改用每工单 max_rows 字段
    ##       兜底 10000 (兼容历史 / 异常)
    max_rows = export.max_rows if export.max_rows and export.max_rows > 0 else 10000

    start_time = time.time()
    try:
        # 2. 跑 SQL
        engine = get_engine(instance=export.instance)
        full_sql = export.sql_content

        # 2a. 注入 LIMIT N (按用户查询权限, 默认 max_rows)
        #     仅当 SQL 中没有显式 LIMIT 时注入, 防止覆盖业务方原本的 LIMIT
        #     注意: 只改 query 用的 final_sql, 不动 export.sql_content (详情页/通知邮件显示原 SQL)
        sql_stripped = full_sql.rstrip().rstrip(";").rstrip()
        if not re.search(r"\blimit\s+\d+", sql_stripped, re.IGNORECASE):
            final_sql = sql_stripped + f" LIMIT {int(max_rows)}"
            logger.info(
                f"[do_sql_export] limit injected: {max_rows} rows "
                f"(user max_rows={export.max_rows})"
            )
        else:
            final_sql = full_sql
            logger.info(
                f"[do_sql_export] SQL already has LIMIT, keep as-is "
                f"(user max_rows={export.max_rows})"
            )

        result_set = engine.query(
            db_name=export.db_name,
            sql=final_sql,
            max_execution_time=max_rows * 1000,  # ms
        )
        if result_set.error:
            raise Exception(result_set.error)

        columns = result_set.column_list or []
        rows = result_set.rows or []
        actual_rows = result_set.affected_rows or len(rows)

        # 3. 写文件 + 压缩
        with tempfile.TemporaryDirectory() as temp_dir:
            file_name = _save_format_file(export, rows, columns, temp_dir)
            tmp_zip = os.path.join(temp_dir, file_name)
            # 4. 拷贝到 exports 根目录
            export_root = _export_root()
            final_path = os.path.join(export_root, file_name)
            shutil.copy2(tmp_zip, final_path)
            file_size = os.path.getsize(final_path)

        # 5. 写回 SqlExportWorkflow
        export.status = 5  # 导出完成
        export.file_path = final_path
        export.file_size = file_size
        export.row_count = actual_rows
        export.finished_at = timezone.now()
        export.save(update_fields=[
            "status", "file_path", "file_size", "row_count", "finished_at", "sys_time"
        ])

        elapsed = round(time.time() - start_time, 3)
        logger.info(
            f"[do_sql_export] done export_id={export_id} file={final_path} "
            f"size={file_size} rows={actual_rows} elapsed={elapsed}s"
        )

        # 6. 通知申请人 (邮件 + 钉钉, 失败不阻塞)
        try:
            notify_for_sql_export(export.id)
        except Exception as e:
            logger.warning(f"[do_sql_export] notify fail export_id={export_id}: {e}")

        return {
            "status": "ok",
            "file_path": final_path,
            "file_size": file_size,
            "row_count": actual_rows,
            "elapsed": elapsed,
        }

    except Exception as e:
        # 6. 失败 -> status=6 + error_msg
        err = f"{type(e).__name__}: {e}"
        logger.error(
            f"[do_sql_export] fail export_id={export_id}\n{err}\n{traceback.format_exc()}"
        )
        export.status = 6  # 导出失败
        export.error_msg = err[:2000]
        export.finished_at = timezone.now()
        export.save(update_fields=[
            "status", "error_msg", "finished_at", "sys_time"
        ])
        return {"status": "fail", "error": err}


def notify_for_sql_export(export_id: int) -> dict:
    """通知申请人: 邮件附件 (zip) + 钉钉文本 (申请名/链接).

    10/9 v0 拍板: 邮件附件交付 (v0), 钉钉文本通知 (v0 顺手做)
    入参: export_id
    返回: dict {mail_status, dingtalk_status, error}
    """
    from sql.models import SqlExportWorkflow, Users
    from common.config import SysConfig
    from common.utils.sendmsg import MsgSender  # 邮件发送工具, 上游 Archery 提供

    export = SqlExportWorkflow.objects.get(id=export_id)
    user = Users.objects.get(username=export.user_name)
    mail_to = user.email
    dingtalk_webhook = SysConfig().get("dingtalk_webhook", "")

    result = {"mail_status": "skip", "dingtalk_status": "skip"}

    # 1. 邮件附件
    if export.status == 5 and export.file_path and os.path.exists(export.file_path):
        try:
            subject = f"[Archery 数据导出] {export.title} 已就绪"
            body = (
                f"<p>你好 {export.user_display or export.user_name},</p>"
                f"<p>你提交的数据导出工单 <b>{export.title}</b> 已完成, 请查收附件.</p>"
                f"<p>导出格式: {export.export_format.upper()} (含 zip 压缩包)</p>"
                f"<p>导出行数: {export.row_count}</p>"
                f"<p>文件大小: {export.file_size} bytes</p>"
                f"<p>实例: {export.instance.instance_name} / 库: {export.db_name}</p>"
                f"<p>工单 ID: {export.id}  完成时间: {export.finished_at}</p>"
                f"<p>SQL: <pre>{export.sql_content[:500]}</pre></p>"
            )
            mailer = MsgSender()
            # 附件发送: MsgSender.send_email 接受 filename_list 关键字
            mailer.send_email(
                subject=subject,
                body=body,
                to=[mail_to],
                filename_list=[export.file_path],
            )
            result["mail_status"] = "ok"
        except Exception as e:
            result["mail_status"] = f"fail: {e}"
            logger.error(
                f"[notify_for_sql_export] mail fail export_id={export_id}: {e}"
            )
    else:
        result["mail_status"] = "skip (export failed or file missing)"

    # 2. 钉钉文本通知 (跟 sql/notify.py 现有 dingtalk 通知风格一致)
    if dingtalk_webhook and export.status == 5:
        try:
            import requests
            content = (
                f"## 数据导出完成\n"
                f"- 工单: {export.title}\n"
                f"- 实例: {export.instance.instance_name} / 库: {export.db_name}\n"
                f"- 格式: {export.export_format}\n"
                f"- 行数: {export.row_count}\n"
                f"- 大小: {export.file_size} bytes\n"
                f"- 邮件: {result['mail_status']}\n"
                f"- 申请人: {export.user_display or export.user_name}"
            )
            requests.post(
                dingtalk_webhook,
                json={
                    "msgtype": "markdown",
                    "markdown": {"title": f"数据导出 {export.title}", "text": content},
                },
                timeout=10,
            )
            result["dingtalk_status"] = "ok"
        except Exception as e:
            result["dingtalk_status"] = f"fail: {e}"
            logger.warning(
                f"[notify_for_sql_export] dingtalk fail export_id={export_id}: {e}"
            )
    return result
