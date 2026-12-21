package com.bishe.reader.common.exception;

import lombok.Getter;

/** 业务异常：携带 HTTP 状态与机器可读错误标识，由 {@link GlobalExceptionHandler} 统一转换。 */
@Getter
public class BizException extends RuntimeException {

    private final int status;
    private final String errorCode;

    public BizException(int status, String errorCode, String message) {
        super(message);
        this.status = status;
        this.errorCode = errorCode;
    }

    public BizException(ErrorCode code) {
        this(code.getStatus(), code.name(), code.getDefaultMessage());
    }

    public BizException(ErrorCode code, String message) {
        this(code.getStatus(), code.name(), message);
    }
}
