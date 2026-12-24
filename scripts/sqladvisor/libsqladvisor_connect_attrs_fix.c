/*
 * libmysqlclient connect-attribute 缺陷补丁（LD_PRELOAD 注入）
 *
 * 背景
 * ----
 * 本机 libmysqlclient.so.18（mysql-8.0.22 包，源码基线 mysql-5.6.45 的混合构建）
 * 在 mysql_real_connect 里会注册若干条 connect attribute（发给服务端的附加元数据）：
 *
 *     mysql_real_connect
 *       └─ set_connect_attributes
 *            └─ mysql_options4(mysql, MYSQL_OPT_CONNECT_ATTR_ADD, key, value)
 *
 * 该库里的 mysql_options4 被改造成只服务 connect-attribute：只接受 option == 33，
 * 其余一律报 CR_INVALID_PARAMETER_NO(2034)。更糟的是它对「已累计长度」的记账
 * 有缺陷：第 1 次注册成功后，mysql->options.extension + 0x88 里留下的是指针级
 * 垃圾值（实测约 1.4e14），于是第 2 次起长度校验「本次长度 + 已累计 > 64KB」
 * 恒成立 → 报 2034 → mysql_real_connect 直接失败。
 *
 * 表现：任何需要取索引元数据的 SQL 都失败，错误串是 "Invalid parameter number"；
 *       与 SQL 内容、实例、账号、目标库表都无关。
 *
 * 作用
 * ----
 * 拦截导出的 mysql_options4，遇到 option == 33（MYSQL_OPT_CONNECT_ATTR_ADD）时
 * 直接返回成功、不再注册。其余 option 原样透传给真实实现。
 *
 * 安全边界
 * --------
 * connect attribute 只是随连接发给服务端的附加元数据，服务端不强制要求；
 * 不注册即不发送，累计长度字段保持 0，报文长度不会错乱。
 * 本补丁只影响被注入的那个进程，不修改任何系统文件。
 *
 * 局限
 * ----
 * 若将来 libmysqlclient 换版本、MYSQL_OPT_CONNECT_ATTR_ADD 不再等于 33，
 * 需要同步调整下面的 CONNECT_ATTR_ADD_OPTION 常量。
 *
 * 编译：gcc -shared -fPIC -O2 -o libsqladvisor_connect_attrs_fix.so \
 *           libsqladvisor_connect_attrs_fix.c -ldl
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <stddef.h>

/* MYSQL_OPT_CONNECT_ATTR_ADD 在本机 libmysqlclient.so.18 中的取值 */
#define CONNECT_ATTR_ADD_OPTION 33

typedef int (*mysql_options4_fn)(void *, int, const char *, const char *);

int mysql_options4(void *mysql, int option, const char *key, const char *value)
{
    static mysql_options4_fn real = NULL;

    if (!real)
        real = (mysql_options4_fn)dlsym(RTLD_NEXT, "mysql_options4");

    if (option == CONNECT_ATTR_ADD_OPTION)
        return 0; /* 跳过 connect attribute 注册：规避长度记账缺陷 */

    return real(mysql, option, key, value);
}
