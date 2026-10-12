// 工作流申请类型，1.sql 2.query
// CUSTOM-MODIFIED: v0.8.2 (DBA-bug 31) workflow_type_formatter 加 SQL_EXPORT=4 @ 2026-10-12 @ mavis
// 关联: docs/changelogs/2026-10-12_v0.8.2-workflow-type-formatter.md
// 业务: 10/12 11:25 阿达叔叔反馈铃铛列表 "申请类型" 列对 SQL_EXPORT 显示 "未知状态"
//       workflow_type_formatter 上游只处理 1=query / 2=sqlreview / 3=archive, 漏 4=SQL_EXPORT
// 修法: workflow_type 加 sqlexport: 4, formatter 加 SQL_EXPORT case
workflow_type = {
    'query': 1,
    'query_display': '查询权限申请',
    'sqlreview': 2,
    'sqlreview_display': 'SQL上线申请',
    'archive': 3,
    'archive_display': '数据归档申请',
    'sqlexport': 4,
    'sqlexport_display': '数据导出申请',
}

// 0.待审核 1.审核通过/等待执行 2.审核不通过 3.审核取消 101执行中，102执行成功，103执行失败
workflow_status = {
    'audit_wait': 0,
    'audit_wait_display': '待审核',
    'audit_success': 1,
    'audit_success_display': '审核通过',
    'audit_reject': 2,
    'audit_reject_display': '审核不通过',
    'audit_abort': 3,
    'audit_abort_display': '审核取消'
}


function sqlworkflowStatus_formatter(value) {
    if (value === "workflow_finish") {
        return "<span class=\"label label-success\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_abort") {
        return "<span class=\"label label-default\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_manreviewing") {
        return "<span class=\"label label-info\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_review_pass") {
        return "<span class=\"label label-warning\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_timingtask") {
        return "<span class=\"label label-warning\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_queuing") {
        return "<span class=\"label label-info \">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_executing") {
        return "<span class=\"label label-primary\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_autoreviewwrong") {
        return "<span class=\"label label-danger\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_exception") {
        return "<span class=\"label label-danger\">" + gettext(value) + "</span>"
    }
    else if (value === "workflow_finish_manual") {
        return "<span class=\"label label-success\">" + gettext(value) + "</span>"
    }
    else {
        return "<span class=\"label label-danger\">" + "未知状态" + "</span>"
    }
}

function workflow_type_formatter(value) {
    // 检查value是否为字符串，并将其转换为整数
    if (typeof value === "string") {
        value = parseInt(value, 10);
    }
    if (value === workflow_type.query) {
        return workflow_type.query_display
    }
    else if (value === workflow_type.sqlreview) {
        return workflow_type.sqlreview_display
    }
    else if (value === workflow_type.archive) {
        return workflow_type.archive_display
    }
    else if (value === workflow_type.sqlexport) {
        return workflow_type.sqlexport_display
    }
    else {
        return '未知状态'
    }
}

function workflow_status_formatter(value) {
    // 检查value是否为字符串，并将其转换为整数
    if (typeof value === "string") {
        value = parseInt(value, 10);
    }
    if (value === workflow_status.audit_wait) {
        return "<span class='label label-info'>" + workflow_status.audit_wait_display + " </span>"
    }
    else if (value === workflow_status.audit_success) {
        return "<span class='label label-success'> " + workflow_status.audit_success_display + " </span>"
    }
    else if (value === workflow_status.audit_reject) {
        return "<span class='label label-danger'>" + workflow_status.audit_reject_display + " </span>"
    }
    else if (value === workflow_status.audit_abort) {
        return "<span class='label label-default'>" + workflow_status.audit_abort_display + " </span>"
    }
    else {
        return "<span class=\"label label-danger\">" + '未知状态' + "</span>"
    }
}
