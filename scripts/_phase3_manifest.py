# -*- coding: utf-8 -*-
"""Phase 3 静态清单 —— 11 个新 Doris 库对 + 161 行白名单。

本文件是**纯数据**, 由 scripts/_phase3_gen_manifest.py 从
scripts/_phase3_prefix_map.json (110 prod 只读扫描) 生成。

生成时间: 2026-11-23
源数据: Doris ods 库 334 张表 + 19 个 MySQL 业务库全量表名
反解规则: ods_<库简称>_<源表名>_<后缀>  ->  <源表名>
库简称归属: 投票法 (该简称的源表名在哪个业务库里真实存在)
            —— 13 个简称全部全票命中, 与人工口径一致

⚠ 不要手改本文件: 改了下次重新生成会被覆盖。
   要增删表, 走 scripts/_phase3_doris_pairs.py --apply 写数据库, 或先改生成源。
"""

# Doris 目标库名 (Doris 实例的 ods 库)
DORIS_TARGET_DB = 'ods'

# 库简称 -> 源业务库
# (投票法反推: 简称的每张源表都真实存在于该业务库; 13/13 全票)
PREFIX_TO_LIB = {
    'accard': 'hly_accesscard',   # 同名表也存在于: hly_billing=6, hly_whitebar=9 (票数 9/6)
    'act'   : 'hly_activity',   # 同名表也存在于: hly_accesscard=5 (票数 5)
    'adv'   : 'hly_advertise',
    'agcy'  : 'hly_etc_agency',
    'bill'  : 'hly_billing',
    'cert'  : 'hly_certification',
    'factor': 'hly_factoring',
    'msg'   : 'hly_message',
    'pay'   : 'hly_payment',
    'plat'  : 'hly_platform',   # 同名表也存在于: hly_accesscard=1, hly_usercenter=2 (票数 2/1)
    'user'  : 'hly_usercenter',   # 同名表也存在于: hly_accesscard=1 (票数 1)
    'wbar'  : 'hly_whitebar',   # 同名表也存在于: hly_accesscard=10, hly_billing=6 (票数 10/6)
    'wms'   : 'hly_wms',
}

# 本轮新增的简称 (accard / bill 已配好, 本轮不动)
NEW_PREFIXES = [
    'act',   # -> hly_activity (9 张)
    'adv',   # -> hly_advertise (6 张)
    'agcy',   # -> hly_etc_agency (20 张)
    'cert',   # -> hly_certification (6 张)
    'factor',   # -> hly_factoring (11 张)
    'msg',   # -> hly_message (6 张)
    'pay',   # -> hly_payment (11 张)
    'plat',   # -> hly_platform (3 张)
    'user',   # -> hly_usercenter (50 张)
    'wbar',   # -> hly_whitebar (27 张)
    'wms',   # -> hly_wms (12 张)
]

# 简称 -> {源表名: 目标 Doris 表名}
# 白名单 = 同步范围 (DBA-bug-49: 不在白名单 -> 不同步)
WHITELIST = {
    'act': {   # hly_activity, 9 张
        'activity_definition': 'ods_act_activity_definition_df',
        'activity_reward': 'ods_act_activity_reward_df',
        'activity_reward_rule': 'ods_act_activity_reward_rule_df',
        'activity_reward_user': 'ods_act_activity_reward_user_di',
        'discount_coupon_rules': 'ods_act_discount_coupon_rules_df',
        'virtual_product': 'ods_act_virtual_product_df',
        'virtualgoods_account': 'ods_act_virtualgoods_account_di',
        'virtualgoods_detail': 'ods_act_virtualgoods_detail_di',
        'virtualgoods_transaction': 'ods_act_virtualgoods_transaction_di',
    },
    'adv': {   # hly_advertise, 6 张
        'advertising_blacklist_relation': 'ods_adv_advertising_blacklist_relation_di',
        'advertising_information': 'ods_adv_advertising_information_df',
        'advertising_position': 'ods_adv_advertising_position_df',
        'advertising_show': 'ods_adv_advertising_show_di',
        'advertising_show_record': 'ods_adv_advertising_show_record_di',
        'advertising_targetuser': 'ods_adv_advertising_targetuser_di',
    },
    'agcy': {   # hly_etc_agency, 20 张
        'agency_account': 'ods_agcy_agency_account_df',
        'agency_account_guarantee_letter': 'ods_agcy_agency_account_guarantee_letter_df',
        'agency_account_user': 'ods_agcy_agency_account_user_df',
        'agency_advance_commission': 'ods_agcy_agency_advance_commission_df',
        'agency_apply': 'ods_agcy_agency_apply_df',
        'agency_banance_account': 'ods_agcy_agency_banance_account_df',
        'agency_bank_info': 'ods_agcy_agency_bank_info_df',
        'agency_commission': 'ods_agcy_agency_commission_df',
        'agency_commission_detail_new': 'ods_agcy_agency_commission_detail_new_df',
        'agency_deposit_change_apply': 'ods_agcy_agency_deposit_change_apply_df',
        'agency_money_advance': 'ods_agcy_agency_money_advance_df',
        'agency_org': 'ods_agcy_agency_org_df',
        'agency_relation': 'ods_agcy_agency_relation_df',
        'agency_reward_detail_new': 'ods_agcy_agency_reward_detail_new_df',
        'agency_ticket_info': 'ods_agcy_agency_ticket_info_df',
        'agency_user': 'ods_agcy_agency_user_df',
        'agency_withdraw_account': 'ods_agcy_agency_withdraw_account_df',
        'equip_allot_record': 'ods_agcy_equip_allot_record_df',
        'equip_apply': 'ods_agcy_equip_apply_df',
        'equip_apply_record': 'ods_agcy_equip_apply_record_df',
    },
    'cert': {   # hly_certification, 6 张
        'tbl_certification': 'ods_cert_tbl_certification_di',
        'tbl_entiprise_info': 'ods_cert_tbl_entiprise_info_df',
        'tbl_order_certification': 'ods_cert_tbl_order_certification_di',
        'tbl_personal_cert_result': 'ods_cert_tbl_personal_cert_result_di',
        'tbl_personal_info': 'ods_cert_tbl_personal_info_di',
        'tbl_user_certification': 'ods_cert_tbl_user_certification_di',
    },
    'factor': {   # hly_factoring, 11 张
        'factoring_capital_bill_info': 'ods_factor_factoring_capital_bill_info_di',
        'factoring_capital_bill_info_flow': 'ods_factor_factoring_capital_bill_info_flow_di',
        'factoring_capital_calc_interest': 'ods_factor_factoring_capital_calc_interest_di',
        'factoring_capital_calc_interest_extra': 'ods_factor_factoring_capital_calc_interest_extra_di',
        'factoring_capital_confirm': 'ods_factor_factoring_capital_confirm_df',
        'factoring_capital_loan': 'ods_factor_factoring_capital_loan_df',
        'factoring_capital_pay_settlement': 'ods_factor_factoring_capital_pay_settlement_df',
        'factoring_capital_product_rule_link': 'ods_factor_factoring_capital_product_rule_link_df',
        'factoring_capital_repayment_schedule': 'ods_factor_factoring_capital_repayment_schedule_di',
        'factoring_capital_user_pay': 'ods_factor_factoring_capital_user_pay_di',
        'factoring_captial_statistic': 'ods_factor_factoring_captial_statistic_df',
    },
    'msg': {   # hly_message, 6 张
        'baseinfo_msg': 'ods_msg_baseinfo_msg_di',
        'baseinfo_msg_scene': 'ods_msg_baseinfo_msg_scene_df',
        'baseinfo_msg_temp': 'ods_msg_baseinfo_msg_temp_df',
        'baseinfo_param_instance': 'ods_msg_baseinfo_param_instance_di',
        'baseinfo_receiver_msg': 'ods_msg_baseinfo_receiver_msg_di',
        'baseinfo_send_record': 'ods_msg_baseinfo_send_record_di',
    },
    'pay': {   # hly_payment, 11 张
        'ewallet_account': 'ods_pay_ewallet_account_df',
        'ewallet_card': 'ods_pay_ewallet_card_df',
        'housekeeper_card': 'ods_pay_housekeeper_card_di',
        'internal_settle_trade': 'ods_pay_internal_settle_trade_df',
        'membership_sub_commission': 'ods_pay_membership_sub_commission_df',
        'pay_bankcard_info': 'ods_pay_pay_bankcard_info_df',
        'payment_dynamicaccountinfo': 'ods_pay_payment_dynamicaccountinfo_di',
        'payment_dynamicaccountinfo_extra': 'ods_pay_payment_dynamicaccountinfo_extra_di',
        'public_transfer_flow': 'ods_pay_public_transfer_flow_di',
        'public_transfer_record': 'ods_pay_public_transfer_record_di',
        'settlement_account': 'ods_pay_settlement_account_df',
    },
    'plat': {   # hly_platform, 3 张
        'baseinfo_dictentry': 'ods_plat_baseinfo_dictentry_df',
        'baseinfo_dicttype': 'ods_plat_baseinfo_dicttype_df',
        'hly_organization': 'ods_plat_hly_organization_df',
    },
    'user': {   # hly_usercenter, 50 张
        'accesscard_orgaccount': 'ods_user_accesscard_orgaccount_df',
        'credit_score_account': 'ods_user_credit_score_account_di',
        'credit_score_blacklist': 'ods_user_credit_score_blacklist_df',
        'credit_score_config_econkind': 'ods_user_credit_score_config_econkind_df',
        'credit_score_detail': 'ods_user_credit_score_detail_di',
        'credit_score_order': 'ods_user_credit_score_order_di',
        'credit_score_thirdinter': 'ods_user_credit_score_thirdinter_di',
        'credit_score_thirdinter_br_courtdetail_ajlc': 'ods_user_credit_score_thirdinter_br_courtdetail_ajlc_df',
        'credit_score_thirdinter_br_courtdetail_bgt': 'ods_user_credit_score_thirdinter_br_courtdetail_bgt_df',
        'credit_score_thirdinter_br_courtdetail_cpws': 'ods_user_credit_score_thirdinter_br_courtdetail_cpws_di',
        'credit_score_thirdinter_br_courtdetail_fygg': 'ods_user_credit_score_thirdinter_br_courtdetail_fygg_df',
        'credit_score_thirdinter_br_courtdetail_ktgg': 'ods_user_credit_score_thirdinter_br_courtdetail_ktgg_df',
        'credit_score_thirdinter_br_courtdetail_shixin': 'ods_user_credit_score_thirdinter_br_courtdetail_shixin_df',
        'credit_score_thirdinter_br_courtdetail_zxgg': 'ods_user_credit_score_thirdinter_br_courtdetail_zxgg_df',
        'credit_score_thirdinter_score_afautofin_qlty': 'ods_user_credit_score_thirdinter_score_afautofin_qlty_df',
        'credit_user_level': 'ods_user_credit_user_level_df',
        'credit_user_level_detail': 'ods_user_credit_user_level_detail_df',
        'recharge_cancel_apply': 'ods_user_recharge_cancel_apply_df',
        'risk_control_rule_record': 'ods_user_risk_control_rule_record_di',
        'user_label': 'ods_user_user_label_df',
        'user_label_info': 'ods_user_user_label_info_di',
        'user_label_macthconfig': 'ods_user_user_label_macthconfig_df',
        'user_label_relation': 'ods_user_user_label_relation_di',
        'user_risk_info': 'ods_user_user_risk_info_di',
        'user_risk_info_new': 'ods_user_user_risk_info_new_di',
        'user_risk_info_new_detail': 'ods_user_user_risk_info_new_detail_df',
        'user_risk_info_new_relation': 'ods_user_user_risk_info_new_relation_df',
        'usercenter_account': 'ods_user_usercenter_account_di',
        'usercenter_account_hcard': 'ods_user_usercenter_account_hcard_df',
        'usercenter_autowithhold': 'ods_user_usercenter_autowithhold_df',
        'usercenter_bind_bank': 'ods_user_usercenter_bind_bank_di',
        'usercenter_dynamicaccount': 'ods_user_usercenter_dynamicaccount_di',
        'usercenter_freeze_account': 'ods_user_usercenter_freeze_account_di',
        'usercenter_leveltag': 'ods_user_usercenter_leveltag_df',
        'usercenter_leveltag_user': 'ods_user_usercenter_leveltag_user_df',
        'usercenter_organization': 'ods_user_usercenter_organization_df',
        'usercenter_personlinkaccount': 'ods_user_usercenter_personlinkaccount_di',
        'usercenter_platformorguser': 'ods_user_usercenter_platformorguser_df',
        'usercenter_protocol_guarantor': 'ods_user_usercenter_protocol_guarantor_df',
        'usercenter_protocol_guarantor_file': 'ods_user_usercenter_protocol_guarantor_file_df',
        'usercenter_protocol_monitor': 'ods_user_usercenter_protocol_monitor_df',
        'usercenter_protocol_monitor_rel': 'ods_user_usercenter_protocol_monitor_rel_df',
        'usercenter_protocol_order': 'ods_user_usercenter_protocol_order_df',
        'usercenter_protocol_orderchange': 'ods_user_usercenter_protocol_orderchange_df',
        'usercenter_protocol_template': 'ods_user_usercenter_protocol_template_df',
        'usercenter_spreadcode': 'ods_user_usercenter_spreadcode_di',
        'usercenter_unionquickpay': 'ods_user_usercenter_unionquickpay_di',
        'usercenter_unionquickpay_log': 'ods_user_usercenter_unionquickpay_log_di',
        'usercenter_unionquickpay_protocol': 'ods_user_usercenter_unionquickpay_protocol_di',
        'usercenter_user': 'ods_user_usercenter_user_di',
    },
    'wbar': {   # hly_whitebar, 27 张
        'billing_billinfo': 'ods_wbar_billing_billinfo_di',
        'billing_billitem': 'ods_wbar_billing_billitem_di',
        'billing_busipricingrule': 'ods_wbar_billing_busipricingrule_df',
        'billing_orderbusi': 'ods_wbar_billing_orderbusi_di',
        'billing_overdue_fine_info': 'ods_wbar_billing_overdue_fine_info_di',
        'billing_pay_record': 'ods_wbar_billing_pay_record_di',
        'billing_price_combine': 'ods_wbar_billing_price_combine_df',
        'billing_pricingunion': 'ods_wbar_billing_pricingunion_df',
        'billing_vehicle_info': 'ods_wbar_billing_vehicle_info_di',
        'billing_vehicle_new_liquidated_damages': 'ods_wbar_billing_vehicle_new_liquidated_damages_df',
        'credit_score_remain': 'ods_wbar_credit_score_remain_df',
        'credit_score_riskdetail': 'ods_wbar_credit_score_riskdetail_df',
        'payment_dynamic_detail': 'ods_wbar_payment_dynamic_detail_di',
        'whitebar_account': 'ods_wbar_whitebar_account_di',
        'whitebar_account_temp_amount': 'ods_wbar_whitebar_account_temp_amount_df',
        'whitebar_apply': 'ods_wbar_whitebar_apply_di',
        'whitebar_autowithhold': 'ods_wbar_whitebar_autowithhold_df',
        'whitebar_black_detail': 'ods_wbar_whitebar_black_detail_di',
        'whitebar_busiaccountattr': 'ods_wbar_whitebar_busiaccountattr_di',
        'whitebar_chgorderbusi_order': 'ods_wbar_whitebar_chgorderbusi_order_df',
        'whitebar_do_black': 'ods_wbar_whitebar_do_black_di',
        'whitebar_dynabill': 'ods_wbar_whitebar_dynabill_di',
        'whitebar_dynamicaccount': 'ods_wbar_whitebar_dynamicaccount_di',
        'whitebar_increase_limit': 'ods_wbar_whitebar_increase_limit_df',
        'whitebar_total_amount': 'ods_wbar_whitebar_total_amount_di',
        'whitebar_transferaccount': 'ods_wbar_whitebar_transferaccount_di',
        'whitebar_userext': 'ods_wbar_whitebar_userext_di',
    },
    'wms': {   # hly_wms, 12 张
        'goods': 'ods_wms_goods_di',
        'goods_back': 'ods_wms_goods_back_df',
        'goods_change_record': 'ods_wms_goods_change_record_di',
        'goods_change_record_detail': 'ods_wms_goods_change_record_detail_di',
        'goods_move_record_count': 'ods_wms_goods_move_record_count_df',
        'goods_move_record_detail': 'ods_wms_goods_move_record_detail_di',
        'inventory_checking': 'ods_wms_inventory_checking_df',
        'inventory_checking_detail': 'ods_wms_inventory_checking_detail_df',
        'inventory_checking_product': 'ods_wms_inventory_checking_product_df',
        'product': 'ods_wms_product_df',
        'store_house': 'ods_wms_store_house_df',
        'store_house_flow': 'ods_wms_store_house_flow_di',
    },
}

# 新增白名单总行数
NEW_WHITELIST_ROWS = 161
