package com.bishe.reader.common.exception;

import com.bishe.reader.common.result.ApiResponse;
import jakarta.validation.ConstraintViolationException;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import lombok.extern.slf4j.Slf4j;
import org.springframework.dao.DataAccessException;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.validation.BindException;
import org.springframework.validation.FieldError;
import org.springframework.validation.ObjectError;
import org.springframework.web.HttpMediaTypeNotAcceptableException;
import org.springframework.web.HttpMediaTypeNotSupportedException;
import org.springframework.web.HttpRequestMethodNotSupportedException;
import org.springframework.web.bind.MissingServletRequestParameterException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.method.annotation.HandlerMethodValidationException;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;
import org.springframework.web.multipart.MaxUploadSizeExceededException;
import org.springframework.web.multipart.MultipartException;
import org.springframework.web.multipart.support.MissingServletRequestPartException;
import org.springframework.web.servlet.resource.NoResourceFoundException;

/**
 * 全局异常转换：统一输出 {@link ApiResponse}，绝不向客户端泄漏堆栈、SQL、连接串或口令。
 *
 * <p>详细异常仅写入服务端日志。
 */
@Slf4j
@RestControllerAdvice
public class GlobalExceptionHandler {

    @ExceptionHandler(BizException.class)
    public ResponseEntity<ApiResponse<Void>> handleBiz(BizException ex) {
        if (ex.getStatus() >= 500) {
            log.warn("biz error {} {}", ex.getErrorCode(), ex.getMessage());
        }
        return build(ex.getStatus(), ex.getErrorCode(), ex.getMessage());
    }

    @ExceptionHandler(BindException.class)
    public ResponseEntity<ApiResponse<Void>> handleBind(BindException ex) {
        Stream<String> fieldMsgs =
                ex.getBindingResult().getFieldErrors().stream()
                        .map(GlobalExceptionHandler::fieldMessage);
        Stream<String> globalMsgs =
                ex.getBindingResult().getGlobalErrors().stream()
                        .map(GlobalExceptionHandler::globalMessage);
        String msg = Stream.concat(fieldMsgs, globalMsgs).collect(Collectors.joining("; "));
        return build(ErrorCode.BAD_REQUEST, msg.isBlank() ? null : msg);
    }

    @ExceptionHandler(HandlerMethodValidationException.class)
    public ResponseEntity<ApiResponse<Void>> handleMethodValidation(
            HandlerMethodValidationException ex) {
        String msg =
                ex.getAllValidationResults().stream()
                        .flatMap(r -> r.getResolvableErrors().stream())
                        .map(e -> e.getDefaultMessage() == null ? "invalid" : e.getDefaultMessage())
                        .collect(Collectors.joining("; "));
        return build(ErrorCode.BAD_REQUEST, msg.isBlank() ? null : msg);
    }

    @ExceptionHandler(ConstraintViolationException.class)
    public ResponseEntity<ApiResponse<Void>> handleConstraint(ConstraintViolationException ex) {
        String msg =
                ex.getConstraintViolations().stream()
                        .map(v -> v.getMessage())
                        .collect(Collectors.joining("; "));
        return build(ErrorCode.BAD_REQUEST, msg.isBlank() ? null : msg);
    }

    @ExceptionHandler({
        MissingServletRequestParameterException.class,
        MissingServletRequestPartException.class
    })
    public ResponseEntity<ApiResponse<Void>> handleMissing(Exception ex) {
        return build(ErrorCode.BAD_REQUEST, "缺少必要参数");
    }

    @ExceptionHandler(MethodArgumentTypeMismatchException.class)
    public ResponseEntity<ApiResponse<Void>> handleTypeMismatch(
            MethodArgumentTypeMismatchException ex) {
        return build(ErrorCode.BAD_REQUEST, "参数类型不合法: " + ex.getName());
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    public ResponseEntity<ApiResponse<Void>> handleNotReadable(HttpMessageNotReadableException ex) {
        return build(ErrorCode.BAD_REQUEST, "请求体格式不合法");
    }

    @ExceptionHandler(MaxUploadSizeExceededException.class)
    public ResponseEntity<ApiResponse<Void>> handleTooLarge(MaxUploadSizeExceededException ex) {
        return build(ErrorCode.FILE_TOO_LARGE, null);
    }

    @ExceptionHandler(MultipartException.class)
    public ResponseEntity<ApiResponse<Void>> handleMultipart(MultipartException ex) {
        return build(ErrorCode.BAD_REQUEST, "multipart 请求不合法");
    }

    @ExceptionHandler(NoResourceFoundException.class)
    public ResponseEntity<ApiResponse<Void>> handleNoResource(NoResourceFoundException ex) {
        return build(ErrorCode.NOT_FOUND, null);
    }

    @ExceptionHandler(HttpRequestMethodNotSupportedException.class)
    public ResponseEntity<ApiResponse<Void>> handleMethod(HttpRequestMethodNotSupportedException ex) {
        return build(ErrorCode.METHOD_NOT_ALLOWED, null);
    }

    @ExceptionHandler(HttpMediaTypeNotSupportedException.class)
    public ResponseEntity<ApiResponse<Void>> handleMediaType(HttpMediaTypeNotSupportedException ex) {
        return build(ErrorCode.UNSUPPORTED_MEDIA_TYPE, null);
    }

    @ExceptionHandler(HttpMediaTypeNotAcceptableException.class)
    public ResponseEntity<ApiResponse<Void>> handleNotAcceptable(
            HttpMediaTypeNotAcceptableException ex) {
        return ResponseEntity.status(HttpStatus.NOT_ACCEPTABLE)
                .contentType(MediaType.APPLICATION_JSON)
                .body(
                        ApiResponse.fail(
                                HttpStatus.NOT_ACCEPTABLE.value(),
                                ErrorCode.NOT_ACCEPTABLE.name(),
                                ErrorCode.NOT_ACCEPTABLE.getDefaultMessage()));
    }

    @ExceptionHandler(DataAccessException.class)
    public ResponseEntity<ApiResponse<Void>> handleDataAccess(DataAccessException ex) {
        log.error("data access error: {}", ex.getClass().getSimpleName(), ex);
        return build(ErrorCode.DATABASE_ERROR, null);
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<ApiResponse<Void>> handleUnknown(Exception ex) {
        log.error("unhandled error: {}", ex.getClass().getSimpleName(), ex);
        return build(ErrorCode.INTERNAL_ERROR, null);
    }

    private static String fieldMessage(FieldError fe) {
        return fe.getField()
                + ": "
                + (fe.getDefaultMessage() == null ? "invalid" : fe.getDefaultMessage());
    }

    private static String globalMessage(ObjectError oe) {
        return oe.getDefaultMessage() == null
                ? oe.getObjectName() + ": invalid"
                : oe.getDefaultMessage();
    }

    private static ResponseEntity<ApiResponse<Void>> build(ErrorCode code, String message) {
        return build(
                code.getStatus(), code.name(), message == null ? code.getDefaultMessage() : message);
    }

    private static ResponseEntity<ApiResponse<Void>> build(
            int status, String errorCode, String message) {
        HttpStatus resolved = HttpStatus.resolve(status);
        if (resolved == null) {
            resolved = HttpStatus.INTERNAL_SERVER_ERROR;
        }
        return ResponseEntity.status(resolved)
                .body(ApiResponse.fail(resolved.value(), errorCode, message));
    }
}
