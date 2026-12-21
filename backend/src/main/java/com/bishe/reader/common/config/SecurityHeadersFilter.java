package com.bishe.reader.common.config;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.regex.Pattern;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/** HTTP 安全响应头与阅读资产防缓存过滤器。 */
@Component
public class SecurityHeadersFilter extends OncePerRequestFilter {

    private static final Pattern NO_STORE_READING_PATH =
            Pattern.compile(
                    "^/api/v1/books/[^/]+/(?:.*/)?(?:paragraphs|preview|reading)(?:/.*)?$");

    @Override
    protected void doFilterInternal(
            HttpServletRequest request, HttpServletResponse response, FilterChain filterChain)
            throws ServletException, IOException {
        response.setHeader("X-Content-Type-Options", "nosniff");
        response.setHeader("X-Frame-Options", "DENY");
        response.setHeader("Referrer-Policy", "no-referrer");

        String uri = request.getRequestURI();
        if (uri != null && NO_STORE_READING_PATH.matcher(uri).matches()) {
            response.setHeader("Cache-Control", "no-store");
        }
        filterChain.doFilter(request, response);
    }
}
