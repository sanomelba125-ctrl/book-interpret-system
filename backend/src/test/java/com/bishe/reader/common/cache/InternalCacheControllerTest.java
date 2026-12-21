package com.bishe.reader.common.cache;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.bishe.reader.common.config.AppProperties;
import com.bishe.reader.common.config.CacheConfig;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.result.ApiResponse;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.cache.CacheManager;
import org.springframework.mock.env.MockEnvironment;
import org.springframework.mock.web.MockHttpServletRequest;

class InternalCacheControllerTest {

    @Test
    void failsClosed503WhenTokenBlankOutsideTestProfile() {
        CacheManager cacheManager = new CacheConfig().cacheManager();
        BookCacheEvictor evictor = new BookCacheEvictor(cacheManager);
        AppProperties props = new AppProperties();
        props.getPythonEngine().setInternalToken("   ");
        MockEnvironment prodEnv = new MockEnvironment();
        prodEnv.setActiveProfiles("prod");
        MockHttpServletRequest loopbackReq = new MockHttpServletRequest();
        loopbackReq.setRemoteAddr("127.0.0.1");

        InternalCacheController controller = new InternalCacheController(evictor, props, prodEnv);

        assertThatThrownBy(() -> controller.evictBook("demo_book", "any", loopbackReq))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 503)
                .hasFieldOrPropertyWithValue("errorCode", "INTERNAL_AUTH_NOT_CONFIGURED");
    }

    @Test
    void rejectsNonLoopbackRemoteAddressWith403() {
        CacheManager cacheManager = new CacheConfig().cacheManager();
        BookCacheEvictor evictor = new BookCacheEvictor(cacheManager);
        AppProperties props = new AppProperties();
        props.getPythonEngine().setInternalToken("fixed-secret-token");
        MockEnvironment prodEnv = new MockEnvironment();
        MockHttpServletRequest externalReq = new MockHttpServletRequest();
        externalReq.setRemoteAddr("192.168.1.50");

        InternalCacheController controller = new InternalCacheController(evictor, props, prodEnv);

        assertThatThrownBy(
                        () -> controller.evictBook("demo_book", "fixed-secret-token", externalReq))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 403)
                .hasFieldOrPropertyWithValue("errorCode", "FORBIDDEN");
    }

    @Test
    void rejectsWrongOrNonAsciiTokenWith401AndEvictsCaseInsensitivelyOnMatch() {
        CacheManager cacheManager = new CacheConfig().cacheManager();
        cacheManager.getCache(CacheConfig.PARAGRAPH_PREVIEW).put("DEMO_BOOK:c1s1p1", "cached");
        cacheManager.getCache(CacheConfig.PARAGRAPH_PREVIEW).put("other_book:c1s1p1", "keep");

        BookCacheEvictor evictor = new BookCacheEvictor(cacheManager);
        AppProperties props = new AppProperties();
        props.getPythonEngine().setInternalToken("fixed-secret-token");
        MockEnvironment prodEnv = new MockEnvironment();
        MockHttpServletRequest loopbackReq = new MockHttpServletRequest();
        loopbackReq.setRemoteAddr("::1");

        InternalCacheController controller = new InternalCacheController(evictor, props, prodEnv);

        assertThatThrownBy(() -> controller.evictBook("demo_book", null, loopbackReq))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 401);

        assertThatThrownBy(() -> controller.evictBook("demo_book", "中文令牌", loopbackReq))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 401);

        ApiResponse<Map<String, Object>> res =
                controller.evictBook("demo_book", "fixed-secret-token", loopbackReq);
        assertThat(res.getCode()).isEqualTo(200);
        assertThat(res.getData().get("evicted")).isEqualTo(true);
        assertThat(cacheManager.getCache(CacheConfig.PARAGRAPH_PREVIEW).get("DEMO_BOOK:c1s1p1"))
                .isNull();
        assertThat(cacheManager.getCache(CacheConfig.PARAGRAPH_PREVIEW).get("other_book:c1s1p1"))
                .isNotNull();
    }

    @Test
    void epochGuardPreventsStaleConcurrentLoaderFromBackfillingAfterEvict() {
        CacheManager cacheManager = new CacheConfig().cacheManager();
        BookCacheEvictor evictor = new BookCacheEvictor(cacheManager);

        String value =
                evictor.getOrCompute(
                        CacheConfig.PARAGRAPH_PREVIEW,
                        "pd_book:c1s1p1",
                        "pd_book",
                        () -> {
                            // 模拟查询期间并发发生版权策略降级提交并触发驱逐
                            evictor.evictBook("PD_BOOK");
                            return "stale-full-text";
                        });

        assertThat(value).isEqualTo("stale-full-text");
        assertThat(cacheManager.getCache(CacheConfig.PARAGRAPH_PREVIEW).get("pd_book:c1s1p1"))
                .isNull();
    }
}
