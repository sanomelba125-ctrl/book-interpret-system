package com.bishe.reader.common.result;

import com.fasterxml.jackson.annotation.JsonInclude;
import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

/**
 * 统一响应包装。
 *
 * <p>{@code code} 为 HTTP 语义状态码（成功 200），{@code errorCode} 仅在失败时给出机器可读的错误标识（如
 * COPYRIGHT_SANDBOX_RESTRICTED）。
 */
@Data
@NoArgsConstructor
@AllArgsConstructor
public class ApiResponse<T> {

    private int code;

    @JsonInclude(JsonInclude.Include.NON_NULL)
    private String errorCode;

    private String message;

    private T data;

    private long timestamp;

    public static <T> ApiResponse<T> ok(T data) {
        return new ApiResponse<>(200, null, "OK", data, System.currentTimeMillis());
    }

    public static <T> ApiResponse<T> accepted(T data) {
        return new ApiResponse<>(202, null, "ACCEPTED", data, System.currentTimeMillis());
    }

    public static <T> ApiResponse<T> fail(int code, String errorCode, String message) {
        return new ApiResponse<>(code, errorCode, message, null, System.currentTimeMillis());
    }
}
