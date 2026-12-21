package com.bishe.reader.common.cache;

import com.bishe.reader.common.config.AppProperties;
import com.bishe.reader.common.config.RestClientConfig;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import com.bishe.reader.common.result.ApiResponse;
import com.bishe.reader.common.util.Ids;
import io.swagger.v3.oas.annotations.Hidden;
import jakarta.servlet.http.HttpServletRequest;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Map;
import java.util.Set;
import lombok.extern.slf4j.Slf4j;
import org.springframework.core.env.Environment;
import org.springframework.core.env.Profiles;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** 内部回调接口：供 Python AI 引擎在任务落库完成后立即触发按书 Caffeine 缓存驱逐（仅允许本机回环访问）。 */
@Slf4j
@Hidden
@RestController
@RequestMapping("/internal/v1/cache")
public class InternalCacheController {

    private static final Set<String> LOOPBACK_ADDRESSES =
            Set.of("127.0.0.1", "::1", "0:0:0:0:0:0:0:1");

    private final BookCacheEvictor cacheEvictor;
    private final AppProperties appProperties;
    private final Environment environment;

    public InternalCacheController(
            BookCacheEvictor cacheEvictor, AppProperties appProperties, Environment environment) {
        this.cacheEvictor = cacheEvictor;
        this.appProperties = appProperties;
        this.environment = environment;
    }

    @PostMapping("/evict/{bookId}")
    public ApiResponse<Map<String, Object>> evictBook(
            @PathVariable String bookId,
            @RequestHeader(value = RestClientConfig.INTERNAL_TOKEN_HEADER, required = false)
                    String providedToken,
            HttpServletRequest request) {
        String remoteAddr = verifyLoopback(request);
        verifyInternalToken(providedToken, remoteAddr);
        String canonicalBookId = Ids.requireBookId(bookId);
        cacheEvictor.evictBook(canonicalBookId);
        log.debug("evicted caffeine cache via internal callback for book={}", canonicalBookId);
        return ApiResponse.ok(Map.of("bookId", canonicalBookId, "evicted", true));
    }

    private String verifyLoopback(HttpServletRequest request) {
        String remoteAddr = request == null ? null : request.getRemoteAddr();
        if (remoteAddr == null || !LOOPBACK_ADDRESSES.contains(remoteAddr.trim())) {
            log.warn(
                    "rejected non-loopback internal cache eviction request from remoteAddr={}",
                    remoteAddr);
            throw new BizException(ErrorCode.FORBIDDEN, "内部接口仅允许本机回环访问");
        }
        return remoteAddr.trim();
    }

    private void verifyInternalToken(String providedToken, String remoteAddr) {
        String expected = appProperties.getPythonEngine().getInternalToken();
        if (expected == null || expected.isBlank()) {
            if (!environment.acceptsProfiles(Profiles.of("test"))) {
                log.warn(
                        "rejected internal cache eviction request: internal token not configured (remoteAddr={})",
                        remoteAddr);
                throw new BizException(ErrorCode.INTERNAL_AUTH_NOT_CONFIGURED);
            }
            return;
        }
        if (providedToken == null) {
            log.warn(
                    "rejected internal cache eviction request with missing token (remoteAddr={})",
                    remoteAddr);
            throw new BizException(ErrorCode.UNAUTHORIZED);
        }
        byte[] expectedBytes = expected.trim().getBytes(StandardCharsets.UTF_8);
        byte[] providedBytes = providedToken.trim().getBytes(StandardCharsets.UTF_8);
        if (!MessageDigest.isEqual(expectedBytes, providedBytes)) {
            log.warn(
                    "rejected internal cache eviction request with invalid token (remoteAddr={})",
                    remoteAddr);
            throw new BizException(ErrorCode.UNAUTHORIZED);
        }
    }
}
