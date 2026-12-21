package com.bishe.reader.common.cache;

import com.bishe.reader.common.config.CacheConfig;
import com.github.benmanes.caffeine.cache.Caffeine;
import java.time.LocalDateTime;
import java.util.Locale;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Supplier;
import org.springframework.cache.Cache;
import org.springframework.cache.CacheManager;
import org.springframework.cache.caffeine.CaffeineCache;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

/**
 * 按书精确驱逐 Caffeine 只读缓存。
 *
 * <p>特性：大小写无关前缀匹配、每书单调 epoch 防并发降级回填投毒、仅事务提交后驱逐，以及终态任务印记去重驱逐。
 */
@Component
public class BookCacheEvictor {

    private final CacheManager cacheManager;
    private final ConcurrentMap<String, String> terminalTaskStamps =
            Caffeine.newBuilder().maximumSize(2000).<String, String>build().asMap();
    private final ConcurrentMap<String, AtomicLong> bookEpochs = new ConcurrentHashMap<>();

    public BookCacheEvictor(CacheManager cacheManager) {
        this.cacheManager = cacheManager;
    }

    public long currentEpoch(String bookId) {
        if (bookId == null || bookId.isBlank()) {
            return 0L;
        }
        return epochRef(bookId).get();
    }

    /**
     * 读取或按 epoch 保护回填只读缓存：若加载期间该书 epoch 已因策略降级/覆盖/编译递增，则绝不把旧数据写入缓存。
     */
    public <T> T getOrCompute(
            String cacheName, String cacheKey, String bookId, Supplier<T> loader) {
        Cache cache = cacheManager.getCache(cacheName);
        if (cache != null) {
            Cache.ValueWrapper wrapper = cache.get(cacheKey);
            if (wrapper != null) {
                @SuppressWarnings("unchecked")
                T cached = (T) wrapper.get();
                if (cached != null) {
                    return cached;
                }
            }
        }
        long startEpoch = currentEpoch(bookId);
        T computed = loader.get();
        if (computed != null && cache != null && bookId != null && !bookId.isBlank()) {
            AtomicLong ref = epochRef(bookId);
            synchronized (ref) {
                if (ref.get() == startEpoch) {
                    cache.put(cacheKey, computed);
                }
            }
        }
        return computed;
    }

    public void evictBook(String bookId) {
        if (bookId == null || bookId.isBlank()) {
            return;
        }
        String canonical = normalizeBookId(bookId);
        AtomicLong ref = epochRef(canonical);
        synchronized (ref) {
            ref.incrementAndGet();
            evictBookCaches(canonical);
        }
    }

    /** 事务提交后递增 epoch 并执行驱逐（不提前驱逐，阻断提交前并发读回填旧版权策略数据）；无活跃事务时立即执行。 */
    public void evictBookAfterCommit(String bookId) {
        if (bookId == null || bookId.isBlank()) {
            return;
        }
        String canonical = normalizeBookId(bookId);
        if (TransactionSynchronizationManager.isSynchronizationActive()) {
            TransactionSynchronizationManager.registerSynchronization(
                    new TransactionSynchronization() {
                        @Override
                        public void afterCommit() {
                            evictBook(canonical);
                        }
                    });
        } else {
            evictBook(canonical);
        }
    }

    /** 观测到任务进入终态（或终态时间戳刷新）时，仅针对新印记触发一次按书缓存驱逐。 */
    public boolean evictOnceForTerminalTask(
            String bookId, String taskId, LocalDateTime updatedAt) {
        if (bookId == null || bookId.isBlank() || taskId == null || taskId.isBlank()) {
            return false;
        }
        String canonicalBookId = normalizeBookId(bookId);
        String key = canonicalBookId + ":" + taskId.trim();
        String stamp = updatedAt == null ? "terminal" : updatedAt.toString();
        String prev = terminalTaskStamps.put(key, stamp);
        if (!stamp.equals(prev)) {
            evictBook(canonicalBookId);
            return true;
        }
        return false;
    }

    private AtomicLong epochRef(String bookId) {
        return bookEpochs.computeIfAbsent(normalizeBookId(bookId), k -> new AtomicLong(0L));
    }

    private void evictBookCaches(String canonicalBookId) {
        String canonicalPrefix = canonicalBookId + ":";
        for (String name : CacheConfig.BOOK_SCOPED_CACHES) {
            Cache cache = cacheManager.getCache(name);
            if (cache instanceof CaffeineCache caffeine) {
                caffeine.getNativeCache()
                        .asMap()
                        .keySet()
                        .removeIf(
                                k ->
                                        k != null
                                                && k.toString()
                                                        .toLowerCase(Locale.ROOT)
                                                        .startsWith(canonicalPrefix));
            } else if (cache != null) {
                cache.clear();
            }
        }
    }

    private static String normalizeBookId(String bookId) {
        return bookId.trim().toLowerCase(Locale.ROOT);
    }
}
