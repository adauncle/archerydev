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

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger("default")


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


def _watermark_context(export) -> dict:
    """v0.9.8 (DBA-bug 41) 水印/溯源上下文. 提取给 XLSX/CSV 共用.

    返回:
      - now: 导出时间字符串 (Excel/CSV 友好格式)
      - hash8: 8 字符随机 hash (跟文件名 hash 区分, 这里是溯源)
      - wm_value: 溯源完整字符串 "wf{id}|{user}|{now}|{hash8}"
    """
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    hash_value = hashlib.sha256(os.urandom(32)).hexdigest()[:8]
    wm_value = f"wf{export.id}|{export.user_name}|{timestamp}|{hash_value}"
    return {
        "now": timestamp,
        "hash8": hash_value,
        "wm_value": wm_value,
    }


def _font_path() -> str:
    """v0.9.8.1 (DBA-bug 41 加固) 中文字体路径. wqy-zenhei.ttc 16MB, 跟代码同目录."""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "fonts", "wqy-zenhei.ttc")


def _make_watermark_png(export, wm: dict) -> bytes:
    """v0.9.8.1 (DBA-bug 41 加固) 生成 XLSX 背景水印 PNG (PIL + wqy-zenhei.ttc).

    设计:
      - 1200x900 半透明 PNG (alpha=200 业务方能看清, 但不挡数据)
      - 文字 'Archery · 内部资料 · wf{id} · 严禁外传' 60pt 浅灰半透明
      - 旋转 -30 度, 4 行斜铺 (覆盖整个 sheet)
      - 用 bytes (BytesIO) 传给 openpyxl add_image (避免落临时文件)
    """
    from io import BytesIO
    from PIL import Image, ImageDraw, ImageFont

    font_path = _font_path()
    if not os.path.exists(font_path):
        # 字体缺失 fallback: 返回空 bytes (跳过水印, 不报错, 业务方仍能拿到 XLSX)
        logger.warning(f"[watermark] font missing: {font_path}, skip watermark")
        return b""

    W, H = 1200, 900
    text = f"Archery · 内部资料 · wf{export.id} · 严禁外传"
    font_size = 60
    # 浅灰但 alpha=200 (v0.9.8.1.1 调整: 原 90 太透明 WPS 看不到, 200 兼顾可见 + 不挡数据)
    fill = (180, 180, 180, 200)

    # 白色背景 + 4 行斜水印 (PIL 把白底当 alpha mask 一起写)
    img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    font = ImageFont.truetype(font_path, font_size)
    for y_offset in [0, 220, 440, 660]:
        tmp = Image.new("RGBA", (W, 200), (255, 255, 255, 255))
        tmp_draw = ImageDraw.Draw(tmp)
        tmp_draw.text((20, 50), text, font=font, fill=fill)
        rotated = tmp.rotate(-30, expand=True)
        # 用浅灰文字作为 alpha mask (WPS / Excel 都能看)
        img.paste(rotated, (0, y_offset), rotated)

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _save_csv(file_path: str, result, columns, export) -> int:
    """v0.9.8 (DBA-bug 41) 写 CSV (utf-8 + BOM) + 顶部 # 水印注释行.

    ## CUSTOM-MODIFIED: v0.9.8 (DBA-bug 41) CSV 顶部加水印注释行 @ 2026-10-14 @ mavis
    ## 关联: docs/changelogs/2026-10-14_v0.9.8-sqlexport-watermark.md
    ## 业务: 10/14 13:48 阿达叔叔提, 查询导出文件增加水印, 避免数据泄露
    ## 修法: 写 # 注释行 (Excel/WPS 打开会显示成第 1 行), hash 在注释里 (不每行加列)
    """
    wm = _watermark_context(export)
    with open(file_path, "w", newline="", encoding="utf-8-sig") as f:
        # 顶部 1 行 # 注释 (业务方打开看到 "内部资料 · 严禁外传" 标识)
        wm_line = (
            f"# Archery · 内部资料 · 严禁外传 · "
            f"wf{export.id} · {export.user_name} · "
            f"{wm['now']} · {wm['hash8']}"
        )
        f.write(wm_line + "\r\n")
        # 正常 CSV 表头 + 数据
        w = csv.writer(f, quoting=csv.QUOTE_ALL)
        if columns:
            w.writerow(columns)
        for row in result:
            w.writerow(["null" if v is None else v for v in row])
    return os.path.getsize(file_path)


def _save_xlsx(file_path: str, result, columns, export) -> int:
    """v0.9.8.1 (DBA-bug 41 加固) 写 XLSX (openpyxl) + Header/Footer + sheet 名 + 溯源列 + 背景 PNG 水印.

    ## CUSTOM-MODIFIED: v0.9.8 (DBA-bug 41) XLSX 水印三件套 @ 2026-10-14 @ mavis
    ## 关联: docs/changelogs/2026-10-14_v0.9.8-sqlexport-watermark.md
    ## 业务: 10/14 13:48 阿达叔叔提, 查询导出文件增加水印, 避免数据泄露
    ## 修法: (1) Header/Footer (打印/预览/打开都看到)
    ##       (2) sheet 名 'archery_wf{id}' (tab 标识)
    ##       (3) 溯源列 '__archery_wm__' (每行 wf{id}|{user}|{now}|{hash8}, 复制带走仍可溯源)
    ##       (4) PNG 背景水印 (v0.9.8.1 加固: PIL + wqy-zenhei.ttc, 斜大字 'Archery · 内部资料' 铺满,
    ##            业务方不能简单删除, 截图/打印/打开都看到斜大字背景)
    """
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.drawing.image import Image as XLImage

    wm = _watermark_context(export)
    user_name = export.user_name
    instance_name = export.instance.instance_name if export.instance else "?"
    db_name = export.db_name or "?"

    wb = Workbook()
    ws = wb.active
    # (2) sheet 名: archery_wf4940 (默认 'Sheet' 改掉, Excel sheet 名 ≤31 字符)
    ws.title = f"archery_wf{export.id}"[:31]

    # 数据列 + 溯源列 (__archery_wm__ 加在最右, 双下划线前缀业务方 SQL 不 select)
    data_columns = list(columns) if columns else []
    data_columns.append("__archery_wm__")
    wm_col_idx = len(data_columns)

    if data_columns:
        ws.append(data_columns)
    for row in result:
        ws.append(["" if v is None else v for v in row] + [wm["wm_value"]])

    # (1) Header / Footer (灰色 10pt, 业务方打印/预览/打开都能看到)
    ws.oddHeader.left.text = "Archery · 内部资料 · 严禁外传"
    ws.oddHeader.center.text = f"申请人: {user_name} · 审批人: 研发组长"
    ws.oddHeader.right.text = f"工单 ID: wf{export.id} · 实例: {instance_name}"
    ws.oddFooter.left.text = f"实例/库: {instance_name} / {db_name}"
    ws.oddFooter.center.text = f"导出时间: {wm['now']}"
    ws.oddFooter.right.text = "机密等级: 内部"
    for header in (ws.oddHeader, ws.oddFooter):
        for pos in ("left", "center", "right"):
            getattr(header, pos).size = 10
            getattr(header, pos).color = "808080"

    # (3) 溯源列样式: 灰底 + 小字 (视觉干扰小, 选中复制仍能带走)
    if ws.max_row >= 1:
        header_cell = ws.cell(row=1, column=wm_col_idx)
        header_cell.fill = PatternFill(
            start_color="f0f0f0", end_color="f0f0f0", fill_type="solid"
        )
        header_cell.font = Font(name="Arial", size=10, color="808080", bold=True)
        for row_idx in range(2, ws.max_row + 1):
            cell = ws.cell(row=row_idx, column=wm_col_idx)
            cell.fill = PatternFill(
                start_color="fafafa", end_color="fafafa", fill_type="solid"
            )
            cell.font = Font(name="Arial", size=9, color="999999")
    # 溯源列窄一些 (50 chars hash 已经够)
    col_letter = ws.cell(row=1, column=wm_col_idx).column_letter
    ws.column_dimensions[col_letter].width = 50

    # (4) PNG 背景水印 (v0.9.8.1 加固: 业务方一删/截图就没了 → 改斜大字背景)
    #     PIL 生成 1200x900 PNG, 含 4 行斜大字 'Archery · 内部资料 · wf{id} · 严禁外传'
    #     v0.9.8.1.1: 改 TwoCellAnchor (A1→Z200) 拉伸整个 sheet
    #       原因: WPS 对 OneCellAnchor + 半透明 PNG 不显示, TwoCellAnchor 拉伸整 sheet 必显示
    png_bytes = _make_watermark_png(export, wm)
    if png_bytes:
        img = XLImage(BytesIO(png_bytes))
        from openpyxl.drawing.spreadsheet_drawing import (
            TwoCellAnchor, AnchorMarker
        )
        anchor = TwoCellAnchor(
            editAs="oneCell",
            _from=AnchorMarker(col=0, colOff=0, row=0, rowOff=0),
            to=AnchorMarker(col=25, colOff=0, row=200, rowOff=0),
        )
        img.anchor = anchor
        ws.add_image(img)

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
        ## CUSTOM-MODIFIED: v0.9.8 (DBA-bug 41) _save_csv 加 export 入参 @ 2026-10-14 @ mavis
        _save_csv(file_path, result, columns, export)
    elif ext == "xlsx":
        ## CUSTOM-MODIFIED: v0.9.8 (DBA-bug 41) _save_xlsx 加 export 入参 @ 2026-10-14 @ mavis
        _save_xlsx(file_path, result, columns, export)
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
