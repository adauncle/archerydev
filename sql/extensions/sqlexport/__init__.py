"""v0 数据导出工单 (DBA-bug 17) - 110 prod perm 分配脚本目录

10/10 v0.7 后, 给 110 prod 业务方 / 审批人配 perm 的迁移脚本。
跑法: cd /dbdata/archery_v114_c9236a0
      source .env 2>/dev/null
      export CAS_SERVER_URL='https://cas.example.com' CAS_VERSION='3'
      venv/bin/python3.9 sql/extensions/sqlexport/migrate_perm_2026_10_10.py
"""
