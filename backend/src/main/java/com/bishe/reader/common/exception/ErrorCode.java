package com.bishe.reader.common.exception;

import lombok.Getter;

/** 业务错误码：HTTP 状态 + 机器可读标识 + 默认中文提示。 */
@Getter
public enum ErrorCode {
    BAD_REQUEST(400, "请求参数不合法"),
    INVALID_BOOK_ID(400, "bookId 仅允许 1-64 位字母、数字、下划线或连字符"),
    INVALID_PARA_ID(400, "paraId 格式不合法"),
    INVALID_TASK_ID(400, "taskId 仅允许 1-64 位字母、数字、下划线或连字符"),
    INVALID_CHAPTER_NO(400, "chapterNo 必须为正整数"),
    EMPTY_FILE(400, "上传文件为空"),
    UNSUPPORTED_FILE_TYPE(400, "仅支持 .epub 或 .txt 文件"),
    INVALID_FILE_CONTENT(400, "文件内容与扩展名不匹配"),
    INVALID_COPYRIGHT_POLICY(400, "copyrightPolicy 仅允许 PUBLIC_DOMAIN 或 RESTRICTED_SANDBOX"),
    AI_ENGINE_REJECTED(400, "AI 引擎拒绝了该请求"),
    UNAUTHORIZED(401, "内部接口认证失败"),
    FORBIDDEN(403, "禁止访问"),
    COPYRIGHT_SANDBOX_RESTRICTED(403, "该书处于受限沙箱策略，禁止下发原文全文"),
    BOOK_NOT_FOUND(404, "图书不存在"),
    CHAPTER_NOT_FOUND(404, "章节不存在"),
    TASK_NOT_FOUND(404, "编译任务不存在"),
    PARAGRAPH_NOT_FOUND(404, "段落不存在"),
    READING_NOT_READY(404, "该章节尚无已完成的解读结果"),
    NOT_FOUND(404, "资源不存在"),
    METHOD_NOT_ALLOWED(405, "请求方法不支持"),
    NOT_ACCEPTABLE(406, "请求的响应媒体类型不被支持"),
    BOOK_ALREADY_EXISTS(409, "bookId 已存在，如需覆盖请传 overwrite=true"),
    BOOK_COMPILE_IN_PROGRESS(409, "该书存在进行中的编译任务，暂不允许修改或删除"),
    TASK_OWNERSHIP_CONFLICT(409, "taskId 已归属于其他图书"),
    SOURCE_FILE_MISSING(409, "图书源文件缺失，请重新上传"),
    AI_ENGINE_BUSY(409, "该书已有编译任务在运行"),
    FILE_TOO_LARGE(413, "上传文件超过大小限制"),
    UNSUPPORTED_MEDIA_TYPE(415, "请求内容类型不支持"),
    STORAGE_ERROR(500, "文件存储失败"),
    DATABASE_ERROR(500, "数据访问异常"),
    INTERNAL_ERROR(500, "服务器内部错误"),
    AI_ENGINE_UNAVAILABLE(502, "AI 引擎不可用"),
    AI_ENGINE_ERROR(502, "AI 引擎返回异常"),
    INTERNAL_AUTH_NOT_CONFIGURED(503, "内部认证令牌未配置");

    private final int status;
    private final String defaultMessage;

    ErrorCode(int status, String defaultMessage) {
        this.status = status;
        this.defaultMessage = defaultMessage;
    }
}
