## CUSTOM-MODIFIED: 会话管理「事务信息 / 锁信息」展示逻辑修复 @ 2026-10-30 @ mavis
## 关联 changelog: docs/changelogs/2026-10-30_db-diagnostic-trx-lock-display-fix.md
##
## 影响视图:
##   - trxandlocks()  锁等待之外补「当前已持有的锁」(held_locks) + 统计 + 降级 warning
##   - innodb_trx()   透传引擎层 warning, 错误走 _friendly_error() 友好化
##   - _friendly_error()  新增: MySQL 原始报错 -> DBA 可直接行动的中文提示
import logging
import traceback
import MySQLdb

# import simplejson as json
import json
from django.contrib.auth.decorators import permission_required

from django.http import HttpResponse

from sql.engines import get_engine
from common.utils.extend_json_encoder import ExtendJSONEncoder, ExtendJSONEncoderBytes
from sql.utils.resource_group import user_instances
from .models import Instance

logger = logging.getLogger("default")


## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增
def _friendly_error(msg):
    """把 MySQL 原始报错翻译成 DBA 能直接行动的中文提示

    上游直接把 (1142, "SELECT command denied to user ...") 之类丢给前端，
    用户分不清「没数据」和「没权限查不到」，也不知道该去补哪个权限。
    """
    if not msg:
        return "查询失败，未返回错误详情"
    low = str(msg).lower()
    if "process privilege" in low or "super privilege" in low:
        return (
            "该实例的账号缺少 PROCESS 权限，无法查看事务 / 锁信息。"
            "请 DBA 执行：GRANT PROCESS ON *.* TO '用户名'@'主机';"
            "（MySQL 原始报错：{}）".format(msg)
        )
    if "command denied" in low or "access denied" in low:
        return (
            "该实例的账号权限不足，无法读取所需的系统视图"
            "（INNODB_TRX 需要 PROCESS 权限；锁明细与 SQL 文本需要 performance_schema 的 SELECT 权限）。"
            "请 DBA 补齐对应权限后再看本页。（MySQL 原始报错：{}）".format(msg)
        )
    return str(msg)


## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增
def _int_param(value, default=0):
    """把 POST 传进来的字符串安全转成 int（非法值回落到默认值）

    上游视图直接 int(request.POST[...])，遇到空串/非数字会 500；
    这里所有来自前端的数值参数都走这个函数。
    """
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增
def _safe_held_locks(query_engine):
    """取「当前已持有的锁」，失败只降级不阻断主流程

    返回: (held_locks_list, warning)
    """
    getter = getattr(query_engine, "held_locks", None)
    if not callable(getter):
        return [], ""
    try:
        res = getter()
    except Exception as e:  # noqa: BLE001 —— 降级优先于报错
        return [], "读取「当前已持有的锁」失败：{}".format(e)
    if res is None:
        return [], ""
    if getattr(res, "error", None):
        return [], (
            "「当前已持有的锁」不可用：读取失败"
            "（该实例账号可能缺少 PROCESS / performance_schema 的 SELECT 权限）：{}".format(res.error)
        )
    try:
        return res.to_dict(), ""
    except Exception as e:  # noqa: BLE001
        return [], "「当前已持有的锁」解析失败：{}".format(e)


# 问题诊断--进程列表
@permission_required("sql.process_view", raise_exception=True)
def process(request):
    instance_name = request.POST.get("instance_name")
    command_type = request.POST.get("command_type")
    request_kwargs = {
        key: value for key, value in request.POST.items() if key != "command_type"
    }

    try:
        instance = user_instances(request.user).get(instance_name=instance_name)
    except Instance.DoesNotExist:
        result = {"status": 1, "msg": "你所在组未关联该实例", "data": []}
        return HttpResponse(json.dumps(result), content_type="application/json")

    query_engine = get_engine(instance=instance)
    query_result = None
    # processlist方法已提升为父类方法，简化此处的逻辑。进程添加新数据库支持时，改前端即可。
    query_result = query_engine.processlist(command_type=command_type, **request_kwargs)
    if query_result:
        if not query_result.error:
            processlist = query_result.to_dict()
            result = {"status": 0, "msg": "ok", "rows": processlist}
        else:
            result = {"status": 1, "msg": query_result.error}

    # 返回查询结果
    # ExtendJSONEncoderBytes 使用json模块，bigint_as_string只支持simplejson
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoderBytes), content_type="application/json"
    )


# 问题诊断--通过线程id构建请求 这里只是用于确定将要kill的线程id还在运行
@permission_required("sql.process_kill", raise_exception=True)
def create_kill_session(request):
    instance_name = request.POST.get("instance_name")
    thread_ids = request.POST.get("ThreadIDs")

    try:
        instance = user_instances(request.user).get(instance_name=instance_name)
    except Instance.DoesNotExist:
        result = {"status": 1, "msg": "你所在组未关联该实例", "data": []}
        return HttpResponse(json.dumps(result), content_type="application/json")

    result = {"status": 0, "msg": "ok", "data": []}
    query_engine = get_engine(instance=instance)
    try:
        result["data"] = query_engine.get_kill_command(json.loads(thread_ids))
    except AttributeError:
        result = {
            "status": 1,
            "msg": "暂时不支持{}类型数据库通过进程id构建请求".format(instance.db_type),
            "data": [],
        }
        return HttpResponse(json.dumps(result), content_type="application/json")
    # 返回查询结果
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoder, bigint_as_string=True),
        content_type="application/json",
    )


# 问题诊断--终止会话 这里是实际执行kill的操作
@permission_required("sql.process_kill", raise_exception=True)
def kill_session(request):
    instance_name = request.POST.get("instance_name")
    thread_ids = request.POST.get("ThreadIDs")
    result = {"status": 0, "msg": "ok", "data": []}

    try:
        instance = user_instances(request.user).get(instance_name=instance_name)
    except Instance.DoesNotExist:
        result = {"status": 1, "msg": "你所在组未关联该实例", "data": []}
        return HttpResponse(json.dumps(result), content_type="application/json")

    engine = get_engine(instance=instance)
    r = None
    if instance.db_type in ["mysql", "doris", "clickhouse"]:
        r = engine.kill(json.loads(thread_ids))
    elif instance.db_type == "mongo":
        r = engine.kill_op(json.loads(thread_ids))
    elif instance.db_type == "oracle":
        r = engine.kill_session(json.loads(thread_ids))
    elif instance.db_type == "tdengine":
        r = engine.kill_query(json.loads(thread_ids))
    else:
        result = {
            "status": 1,
            "msg": "暂时不支持{}类型数据库终止会话".format(instance.db_type),
            "data": [],
        }
        return HttpResponse(json.dumps(result), content_type="application/json")

    if r and r.error:
        result = {"status": 1, "msg": r.error, "data": []}
    # 返回查询结果
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoder, bigint_as_string=True),
        content_type="application/json",
    )


# 问题诊断--表空间信息
@permission_required("sql.tablespace_view", raise_exception=True)
def tablespace(request):
    instance_name = request.POST.get("instance_name")
    offset = int(request.POST.get("offset", 0))
    limit = int(request.POST.get("limit", 14))
    schema_search = request.POST.get("schema_search", "")
    try:
        instance = user_instances(request.user).get(instance_name=instance_name)
    except Instance.DoesNotExist:
        result = {"status": 1, "msg": "你所在组未关联该实例", "data": []}
        return HttpResponse(json.dumps(result), content_type="application/json")

    query_engine = get_engine(instance=instance)
    query_result = query_engine.tablespace(offset, limit, schema_search=schema_search)
    if not query_result.rows and not query_result.error:
        result = {
            "status": 1,
            "msg": "暂时不支持{}类型数据库的表空间信息查询".format(instance.db_type),
            "data": [],
        }
        return HttpResponse(json.dumps(result), content_type="application/json")

    if query_result.error:
        result = {"status": 1, "msg": query_result.error}
    else:
        table_space = query_result.to_dict()
        r = query_engine.tablespace_count(schema_search=schema_search)
        total = r.rows[0][0]
        result = {"status": 0, "msg": "ok", "rows": table_space, "total": total}
    # 返回查询结果
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoder, bigint_as_string=True),
        content_type="application/json",
    )


# 问题诊断--锁等待
@permission_required("sql.trxandlocks_view", raise_exception=True)
def trxandlocks(request):
    instance_name = request.POST.get("instance_name")

    try:
        instance = user_instances(request.user).get(instance_name=instance_name)
    except Instance.DoesNotExist:
        result = {"status": 1, "msg": "你所在组未关联该实例", "data": []}
        return HttpResponse(json.dumps(result), content_type="application/json")

    query_engine = get_engine(instance=instance)
    if instance.db_type == "mysql":
        query_result = query_engine.trxandlocks()
    elif instance.db_type == "oracle":
        query_result = query_engine.lock_info()
    else:
        result = {
            "status": 1,
            "msg": "暂时不支持{}类型数据库的锁等待查询".format(instance.db_type),
            "data": [],
        }
        return HttpResponse(json.dumps(result), content_type="application/json")

    if not query_result.error:
        trxandlocks = query_result.to_dict()
        result = {"status": 0, "msg": "ok", "rows": trxandlocks}
        # CUSTOM-MODIFIED: 2026-10-30 —— 补「当前已持有的锁」
        # 上游只查锁等待(data_lock_waits 的 INNER JOIN)，没有等待时必然 0 行
        # → 页面永远「没有找到数据」，用户既看不到实例上实际持有的锁，
        #   也无法区分「当前无阻塞」与「查不出来」。
        held_locks, held_warning = _safe_held_locks(query_engine)
        result["held_locks"] = held_locks
        result["stats"] = {
            "wait_count": len(trxandlocks),
            "held_lock_count": len(held_locks),
        }
        if held_warning:
            result["warning"] = held_warning
    else:
        result = {"status": 1, "msg": _friendly_error(query_result.error)}

    # 返回查询结果
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoder, bigint_as_string=True),
        content_type="application/json",
    )


# 问题诊断--事务信息
## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 口径对齐 DBA 日常事务查询
# 支持 min_duration（事务最短已持续秒数，0=全部）与 limit（最多返回行数），
# 并把实际生效的口径回传给前端，提示条按真实口径渲染而不是写死一句话。
@permission_required("sql.trx_view", raise_exception=True)
def innodb_trx(request):
    instance_name = request.POST.get("instance_name")
    min_duration = max(0, _int_param(request.POST.get("min_duration"), 0))
    limit = max(1, _int_param(request.POST.get("limit"), 500))

    try:
        instance = user_instances(request.user).get(instance_name=instance_name)
    except Instance.DoesNotExist:
        result = {"status": 1, "msg": "你所在组未关联该实例", "data": []}
        return HttpResponse(json.dumps(result), content_type="application/json")

    query_engine = get_engine(instance=instance)
    try:
        query_result = query_engine.get_long_transaction(
            thread_time=min_duration, limit=limit
        )
    except (AttributeError, TypeError):
        # AttributeError: 该引擎没有这个方法（上游用这个判断「不支持此数据库类型」）
        # TypeError: 有同名方法但不接受新参数（其它数据库类型的旧签名）
        result = {
            "status": 1,
            "msg": "暂时不支持{}类型数据库的长事务查询".format(instance.db_type),
            "data": [],
        }
        return HttpResponse(json.dumps(result), content_type="application/json")

    if not query_result.error:
        trx = query_result.to_dict()
        result = {
            "status": 0,
            "msg": "ok",
            "rows": trx,
            # 把实际生效的口径回传给前端，提示条按真实口径渲染
            "scope": {
                "min_duration": min_duration,
                "limit": limit,
                "returned": len(trx),
            },
        }
        # CUSTOM-MODIFIED: 2026-10-30 —— 透传引擎层降级 warning
        # （语句明细读不到时不让整张事务表查不出来）
        warning = getattr(query_result, "warning", None)
        if warning:
            result["warning"] = warning
    else:
        result = {"status": 1, "msg": _friendly_error(query_result.error)}

    # 返回查询结果
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoder, bigint_as_string=True),
        content_type="application/json",
    )
