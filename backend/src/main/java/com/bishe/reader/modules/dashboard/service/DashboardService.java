package com.bishe.reader.modules.dashboard.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import com.bishe.reader.common.policy.CopyrightPolicy;
import com.bishe.reader.common.util.Ids;
import com.bishe.reader.common.util.JsonColumns;
import com.bishe.reader.common.util.TaskStatuses;
import com.bishe.reader.modules.book.entity.BookChapterEntity;
import com.bishe.reader.modules.book.entity.BookEntity;
import com.bishe.reader.modules.book.mapper.BookChapterMapper;
import com.bishe.reader.modules.book.mapper.BookMapper;
import com.bishe.reader.modules.book.service.BookService;
import com.bishe.reader.modules.compile.dto.TelemetrySummaryDto;
import com.bishe.reader.modules.compile.entity.ChapterCompileTaskEntity;
import com.bishe.reader.modules.compile.entity.CompileJobEntity;
import com.bishe.reader.modules.compile.mapper.ChapterCompileTaskMapper;
import com.bishe.reader.modules.compile.mapper.CompileJobMapper;
import com.bishe.reader.modules.compile.service.TokenTelemetryAggregator;
import com.bishe.reader.modules.dashboard.dto.BlockDiffDto;
import com.bishe.reader.modules.dashboard.dto.DashboardMetricsDto;
import com.bishe.reader.modules.dashboard.dto.DashboardOverviewDto;
import com.bishe.reader.modules.dashboard.entity.BlockRewriteDiffEntity;
import com.bishe.reader.modules.dashboard.mapper.BlockRewriteDiffMapper;
import com.bishe.reader.modules.reading.entity.CritiqueCardEntity;
import com.bishe.reader.modules.reading.entity.InterpretationBlockEntity;
import com.bishe.reader.modules.reading.mapper.CritiqueCardMapper;
import com.bishe.reader.modules.reading.mapper.InterpretationBlockMapper;
import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import org.springframework.stereotype.Service;

/** PC 管理看板聚合服务：全库概览、Diff 留痕与 ECharts 图表数据（纯 SQL/Java 聚合，零 AI 推理）。 */
@Service
public class DashboardService {

    private static final List<String> VERDICT_KEYS =
            List.of("SUPPORTED", "DISPUTED", "REFUTED", "INSUFFICIENT");

    private final BookService bookService;
    private final BookMapper bookMapper;
    private final BookChapterMapper bookChapterMapper;
    private final CompileJobMapper compileJobMapper;
    private final ChapterCompileTaskMapper chapterCompileTaskMapper;
    private final InterpretationBlockMapper interpretationBlockMapper;
    private final CritiqueCardMapper critiqueCardMapper;
    private final BlockRewriteDiffMapper blockRewriteDiffMapper;

    public DashboardService(
            BookService bookService,
            BookMapper bookMapper,
            BookChapterMapper bookChapterMapper,
            CompileJobMapper compileJobMapper,
            ChapterCompileTaskMapper chapterCompileTaskMapper,
            InterpretationBlockMapper interpretationBlockMapper,
            CritiqueCardMapper critiqueCardMapper,
            BlockRewriteDiffMapper blockRewriteDiffMapper) {
        this.bookService = bookService;
        this.bookMapper = bookMapper;
        this.bookChapterMapper = bookChapterMapper;
        this.compileJobMapper = compileJobMapper;
        this.chapterCompileTaskMapper = chapterCompileTaskMapper;
        this.interpretationBlockMapper = interpretationBlockMapper;
        this.critiqueCardMapper = critiqueCardMapper;
        this.blockRewriteDiffMapper = blockRewriteDiffMapper;
    }

    public DashboardOverviewDto getOverview() {
        List<BookEntity> books =
                bookMapper.selectList(
                        new LambdaQueryWrapper<BookEntity>()
                                .select(BookEntity::getBookId, BookEntity::getCopyrightPolicy));
        int publicCount = 0;
        int restrictedCount = 0;
        for (BookEntity b : books) {
            if (CopyrightPolicy.fromDbValue(b.getCopyrightPolicy())
                    == CopyrightPolicy.PUBLIC_DOMAIN) {
                publicCount++;
            } else {
                restrictedCount++;
            }
        }

        List<ChapterCompileTaskEntity> allReadable =
                chapterCompileTaskMapper.selectList(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(
                                        ChapterCompileTaskEntity::getId,
                                        ChapterCompileTaskEntity::getTaskId,
                                        ChapterCompileTaskEntity::getBookId,
                                        ChapterCompileTaskEntity::getChapterNo,
                                        ChapterCompileTaskEntity::getStatus,
                                        ChapterCompileTaskEntity::getFaithfulnessScore,
                                        ChapterCompileTaskEntity::getCompletenessScore,
                                        ChapterCompileTaskEntity::getTokenUsageJson,
                                        ChapterCompileTaskEntity::getElapsedMs,
                                        ChapterCompileTaskEntity::getUpdatedAt)
                                .in(
                                        ChapterCompileTaskEntity::getStatus,
                                        TaskStatuses.READABLE_CHAPTER_STATUSES)
                                .orderByDesc(ChapterCompileTaskEntity::getUpdatedAt)
                                .orderByDesc(ChapterCompileTaskEntity::getId));

        // 按 (lowercase bookId, chapterNo) 取最新可读编译记录，避免大小写分歧与历史重复编译虚增统计
        Map<String, ChapterCompileTaskEntity> latestByBookChapter = new LinkedHashMap<>();
        for (ChapterCompileTaskEntity t : allReadable) {
            String key = normalizeBookKey(t.getBookId()) + ":" + t.getChapterNo();
            latestByBookChapter.putIfAbsent(key, t);
        }
        List<ChapterCompileTaskEntity> latestChapters =
                new ArrayList<>(latestByBookChapter.values());

        double faithSum = 0.0;
        int faithCount = 0;
        double compSum = 0.0;
        int compCount = 0;
        Set<String> activeTaskChapterKeys = new HashSet<>();
        Set<String> activeTaskIds = new HashSet<>();
        for (ChapterCompileTaskEntity t : latestChapters) {
            if (t.getFaithfulnessScore() != null) {
                faithSum += t.getFaithfulnessScore();
                faithCount++;
            }
            if (t.getCompletenessScore() != null) {
                compSum += t.getCompletenessScore();
                compCount++;
            }
            if (t.getTaskId() != null) {
                activeTaskIds.add(t.getTaskId());
                activeTaskChapterKeys.add(
                        t.getTaskId()
                                + ":"
                                + normalizeBookKey(t.getBookId())
                                + ":"
                                + t.getChapterNo());
            }
        }

        Map<String, Integer> verdictDist = newVerdictDistribution();
        int totalCards = 0;
        if (!activeTaskIds.isEmpty()) {
            List<CritiqueCardEntity> cards =
                    critiqueCardMapper.selectList(
                            new LambdaQueryWrapper<CritiqueCardEntity>()
                                    .select(
                                            CritiqueCardEntity::getTaskId,
                                            CritiqueCardEntity::getBookId,
                                            CritiqueCardEntity::getChapterNo,
                                            CritiqueCardEntity::getVerdict)
                                    .in(CritiqueCardEntity::getTaskId, activeTaskIds));
            for (CritiqueCardEntity c : cards) {
                String k =
                        c.getTaskId()
                                + ":"
                                + normalizeBookKey(c.getBookId())
                                + ":"
                                + c.getChapterNo();
                if (!activeTaskChapterKeys.contains(k)) {
                    continue;
                }
                totalCards++;
                String v = c.getVerdict();
                if (v != null && verdictDist.containsKey(v)) {
                    verdictDist.merge(v, 1, Integer::sum);
                } else {
                    verdictDist.merge("INSUFFICIENT", 1, Integer::sum);
                }
            }
        }

        TelemetrySummaryDto telemetry = TokenTelemetryAggregator.aggregate(latestChapters);
        return DashboardOverviewDto.builder()
                .totalBooks(books.size())
                .publicDomainCount(publicCount)
                .restrictedSandboxCount(restrictedCount)
                .totalCompiledChapters(latestChapters.size())
                .avgFaithfulnessScore(roundOrNull(faithSum, faithCount))
                .avgCompletenessScore(roundOrNull(compSum, compCount))
                .totalCritiqueCards(totalCards)
                .verdictDistribution(verdictDist)
                .totalLlmCalls(telemetry.getTotalLlmCalls())
                .fallbackCalls(telemetry.getFallbackCalls())
                .fallbackRate(telemetry.getFallbackRate())
                .totalEstimatedCostCny(telemetry.getEstimatedCostCny())
                .build();
    }

    public List<BlockDiffDto> getChapterDiffs(String rawTaskId, Integer rawChapterNo) {
        String taskId = Ids.requireTaskId(rawTaskId);
        int chapterNo = Ids.requireChapterNo(rawChapterNo);
        assertTaskExists(taskId);
        List<BlockRewriteDiffEntity> rows =
                blockRewriteDiffMapper.selectList(
                        new LambdaQueryWrapper<BlockRewriteDiffEntity>()
                                .eq(BlockRewriteDiffEntity::getTaskId, taskId)
                                .eq(BlockRewriteDiffEntity::getChapterNo, chapterNo)
                                .orderByAsc(BlockRewriteDiffEntity::getRoundNo)
                                .orderByAsc(BlockRewriteDiffEntity::getBlockId));
        return rows.stream()
                .map(
                        d ->
                                BlockDiffDto.builder()
                                        .roundNo(d.getRoundNo() == null ? 0 : d.getRoundNo())
                                        .blockId(d.getBlockId())
                                        .beforeContent(d.getBeforeContent())
                                        .afterContent(d.getAfterContent())
                                        .unifiedDiff(d.getUnifiedDiff())
                                        .targetedErrorTypes(
                                                JsonColumns.readStringList(
                                                        d.getTargetedErrorTypesJson()))
                                        .addedFactIds(
                                                JsonColumns.readStringList(d.getAddedFactIdsJson()))
                                        .degradedToQuote(
                                                Boolean.TRUE.equals(d.getDegradedToQuote()))
                                        .changed(Boolean.TRUE.equals(d.getChanged()))
                                        .createdAt(d.getCreatedAt())
                                        .build())
                .toList();
    }

    public DashboardMetricsDto getBookMetrics(String rawBookId, String rawTaskId) {
        String bookId = Ids.requireBookId(rawBookId);
        String explicitTaskId = Ids.optionalTaskId(rawTaskId);
        BookEntity book = bookService.requireBook(bookId);
        String canonicalBookId = book.getBookId();

        if (explicitTaskId != null) {
            bookService.ensureTaskOwnedByBook(explicitTaskId, canonicalBookId);
        }
        String resolvedTaskId = resolveMetricsTaskId(canonicalBookId, explicitTaskId);

        List<BookChapterEntity> metaRows =
                bookChapterMapper.selectList(
                        new LambdaQueryWrapper<BookChapterEntity>()
                                .select(
                                        BookChapterEntity::getChapterNo,
                                        BookChapterEntity::getChapterTitle)
                                .eq(BookChapterEntity::getBookId, canonicalBookId)
                                .orderByAsc(BookChapterEntity::getChapterNo));
        Map<Integer, String> titleByChapter = new HashMap<>();
        for (BookChapterEntity m : metaRows) {
            titleByChapter.put(m.getChapterNo(), m.getChapterTitle());
        }

        List<ChapterCompileTaskEntity> taskRows =
                resolvedTaskId == null
                        ? List.of()
                        : chapterCompileTaskMapper.selectList(
                                new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                        .eq(ChapterCompileTaskEntity::getTaskId, resolvedTaskId)
                                        .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                                        .orderByAsc(ChapterCompileTaskEntity::getChapterNo));

        Map<Integer, Integer> degradedCountByChapter = new HashMap<>();
        if (resolvedTaskId != null) {
            List<InterpretationBlockEntity> degradedBlocks =
                    interpretationBlockMapper.selectList(
                            new LambdaQueryWrapper<InterpretationBlockEntity>()
                                    .select(InterpretationBlockEntity::getChapterNo)
                                    .eq(InterpretationBlockEntity::getTaskId, resolvedTaskId)
                                    .eq(InterpretationBlockEntity::getBookId, canonicalBookId)
                                    .eq(InterpretationBlockEntity::getDegradedToQuote, true));
            for (InterpretationBlockEntity b : degradedBlocks) {
                degradedCountByChapter.merge(b.getChapterNo(), 1, Integer::sum);
            }
        }

        List<DashboardMetricsDto.ChapterMetricDto> chapterMetrics = new ArrayList<>(taskRows.size());
        for (ChapterCompileTaskEntity t : taskRows) {
            chapterMetrics.add(
                    DashboardMetricsDto.ChapterMetricDto.builder()
                            .chapterNo(t.getChapterNo())
                            .chapterTitle(titleByChapter.getOrDefault(t.getChapterNo(), ""))
                            .status(t.getStatus())
                            .faithfulnessScore(t.getFaithfulnessScore())
                            .completenessScore(t.getCompletenessScore())
                            .concisenessRatio(t.getConcisenessRatio())
                            .rewriteRounds(t.getRewriteRounds() == null ? 0 : t.getRewriteRounds())
                            .degradedBlockCount(
                                    degradedCountByChapter.getOrDefault(t.getChapterNo(), 0))
                            .elapsedMs(t.getElapsedMs() == null ? 0L : t.getElapsedMs())
                            .build());
        }

        Map<String, Integer> verdictDist = newVerdictDistribution();
        if (resolvedTaskId != null) {
            List<CritiqueCardEntity> cards =
                    critiqueCardMapper.selectList(
                            new LambdaQueryWrapper<CritiqueCardEntity>()
                                    .select(CritiqueCardEntity::getVerdict)
                                    .eq(CritiqueCardEntity::getTaskId, resolvedTaskId)
                                    .eq(CritiqueCardEntity::getBookId, canonicalBookId));
            for (CritiqueCardEntity c : cards) {
                String v = c.getVerdict();
                if (v != null && verdictDist.containsKey(v)) {
                    verdictDist.merge(v, 1, Integer::sum);
                } else {
                    verdictDist.merge("INSUFFICIENT", 1, Integer::sum);
                }
            }
        }

        TelemetrySummaryDto summary = TokenTelemetryAggregator.aggregate(taskRows);
        return DashboardMetricsDto.builder()
                .bookId(canonicalBookId)
                .bookTitle(book.getTitle())
                .copyrightPolicy(CopyrightPolicy.fromDbValue(book.getCopyrightPolicy()).name())
                .taskId(resolvedTaskId)
                .chapters(chapterMetrics)
                .verdictDistribution(verdictDist)
                .telemetrySummary(summary)
                .build();
    }

    private String resolveMetricsTaskId(String canonicalBookId, String explicitTaskId) {
        if (explicitTaskId != null) {
            return explicitTaskId;
        }
        CompileJobEntity completedBookJob = bookService.findLatestCompletedBookJob(canonicalBookId);
        if (completedBookJob != null && completedBookJob.getTaskId() != null) {
            return completedBookJob.getTaskId();
        }
        CompileJobEntity completedAnyJob =
                compileJobMapper.selectOne(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .select(CompileJobEntity::getTaskId)
                                .eq(CompileJobEntity::getBookId, canonicalBookId)
                                .in(
                                        CompileJobEntity::getStatus,
                                        TaskStatuses.READABLE_CHAPTER_STATUSES)
                                .orderByDesc(CompileJobEntity::getUpdatedAt)
                                .orderByDesc(CompileJobEntity::getId)
                                .last("LIMIT 1"));
        if (completedAnyJob != null && completedAnyJob.getTaskId() != null) {
            return completedAnyJob.getTaskId();
        }
        ChapterCompileTaskEntity latestReadableCh =
                chapterCompileTaskMapper.selectOne(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(ChapterCompileTaskEntity::getTaskId)
                                .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                                .in(
                                        ChapterCompileTaskEntity::getStatus,
                                        TaskStatuses.READABLE_CHAPTER_STATUSES)
                                .orderByDesc(ChapterCompileTaskEntity::getUpdatedAt)
                                .orderByDesc(ChapterCompileTaskEntity::getId)
                                .last("LIMIT 1"));
        if (latestReadableCh != null && latestReadableCh.getTaskId() != null) {
            return latestReadableCh.getTaskId();
        }
        CompileJobEntity latest = bookService.findLatestJob(canonicalBookId);
        if (latest != null && latest.getTaskId() != null) {
            return latest.getTaskId();
        }
        ChapterCompileTaskEntity latestCh =
                chapterCompileTaskMapper.selectOne(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(ChapterCompileTaskEntity::getTaskId)
                                .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                                .orderByDesc(ChapterCompileTaskEntity::getUpdatedAt)
                                .orderByDesc(ChapterCompileTaskEntity::getId)
                                .last("LIMIT 1"));
        return latestCh != null ? latestCh.getTaskId() : null;
    }

    private void assertTaskExists(String taskId) {
        Long jobCount =
                compileJobMapper.selectCount(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .eq(CompileJobEntity::getTaskId, taskId));
        if (jobCount != null && jobCount > 0) {
            return;
        }
        Long chCount =
                chapterCompileTaskMapper.selectCount(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .eq(ChapterCompileTaskEntity::getTaskId, taskId));
        if (chCount != null && chCount > 0) {
            return;
        }
        throw new BizException(ErrorCode.TASK_NOT_FOUND);
    }

    private static Map<String, Integer> newVerdictDistribution() {
        Map<String, Integer> dist = new LinkedHashMap<>();
        for (String k : VERDICT_KEYS) {
            dist.put(k, 0);
        }
        return dist;
    }

    private static String normalizeBookKey(String bookId) {
        return bookId == null ? "" : bookId.trim().toLowerCase(Locale.ROOT);
    }

    private static Double roundOrNull(double sum, int count) {
        if (count <= 0) {
            return null;
        }
        return BigDecimal.valueOf(sum / count).setScale(4, RoundingMode.HALF_UP).doubleValue();
    }
}
