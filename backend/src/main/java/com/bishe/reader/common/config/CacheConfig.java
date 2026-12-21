package com.bishe.reader.common.config;

import com.github.benmanes.caffeine.cache.Caffeine;
import java.time.Duration;
import java.util.List;
import org.springframework.cache.CacheManager;
import org.springframework.cache.caffeine.CaffeineCacheManager;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/** Caffeine 本地一级缓存：静态阅读资产只读接口 <= 200 ms。缓存键统一以 {@code bookId + ":"} 开头，便于按书精确驱逐。 */
@Configuration
public class CacheConfig {

    public static final String CHAPTER_READING = "chapterReading";
    public static final String BOOK_CHAPTERS = "bookChapters";
    public static final String PARAGRAPH_PREVIEW = "paragraphPreview";
    public static final String BOOK_CONCEPTS = "bookConcepts";
    public static final List<String> BOOK_SCOPED_CACHES =
            List.of(CHAPTER_READING, BOOK_CHAPTERS, PARAGRAPH_PREVIEW, BOOK_CONCEPTS);

    @Bean
    public CacheManager cacheManager() {
        CaffeineCacheManager manager = new CaffeineCacheManager();
        manager.setCaffeine(
                Caffeine.newBuilder()
                        .maximumSize(500)
                        .expireAfterWrite(Duration.ofMinutes(10))
                        .recordStats());
        manager.setAllowNullValues(false);
        manager.setCacheNames(BOOK_SCOPED_CACHES);
        return manager;
    }
}
