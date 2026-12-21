package com.bishe.reader.modules.compile.client;

import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import com.bishe.reader.common.util.JsonColumns;
import com.bishe.reader.modules.compile.dto.AiHealthDto;
import com.bishe.reader.modules.compile.dto.CompileAcceptedDto;
import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;
import java.util.regex.Pattern;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.client.RestClientResponseException;

/** Python FastAPI 内部引擎 HTTP 代理客户端（仅负责传输与错误码映射）。 */
@Slf4j
@Component
public class PythonEngineClient {

    private static final Pattern DB_URI =
            Pattern.compile(
                    "(?i)(?:jdbc:[a-z0-9_+.-]+:[^\\s'\"<>|]+|(?:mysql(?:\\+pymysql|\\+mysqldb)?|postgresql(?:\\+psycopg2?)?|sqlite|mariadb|mongodb|redis)://[^\\s'\"<>|]+)");
    private static final Pattern UNC_PATH =
            Pattern.compile("\\\\\\\\[^\\s\\\\/'\"<>|]+\\\\[^\\s'\"<>|]+");
    private static final Pattern WIN_PATH = Pattern.compile("[A-Za-z]:[\\\\/][^\\s'\"<>|]+");
    private static final Pattern POSIX_PATH =
            Pattern.compile(
                    "(?<![A-Za-z0-9_.:-])/(?:app|home|opt|var|etc|usr|tmp|srv|root|mnt|data|storage|Users|Volumes|private)(?:/[^\\s'\"<>|]*)?");

    private final RestClient restClient;

    public PythonEngineClient(RestClient pythonEngineRestClient) {
        this.restClient = pythonEngineRestClient;
    }

    public AiHealthDto getHealth() {
        try {
            AiHealthDto dto =
                    restClient.get().uri("/internal/v1/health").retrieve().body(AiHealthDto.class);
            if (dto == null) {
                throw new BizException(ErrorCode.AI_ENGINE_ERROR, "AI 引擎健康检查返回空响应");
            }
            return dto;
        } catch (RestClientResponseException ex) {
            throw translateHttpError(ex);
        } catch (RestClientException ex) {
            log.warn("AI engine health check unreachable: {}", ex.getClass().getSimpleName());
            throw new BizException(ErrorCode.AI_ENGINE_UNAVAILABLE);
        }
    }

    public CompileAcceptedDto compileBook(PyCompileBookPayload payload) {
        return postAccepted("/internal/v1/compile/book", payload);
    }

    public CompileAcceptedDto refreshChapter(PyChapterRefreshPayload payload) {
        return postAccepted("/internal/v1/compile/chapter/refresh", payload);
    }

    private CompileAcceptedDto postAccepted(String uri, Object payload) {
        try {
            PyAcceptedResponse res =
                    restClient
                            .post()
                            .uri(uri)
                            .contentType(MediaType.APPLICATION_JSON)
                            .body(payload)
                            .retrieve()
                            .body(PyAcceptedResponse.class);
            if (res == null || res.getTaskId() == null) {
                throw new BizException(ErrorCode.AI_ENGINE_ERROR, "AI 引擎未返回有效的 taskId");
            }
            return CompileAcceptedDto.builder()
                    .taskId(res.getTaskId())
                    .bookId(res.getBookId())
                    .jobType(res.getJobType())
                    .status(res.getStatus())
                    .chapterNo(res.getChapterNo())
                    .build();
        } catch (RestClientResponseException ex) {
            throw translateHttpError(ex);
        } catch (RestClientException ex) {
            log.warn("AI engine request {} unreachable: {}", uri, ex.getClass().getSimpleName());
            throw new BizException(ErrorCode.AI_ENGINE_UNAVAILABLE);
        }
    }

    private static BizException translateHttpError(RestClientResponseException ex) {
        int code = ex.getStatusCode().value();
        String detail = extractDetail(ex.getResponseBodyAsString());
        return switch (code) {
            case 400, 422 ->
                    new BizException(
                            ErrorCode.AI_ENGINE_REJECTED,
                            detail != null
                                    ? detail
                                    : ErrorCode.AI_ENGINE_REJECTED.getDefaultMessage());
            case 401 -> {
                log.warn(
                        "AI engine rejected internal authentication (HTTP 401): check X-Internal-Token configuration");
                yield new BizException(ErrorCode.AI_ENGINE_ERROR, "AI 引擎内部认证失败");
            }
            case 404 ->
                    new BizException(
                            ErrorCode.TASK_NOT_FOUND,
                            detail != null ? detail : ErrorCode.TASK_NOT_FOUND.getDefaultMessage());
            case 409 ->
                    new BizException(
                            ErrorCode.AI_ENGINE_BUSY,
                            detail != null ? detail : ErrorCode.AI_ENGINE_BUSY.getDefaultMessage());
            case 503 -> {
                log.warn("AI engine reported service unavailable (HTTP 503)");
                yield new BizException(
                        ErrorCode.AI_ENGINE_UNAVAILABLE,
                        detail != null
                                ? detail
                                : ErrorCode.AI_ENGINE_UNAVAILABLE.getDefaultMessage());
            }
            default -> {
                log.warn("AI engine returned unexpected HTTP {}", code);
                yield new BizException(ErrorCode.AI_ENGINE_ERROR, "AI 引擎返回状态码 " + code);
            }
        };
    }

    private static String extractDetail(String body) {
        JsonNode node = JsonColumns.readTree(body);
        if (node == null || !node.hasNonNull("detail")) {
            return null;
        }
        JsonNode detailNode = node.get("detail");
        String raw;
        if (detailNode.isTextual()) {
            raw = detailNode.asText();
        } else if (detailNode.isArray() && !detailNode.isEmpty()) {
            JsonNode first = detailNode.get(0);
            raw = first.hasNonNull("msg") ? first.get("msg").asText() : detailNode.toString();
        } else {
            raw = detailNode.asText();
        }
        if (raw == null || raw.isBlank()) {
            return null;
        }
        String sanitized = DB_URI.matcher(raw.trim()).replaceAll("[REDACTED_URI]");
        sanitized = UNC_PATH.matcher(sanitized).replaceAll("[REDACTED_PATH]");
        sanitized = WIN_PATH.matcher(sanitized).replaceAll("[REDACTED_PATH]");
        sanitized = POSIX_PATH.matcher(sanitized).replaceAll("[REDACTED_PATH]");
        return sanitized.length() > 300 ? sanitized.substring(0, 300) : sanitized;
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static class PyCompileBookPayload {
        @JsonProperty("task_id")
        private String taskId;

        @JsonProperty("book_id")
        private String bookId;

        @JsonProperty("source_path")
        private String sourcePath;

        private String title;
        private String author;

        @JsonProperty("copyright_policy")
        private String copyrightPolicy;

        private List<Integer> chapters;
        private String mode;

        @JsonProperty("enable_track2")
        private boolean enableTrack2;

        @JsonProperty("force_recompute")
        private boolean forceRecompute;

        @JsonProperty("agg_prompt_version")
        private String aggPromptVersion;

        @JsonProperty("max_rewrite_rounds")
        private Integer maxRewriteRounds;
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static class PyChapterRefreshPayload {
        @JsonProperty("task_id")
        private String taskId;

        @JsonProperty("book_id")
        private String bookId;

        @JsonProperty("source_path")
        private String sourcePath;

        @JsonProperty("chapter_no")
        private int chapterNo;

        private String title;
        private String author;

        @JsonProperty("copyright_policy")
        private String copyrightPolicy;

        private String mode;

        @JsonProperty("enable_track2")
        private boolean enableTrack2;

        @JsonProperty("force_recompute")
        private boolean forceRecompute;

        @JsonProperty("agg_prompt_version")
        private String aggPromptVersion;

        @JsonProperty("max_rewrite_rounds")
        private Integer maxRewriteRounds;
    }

    @Data
    @NoArgsConstructor
    @AllArgsConstructor
    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class PyAcceptedResponse {
        @JsonProperty("task_id")
        private String taskId;

        @JsonProperty("book_id")
        private String bookId;

        @JsonProperty("job_type")
        private String jobType;

        private String status;

        @JsonProperty("chapter_no")
        private Integer chapterNo;
    }
}
